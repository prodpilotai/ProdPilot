# What was measured

Every number on this page was measured, and each says on what.

## How much of the ruleset needs a model

| Fix type | Rules | Share of 50 | Who decides the change |
| --- | --- | --- | --- |
| Static | 28 | 56% | ProdPilot, the same change for every project, placed by the project's source |
| Parametric | 16 | 32% | ProdPilot, with values read from the project |
| Delegated | 6 | 12% | Your agent, within a boundary ProdPilot sets |

The six delegated rules are GIT-003, GIT-007, STR-001, STR-002, STR-003 and
STR-004. `determinism_ratio()` in `src/prodpilot/rules.py` computes the 88% from the
ruleset itself, and `tests/test_rules.py` checks it.

## Does a repaired project still work

500 public repositories were repaired without a model, and each project was run
before and after by checks that are independent of ProdPilot's rules: whether it
installs, builds and starts, whether its container builds and runs, and whether it
gives the same answers. Half of the repositories were kept aside while version 2.0
was made, and the figures below are from that half.

| | 1.1.0 | 2.0.0 |
| --- | --- | --- |
| Projects that lost something that worked | 29 of 247 (11.7%) | 6 of 248 (2.4%) |
| Violations removed, of those ProdPilot has a fix for, by the same rules | 71.7% | 71.0% |

Version 2.0 does not repair more than 1.1. It repairs about as much and breaks far
less. In the six projects every edit had passed its rule's checker, which is why
`prodpilot verify --behaviour` exists: a rule's checker answers only for its rule.

## Delegated fixes with a live agent

The structural rules were given to agents built on two language models, one session
for each violation found in the same repositories, with the contracts of version
1.1.0. The rule's checker and a full audit decided the outcome.

| Model | Sessions | Rule satisfied | Another rule broken |
| --- | --- | --- | --- |
| deepseek-flash | 83 | 74 (89.2%) | 0 |
| deepseek-v4-pro | 30 | 28 (93.3%) | 0 |

When the agent sees ProdPilot's verdict before it reports, no session claimed a fix
the checker did not confirm. Without that verdict, 94 of 888 reported fixes (10.6%)
were not confirmed. Results with another model will differ.

## Fixes on the sample projects

The samples in `tests/samples`, repaired by version 2.0.0 with each exact change
applied as written; see [pipeline.md](pipeline.md). An instance is one rule on one
sample for which at least one change was sent.

| Fix type | Instances | Contracts sent | First attempt verified | Verified within budget | Passing at the end of the run | Applied as written, verified |
| --- | --- | --- | --- | --- | --- | --- |
| STATIC | 134 | 150 | 126 of 134 (94.0%) | 134 of 134 (100.0%) | 134 of 134 (100.0%) | 134 of 150 (89.3%) |
| DYNAMIC-PARAMETRIC | 48 | 50 | 47 of 48 (97.9%) | 47 of 48 (97.9%) | 47 of 48 (97.9%) | 47 of 50 (94.0%) |
| DYNAMIC-DELEGATED | 9 | 27 | 0 of 9 (0.0%) | 0 of 9 (0.0%) | 0 of 9 (0.0%) | none |

A rule that fails in several files needs one change for each, which is why more
changes were sent than there are instances. The delegated instances are not verified
because no agent took part in this run; the section above has the result with one.
Where a project is ambiguous or cannot take a fix, ProdPilot refuses first: 14 of 62
parametric instances, each with the reason in [pipeline.md](pipeline.md).

## The deployability model

The model's estimate is shown beside the gate's decision and does not make it. With
whole repositories held out, its design scores a ROC AUC of 0.895 (95% interval 0.845
to 0.934), which cannot be told apart from asking whether the project builds. The
gate therefore asks for the build. The earlier 1.x evaluation is in
[evaluation.md](evaluation.md).
