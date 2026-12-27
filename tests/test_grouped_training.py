"""Grouped splits and per-stack thresholds, new in 2.0.

A synthetic negative is made from a real repository. Under the 1.x row-level
split, a negative could be held out while its source was trained on, which let
the held out score see near-copies of training rows. These tests pin the fix:
a source repository and every negative made from it share one group, and a
group never straddles the split or a calibration fold.
"""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import pytest

from prodpilot import features, scoring, training
from prodpilot.scoring import Model, ScoreError
from prodpilot.training import groups, run, save, sources, split

SIZE = features.SIZE
DATA = features.MATRIX.exists() and training.NEGATIVES_LIST.exists()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(training, "REPEATS", 3)


def vector(seed: int, positive: bool) -> list[int]:
    values = [(seed + i) % 3 for i in range(SIZE)]
    values[features.FEATURES.index("failed_p0")] = 0 if positive else 4
    values[features.FEATURES.index("failed_security")] = 0 if positive else 3
    values[features.FEATURES.index("is_node")] = seed % 2
    values[features.FEATURES.index("built")] = 1 if positive else seed % 2
    return values


def family(tmp_path: Path, sources_count: int = 40, per_source: int = 2):
    """Real repositories, half deploying, each with negatives made from it."""
    rows, made, negatives = [], [], []

    def add(name: str, seed: int, good: bool) -> None:
        rows.append({"name": name, "kind": "repo", "rule_id": "", "stack": "node_express",
                     "commit": "a" * 40, "score": 50, "values": vector(seed, good)})
        made.append({"name": name, "kind": "repo", "rule_id": "", "commit": "a" * 40,
                     "label": 1 if good else 0, "stage": "post-deploy smoke test",
                     "detail": ""})

    seed = 0
    for index in range(sources_count):
        source = f"octo/source{index}"
        add(source, seed, index % 2 == 0)
        seed += 1
        for copy in range(per_source):
            name = f"negative/{index}-{copy}"
            add(name, seed, False)
            negatives.append({"name": name, "source": source})
            seed += 1

    matrix, outcomes = tmp_path / "features.jsonl", tmp_path / "labels.jsonl"
    listed = tmp_path / "negatives.jsonl"
    matrix.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    outcomes.write_text("\n".join(json.dumps(r) for r in made), encoding="utf-8")
    listed.write_text("\n".join(json.dumps(r) for r in negatives), encoding="utf-8")
    return matrix, outcomes, listed


# --------------------------------------------------------------------------
# groups
# --------------------------------------------------------------------------


def test_each_negative_is_mapped_to_its_source(tmp_path: Path):
    _, _, listed = family(tmp_path, sources_count=3)

    found = sources(listed)

    assert found["negative/0-0"] == "octo/source0"
    assert found["negative/2-1"] == "octo/source2"
    assert len(found) == 6


def test_a_missing_negatives_list_means_every_row_is_its_own_group(tmp_path: Path):
    assert sources(tmp_path / "absent.jsonl") == {}
    assert groups([{"name": "a/x"}, {"name": "b"}], tmp_path / "absent.jsonl") == ["a__x", "b"]


def test_a_negative_shares_its_sources_group(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path, sources_count=2)

    found = groups(training.joined(matrix, outcomes), listed)

    assert found.count("octo__source0") == 3
    assert found.count("octo__source1") == 3


def test_a_source_named_by_folder_matches_a_row_named_by_owner_and_repo(tmp_path: Path):
    listed = tmp_path / "negatives.jsonl"
    listed.write_text(json.dumps({"name": "owner__app_scr-002", "source": "owner__app"}),
                      encoding="utf-8")

    found = groups([{"name": "owner/app"}, {"name": "owner__app_scr-002"}], listed)

    assert found[0] == found[1]


@pytest.mark.skipif(not DATA, reason="the labelled dataset is not present")
def test_the_shipped_data_groups_every_negative_with_a_real_row():
    names = {training.key(r["name"]) for r in training.joined()}

    made_from = {training.key(s) for s in sources().values()}
    assert made_from & names, "no negative's source matched a real row"


@pytest.mark.skipif(not DATA, reason="the labelled dataset is not present")
def test_the_shipped_negatives_list_names_a_source_for_every_negative():
    found = sources()

    assert found, "data/negatives.jsonl should list the synthetic negatives"
    assert all(source for source in found.values())


# --------------------------------------------------------------------------
# the split
# --------------------------------------------------------------------------


