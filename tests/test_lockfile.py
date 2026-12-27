"""The lockfile is compared by reading and updated by the project's own manager."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from prodpilot import builds, lockfile
from prodpilot.lockfile import END, START, refresh, state

PKG = {"name": "p", "dependencies": {"express": "^4.18.0", "helmet": "^8.0.0"},
       "devDependencies": {"jest": "^29.0.0"}}


def npm(deps: dict, dev: dict | None = None, version: int = 3) -> str:
    return json.dumps({"lockfileVersion": version,
                       "packages": {"": {"dependencies": deps, "devDependencies": dev or PKG["devDependencies"]}}})


def project(root: Path, lock: str, text: str, pkg: dict = PKG) -> Path:
    (root / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
    (root / lock).write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize("lock, text, missing", [
    ("package-lock.json", npm(PKG["dependencies"]), ()),
    ("package-lock.json", npm({"express": "^4.18.0"}), ("helmet",)),
    ("package-lock.json", npm({"express": "^4.17.0", "helmet": "^8.0.0"}), ("express",)),
    ("package-lock.json", npm({"express": "^4.18.0"}, {"jest": "^29.0.0", "helmet": "^8.0.0"}), ("helmet",)),
    ("package-lock.json", '{"lockfileVersion": 1, "dependencies": {"express": {}, "jest": {}}}', ("helmet",)),
    ("yarn.lock", 'express@^4.18.0:\n  version "4.18.2"\n\n"helmet@^7.0.0", helmet@^8.0.0:\n  version "8.0.0"\n\n'
                  'jest@^29.0.0:\n  version "29.0.0"\n', ()),
    ("yarn.lock", 'express@^4.18.0:\n  version "4.18.2"\n\njest@^29.0.0:\n  version "29.0.0"\n', ("helmet",)),
    ("yarn.lock", '__metadata:\n  version: 8\n\n"express@npm:^4.18.0":\n  version: 4\n\n"jest@npm:^29.0.0":\n  v: 1\n',
     ("helmet",)),
    ("pnpm-lock.yaml", "importers:\n  .:\n    dependencies:\n      express:\n        specifier: ^4.18.0\n"
                       "    devDependencies:\n      jest:\n        specifier: ^29.0.0\n", ("helmet",)),
])
def test_what_the_lockfile_lacks_is_read_from_it(tmp_path: Path, lock: str, text: str, missing: tuple):
    found = state(project(tmp_path, lock, text))

    assert found.missing == missing and found.lock == lock
    assert found.ok is not bool(missing)


def test_a_project_without_a_lockfile_has_nothing_to_keep_in_step(tmp_path: Path):
    (tmp_path / "package.json").write_text(json.dumps(PKG), encoding="utf-8")
    assert state(tmp_path).ok


@pytest.fixture
def docker(monkeypatch):
    """A stand in for Docker that answers with a set reply and keeps what it was asked."""
    monkeypatch.setattr(builds, "images", lambda run=None: {24: "node:24"})
    asked: list[list[str]] = []

    def answering(code, out):
        def run(args, limit):
            asked.append(args)
            return code, out
        return run
    return asked, answering


def test_only_the_lockfile_is_written_and_the_project_is_mounted_read_only(tmp_path: Path, docker):
    asked, answering = docker
    root = project(tmp_path, "package-lock.json", npm({"express": "^4.18.0"}, version=2))
    before = (root / "package.json").read_bytes()
    new = npm(PKG["dependencies"], version=2)

    assert refresh(root, answering(0, f"noise\n{START}\n{new}\n{END}\nmore noise")).ok
    assert (root / "package-lock.json").read_text(encoding="utf-8").strip() == new
    assert (root / "package.json").read_bytes() == before
    assert sorted(p.name for p in root.iterdir()) == ["package-lock.json", "package.json"]
    assert f"{root.resolve()}:/src:ro" in asked[0]
    # Scripts of the project or its packages must not run, and the format stays.
    assert "--ignore-scripts" in asked[0][-1] and "--lockfile-version=2" in asked[0][-1]


def test_a_lockfile_in_step_starts_no_container(tmp_path: Path, docker):
    asked, answering = docker
    refresh(project(tmp_path, "package-lock.json", npm(PKG["dependencies"])), answering(1, ""))
    assert not asked


def test_packages_that_do_not_fit_leave_the_file_alone_and_say_why(tmp_path: Path, docker):
    _, answering = docker
    text = npm({"express": "^4.18.0"})
    root = project(tmp_path, "package-lock.json", text)
    found = refresh(root, answering(1, "npm error code ERESOLVE\nnpm error ERESOLVE could not resolve\n"))

    assert not found.ok and "ERESOLVE" in found.detail
    assert (root / "package-lock.json").read_text(encoding="utf-8") == text


def test_a_container_that_cannot_run_is_not_a_crash(tmp_path: Path, monkeypatch):
    def none(run=None):
        raise builds.BuildError("docker is not installed")

    monkeypatch.setattr(builds, "images", none)
    found = refresh(project(tmp_path, "package-lock.json", npm({})))
    assert not found.ok and "docker is not installed" in found.detail
