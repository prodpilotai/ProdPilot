"""The scoring gate: decide whether a project may deploy, and loop if not.

The gate has three conditions: the audit engine's 0 to 100 score meets a threshold,
no critical rule is failing, and the project builds. In 1.x the third was a model
trained on real Render outcomes, which had to put the project at its operating
point. Since 2.0.0 that estimate is reported beside the decision and no longer
makes it; estimate says why.

Where the threshold comes from
------------------------------
The report has four bands: 0 to 39 Not Ready, 40 to 69 Needs Work, 70 to 89
Nearly Ready, 90 to 100 Production Ready.

So the number is a judgment call, recorded here rather than left implicit. It is
90, the lower bound of the only band that claims the project is ready for
production. Deploying something the report itself labels Nearly Ready would
contradict the label, and no lower boundary describes a deployable state.

Why a score alone does not open the gate
----------------------------------------
audit.py applies no blocker cap. A project that fails one P0 and passes
everything else still scores in the nineties, and capping that is deployment
policy, which belongs here.

That is measurable rather than hypothetical. One failed P0 with everything else
passing scores 93 on the Node ruleset and 91 on React, both clear of 90. Since
P0 means critical, a gate on the score alone would deploy a project with a
critical failure still open. So the gate requires both: the score meets the
threshold, and no P0 rule is failing. The two conditions are reported
separately, so the policy can be changed without touching the score.

How looping again works
-----------------------
Below the threshold the loop runs again, up to the ceiling. The controller in
loop.py takes a requeue callable, calls it after each cycle, and enforces the
ceiling of five itself. This module supplies that callable and nothing more: it
re-audits through reaudit.py, and hands back the issues the project still has,
or nothing at all once the gate is satisfied. The ceiling, the retry budget and
the manual review records all stay exactly where loop.py put them.

The final score is measured once more after the loop ends rather than reused
from the last requeue, because the decision that reaches a developer should come
from a reading taken after the last change, not before it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from prodpilot import audit, builds, lockfile, reaudit, scoring
from prodpilot.builds import Build, BuildError
from prodpilot.audit import RuleResult, band_of
from prodpilot.detection import DetectionError
from prodpilot.features import FeatureError
from prodpilot.loop import CEILING, Loop, Resolve, Review
from prodpilot.reaudit import Reaudit
from prodpilot.scoring import ScoreError

logger = logging.getLogger(__name__)

# The lower bound of the Production Ready band. See the module docstring for why
# this number and not another.
THRESHOLD = 90


@dataclass(frozen=True)
class Decision:
    """What the gate decided, and everything a caller needs to act on it."""

    project: str
    ready: bool
    reason: str
    threshold: int
    score: int | None = None
    band: str | None = None
    cycles: int = 0
    stopped: str = ""
    resolved: tuple[str, ...] = field(default_factory=tuple)
    blockers: tuple[str, ...] = field(default_factory=tuple)
    review: tuple[Review, ...] = field(default_factory=tuple)
    chance: float | None = None
    operating: float | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "project": self.project,
            "ready": self.ready,
            "reason": self.reason,
            "threshold": self.threshold,
            "score": self.score,
            "band": self.band,
            "deploy_chance": round(self.chance, 4) if self.chance is not None else None,
            "operating_point": (round(self.operating, 4)
                                if self.operating is not None else None),
            "cycles": self.cycles,
            "stopped": self.stopped,
            "resolved": list(self.resolved),
            "blockers": list(self.blockers),
            "manual_review": [r.to_dict() for r in self.review],
        }

    def summary(self) -> str:
        state = "ready to deploy" if self.ready else "not ready"
        return (
            f"{self.project}: {state}, {self.reason}. "
            f"{self.cycles} cycle(s), {len(self.resolved)} rule(s) fixed, "
            f"{len(self.review)} for manual review"
        )


def reading(result: Reaudit) -> int | None:
    """The score the gate compares against its threshold, and the band's source.

    The audit engine's own 0 to 100 score, as gate.py built it.

    Replacing this with the calibrated model's probability, with the threshold
    and the bands unchanged, was measured on the real dataset and cannot work.
    The model is honest: its probabilities match observed deploy rates. And no
    project in 675 real projects reaches a calibrated 0.9, not even with every
    failing rule set to passing: on the model trained with the build result, the
    highest estimate is 0.802 as audited and 0.887 fully fixed. Much of what
    makes a deployment fail, a database it needs or a secret it lacks, is
    outside anything the audit measures, so the model cannot be that sure. A
    gate at 90 on the probability would never open, and ProdPilot would never
    deploy.

    The model trained before the build result existed was not fit to gate React:
    with every failing rule cleared, React projects that deployed and ones that
    did not fell to the same estimate. The model trained with it is, and the
    evidence is recorded beside VETO, where the decision is set.

    So the audit score keeps its place, with its threshold of 90, its blocker
    rule and its bands, and the model is asked a separate question in estimate:
    is the chance this project really deploys at or above the operating point
    training.py chose. In 2.0.0 that question is still asked and no longer
    decides.
    """
    return result.score


def build_of(result: Reaudit) -> Build:
    """Whether the project builds, from module builds, held until a file changes.

    Raises BuildError when the check could not run at all.
    """
    if not result.root:
        raise BuildError("the re-audit does not say where the project is")
    return builds.cached(result.root, result.report.stack.value)


def estimate(result: Reaudit) -> tuple[float | None, float | None]:
    """The model's chance this project really deploys, and its operating point.

    Advisory since 2.0.0: it is reported beside the score and decides nothing.
    Evaluated with whole repositories held out, it could not be told apart from
    the plain rule that the project builds, on either stack, and it missed about
    half of the few Express projects that deployed. So clears asks for the build
    itself.

    A model that cannot be loaded, or a build that could not be determined,
    gives no estimate rather than a guess.
    """
    if result.report is None:
        return None, None
    try:
        found = build_of(result)
    except BuildError as exc:
        logger.error("no deployability estimate for %s: the build check could not "
                     "run: %s", result.project, exc)
        return None, None
    if found.built is None:
        logger.error("no deployability estimate for %s: its build was undetermined, "
                     "%s", result.project, found.reason)
        return None, None
    try:
        return scoring.estimate(result.report, found.built)
    except (ScoreError, FeatureError) as exc:
        logger.error("no deployability estimate for %s: %s", result.project, exc)
        return None, None


def clears(result: Reaudit, threshold: int = THRESHOLD) -> tuple[bool, str]:
    """Whether a re-audit opens the gate, and the reason either way.

    Three conditions, all of which must hold, checked in this order: no critical
    rule still failing, the audit score at the threshold, and a build that succeeds with
    Render's own build command. The audit comes first, so a project the fix loop
    has not finished with is never built.

    Fails closed. A project that could not be audited, or whose build could not
    be determined, does not deploy.
    """
    if not result.ok or result.report is None:
        return False, result.reason or "the project could not be audited"

    score = reading(result)
    blockers = [r.rule_id for r in result.report.blockers]

    if blockers:
        return False, (
            f"score {score} but {len(blockers)} critical rule(s) still fail: "
            f"{', '.join(blockers)}"
        )
    if score is None or score < threshold:
        return False, f"score {score} is below the threshold of {threshold}"

    met = f"score {score} meets the threshold of {threshold} with no critical failures"
    try:
        found = build_of(result)
    except BuildError as exc:
        return False, f"{met}, but the build check could not run: {exc}"
    if found.built is None:
        return False, f"{met}, but whether it builds is unknown: {found.reason}"
    if not found.built:
        return False, f"{met}, but the project does not build: {found.reason}"
    chance, _ = estimate(result)
    said = f"; the model puts its chance of deploying at {chance:.0%}, which is advisory" if chance is not None else ""
    return True, f"{met}, and the project builds{said}"


def run(
    root: str | Path,
    resolve: Resolve,
    threshold: int = THRESHOLD,
    ceiling: int = CEILING,
) -> Decision:
    """Audit, fix, re-audit, and decide, looping while the gate stays shut.

    resolve is loop.py's resolve step, normally dispatch.Fixer.resolve with a
    real verifier behind it. This module never touches a fix itself.

    Never raises for a project that cannot be read. The caller has to be able to
    refuse on a decision rather than crash on an exception, so an unreadable or
    undetectable project comes back as a decision that is not ready.
    """
    base = Path(root)
    name = base.name or str(base)

    try:
        first = audit.run(base)
    except (NotADirectoryError, DetectionError, OSError) as exc:
        logger.warning("gate cannot audit %s: %s", base, exc)
        return Decision(project=name, ready=False, reason=str(exc), threshold=threshold)

    def requeue(cycle) -> Sequence[RuleResult]:
        """What loop.py asks for after each cycle: the issues that remain.

        Returning nothing stops the loop, which is how the gate being satisfied
        ends the run. The ceiling belongs to loop.py and is not consulted here.
        """
        lockfile.refresh(base)
        result = reaudit.after(base)
        passed, why = clears(result, threshold)
        logger.info("after cycle %s: %s", cycle.number, why)
        if passed or not result.ok:
            return ()
        return result.report.issues

    done = Loop(resolve, requeue, ceiling=ceiling).run(first.issues)
    locked = lockfile.refresh(base)
    if not locked.ok:
        logger.warning("%s: %s", base.name, locked.detail)
    final = reaudit.after(base, done)
    passed, why = clears(final, threshold)

    # The band is computed from the gate's own reading rather than taken off the
    # report, so the score and the band always describe the same number. The
    # model's estimate travels beside them, so a developer sees both numbers.
    score = reading(final)
    chance, operating = estimate(final) if final.ok else (None, None)
    decision = Decision(
        project=final.project or name,
        ready=passed,
        reason=why,
        threshold=threshold,
        score=score,
        band=band_of(score).value if score is not None else None,
        cycles=done.iterations,
        stopped=done.stopped.value,
        resolved=done.resolved,
        blockers=tuple(r.rule_id for r in final.report.blockers) if final.ok else (),
        review=done.review,
        chance=chance,
        operating=operating,
    )
    logger.info("%s", decision.summary())
    return decision