def test_no_group_lands_on_both_sides_of_the_split():
    group = [f"g{i // 3}" for i in range(120)]
    y = [1 if (i // 3) % 2 == 0 and i % 3 == 0 else 0 for i in range(120)]

    fit, test = split(y, group)

    assert not {group[i] for i in fit} & {group[i] for i in test}
    assert sorted(fit + test) == list(range(120))


def test_the_grouped_split_holds_out_about_a_quarter():
    group = [f"g{i // 3}" for i in range(120)]
    y = [1 if i % 3 == 0 and (i // 3) % 2 == 0 else 0 for i in range(120)]

    _, test = split(y, group)

    assert 0.15 <= len(test) / 120 <= 0.35


def test_the_grouped_split_keeps_both_classes_on_each_side():
    group = [f"g{i // 3}" for i in range(120)]
    y = [1 if i % 3 == 0 and (i // 3) % 2 == 0 else 0 for i in range(120)]

    fit, test = split(y, group)

    assert {y[i] for i in fit} == {0, 1}
    assert {y[i] for i in test} == {0, 1}


def test_the_grouped_split_is_reproducible():
    group = [f"g{i // 3}" for i in range(120)]
    y = [1 if i % 3 == 0 and (i // 3) % 2 == 0 else 0 for i in range(120)]

    assert split(y, group) == split(y, group)


def test_without_groups_the_split_is_the_one_1x_used():
    from sklearn.model_selection import train_test_split

    y = [i % 4 == 0 for i in range(80)]
    y = [int(v) for v in y]

    fit, test = split(y, None)
    expected_fit, expected_test = train_test_split(
        list(range(80)), test_size=training.HELD_OUT, random_state=training.SEED, stratify=y)

    assert (fit, test) == (list(expected_fit), list(expected_test))


def test_calibration_folds_never_split_a_group():
    group = [f"g{i // 3}" for i in range(90)]
    y = [1 if i % 3 == 0 and (i // 3) % 2 == 0 else 0 for i in range(90)]

    for fit, check in training.folds_for(y, group):
        assert not {group[i] for i in fit} & {group[i] for i in check}


# --------------------------------------------------------------------------
# training end to end
# --------------------------------------------------------------------------


def test_training_is_grouped_by_default_and_says_so(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)

    trained = run(matrix, outcomes, negatives=listed)

    assert trained.split == "grouped"


def test_training_can_still_use_the_1x_row_split(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)

    trained = run(matrix, outcomes, negatives=listed, grouped=False)

    assert trained.split == "row"


def test_a_threshold_is_chosen_for_each_stack_with_both_outcomes(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)

    trained = run(matrix, outcomes, negatives=listed)

    assert set(trained.stack_thresholds) <= {"react_vite", "node_express"}
    assert trained.stack_thresholds
    assert all(0 < cut < 1 for cut in trained.stack_thresholds.values())


def test_the_artifact_carries_the_split_and_the_stack_thresholds(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)

    path = save(run(matrix, outcomes, negatives=listed), tmp_path / "model.joblib")
    found = joblib.load(path)

    assert found["split"] == "grouped"
    assert found["stack_thresholds"]


def test_a_grouped_model_loads_and_judges_each_stack_on_its_own_point(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)
    trained = run(matrix, outcomes, negatives=listed)

    loaded = scoring.load(save(trained, tmp_path / "model.joblib"))

    for stack, cut in trained.stack_thresholds.items():
        assert loaded.threshold_for(stack) == pytest.approx(cut)


# --------------------------------------------------------------------------
# scoring with per-stack thresholds
# --------------------------------------------------------------------------


def model(**extra) -> Model:
    return Model(model=None, names=("a",), trained="2026-12-21", metrics={},
                 threshold=0.4, **extra)


def test_a_1x_model_judges_every_stack_on_one_threshold():
    made = model()

    assert made.threshold_for("node_express") == 0.4
    assert made.threshold_for(None) == 0.4


def test_a_stack_threshold_is_used_for_its_stack_only():
    made = model(stack_thresholds=(("node_express", 0.25),))

    assert made.threshold_for("node_express") == 0.25
    assert made.threshold_for("react_vite") == 0.4


def test_a_stack_enum_is_looked_up_by_its_value():
    from prodpilot.blueprint import Stack

    made = model(stack_thresholds=((Stack.NODE_EXPRESS.value, 0.3),))

    assert made.threshold_for(Stack.NODE_EXPRESS) == 0.3


def test_a_stack_threshold_outside_zero_and_one_is_refused(tmp_path: Path):
    matrix, outcomes, listed = family(tmp_path)
    path = save(run(matrix, outcomes, negatives=listed), tmp_path / "model.joblib")
    found = joblib.load(path)
    found["stack_thresholds"] = {"node_express": 1.5}
    joblib.dump(found, path)

    with pytest.raises(ScoreError, match="not a probability"):
        scoring.load(path)


def test_the_summary_reports_the_stack_thresholds():
    made = model(stack_thresholds=(("react_vite", 0.5),))

    assert made.to_dict()["stack_thresholds"] == {"react_vite": 0.5}
