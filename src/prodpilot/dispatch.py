"""Fix dispatch and MCP tool wiring for the bounded agentic loop.

templates.py, extraction.py and constraints.py each produce a fix contract for
one fix type. This module decides which of them owns a given issue, carries the
contract out to the IDE agent over MCP, and takes the agent's answer back. It
produces no fix content of its own.

It is not verify.py. The verdict on whether a fix actually worked is computed by
verify.py, which re-runs the rule's own checker, and arrives here through the
seam described below. Nothing here computes it and nothing here defaults it.

How dispatch is decided
-----------------------
By the fix_type field on the rule, read from the frozen store. The design lists
classification as the step before any fix is produced, and rules.py already
records that classification for all 50 rules, so nothing is re-derived here. An
issue whose fix type has no resolver is blocked, not guessed at.

The two contract forms
----------------------
The design defines two. STATIC and DYNAMIC-PARAMETRIC both produce the first,
where ProdPilot determines the content, so both arrive here as a templates
Instruction. DYNAMIC-DELEGATED produces the second, where ProdPilot supplies
only the boundary, and arrives as a constraints Delegation. Form records which
one the agent is holding so it never has to infer that from the field names.

The two seams
-------------
agent is the MCP side. It carries one contract to the IDE agent and returns what
the agent says it did. That answer is a Claim, and the name is the point: it is
a self-report and it is recorded, never believed.

verify is verify.py, verify.Verifier in practice. Given a rule id it re-runs
that rule's checker against the project on disk and answers whether the rule
passes now. Nothing in this module can answer that question, so nothing here
tries.

Why verify has no default
-------------------------
An agent's own report is never trusted, and verify.py is the one mechanism the
whole system depends on for correctness. A default would make a missing
verifier invisible: the loop would report RESOLVED and no test would fail. So
Fixer requires one and raises without it, which keeps a wrong wiring a loud
failure rather than a quiet pass.

One fix must not break another
-------------------------------
The verifier answers for the rule being fixed and nothing else, so on its own
it would call a change resolved even if that change broke a rule which passed
before it. Registering a route above existing middleware can do exactly that.
So Fixer also audits the project before and after every change and compares
the two. A rule that passed before and fails after is a regression: the change
is reverted from the files it named, the rule being fixed is blocked for manual
review rather than retried, and the regression is recorded. Retrying would not
help, since a content contract renders the same change every time.

The comparison is a full audit, run only when the files actually changed, so a
change that touched nothing costs nothing extra.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

from prodpilot import audit, constraints, extraction, templates, verify
from prodpilot.astchecks import SKIP_DIRS
from prodpilot.audit import Report, RuleResult
from prodpilot.constraints import Delegation
from prodpilot.findings import Status
from prodpilot.jsparse import parse_file
from prodpilot.rules import FixType, get_rule
from prodpilot.templates import Instruction

logger = logging.getLogger(__name__)


OUTSIDE = "the change reached outside the contract's boundary: {}"


class DispatchError(Exception):
    """Raised when an issue cannot be routed to a resolver."""


class Form(str, Enum):
    """Which of the two contract forms a fix is in."""

    CONTENT = "content"
    CONSTRAINT = "constraint"


# The mapping the design sets out. fix_type comes from rules.py and is the only
# input, so classification lives in one place and is not repeated here.
FORMS: dict[FixType, Form] = {
    FixType.STATIC: Form.CONTENT,
    FixType.DYNAMIC_PARAMETRIC: Form.CONTENT,
    FixType.DYNAMIC_DELEGATED: Form.CONSTRAINT,
}


@dataclass(frozen=True)
class Fix:
    """One rendered contract, ready to travel to the agent."""

    rule_id: str
    fix_type: FixType
    form: Form
    body: dict[str, str]

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "fix_type": self.fix_type.value,
            "form": self.form.value,
            "contract": self.body,
        }


@dataclass(frozen=True)
class Claim:
    """What the agent says it did.

    Deliberately not called a result. The design rules out acting on this, so
    it is carried for the record and for the delegated success rate the design
    asks to be tracked, and it never decides an outcome.
    """

    rule_id: str
    applied: bool
    summary: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "rule_id": self.rule_id,
            "applied": self.applied,
            "summary": self.summary,
        }


# The MCP side: carry one contract to the IDE agent, return what it reports.
Agent = Callable[[Fix], Claim]

# verify.py: given a rule id, re-run that rule's checker and answer whether the
# rule passes now. verify.verifier(root) builds one bound to a project, the same
# way extraction.resolver binds a root.
Verify = Callable[[str], bool]


def form_of(fix_type: FixType) -> Form:
    """Which contract form a fix type produces."""
    found = FORMS.get(fix_type)
    if found is None:
        raise DispatchError(f"no contract form is defined for {fix_type.value}")
    return found


def as_fix(payload: Instruction | Delegation) -> Fix:
    """Wrap a rendered contract from one of the three fix modules for transport.

    The fix type is taken from the frozen store rather than from which dataclass
    arrived. STATIC and DYNAMIC-PARAMETRIC both render an Instruction, so the
    class alone cannot tell them apart, and rules.py is the source of truth for
    the distinction in any case.
    """
    if not isinstance(payload, (Instruction, Delegation)):
        raise DispatchError(f"{type(payload).__name__} is not a fix contract")
    rule = get_rule(payload.rule_id)
    if rule is None:
        raise DispatchError(f"{payload.rule_id} is not a rule in the store")
    return Fix(rule.rule_id, rule.fix_type, form_of(rule.fix_type), payload.to_dict())


def instruct(root: str | Path, issue: RuleResult) -> Fix:
    """Render the contract for one issue in the form its fix type requires.

    Routing only. The content comes from the fix module unchanged. Kept at
    module level because producing a contract needs neither seam, so the MCP
    tool that only hands one out does not have to hold an agent or a verifier
    it would never call.
    """
    fix_type = issue.rule.fix_type
    if fix_type is FixType.STATIC:
        return as_fix(templates.render(issue, root))
    if fix_type is FixType.DYNAMIC_PARAMETRIC:
        return as_fix(extraction.render(extraction.load(root), issue))
    if fix_type is FixType.DYNAMIC_DELEGATED:
        return as_fix(constraints.render(issue))
    raise DispatchError(f"{issue.rule_id} has no resolver for {fix_type.value}")


def failing(report: Report, rule_id: str) -> RuleResult:
    """The failing issue for one rule in an audit report.

    Raises when the rule is not failing, since handing back an issue that is
    already passing would produce a fix for a problem the project does not have.
    """
    for issue in report.issues:
        if issue.rule_id == rule_id:
            return issue
    raise DispatchError(f"{rule_id} is not a failing rule in this audit")


@dataclass(frozen=True)
class Regression:
    """A fix that broke rules which passed before it."""

    rule_id: str
    broke: tuple[str, ...]
    reverted: bool

    @property
    def detail(self) -> str:
        undone = ("the change was reverted" if self.reverted
                  else "the change was not reverted and needs a person")
        return (f"fixing {self.rule_id} broke {', '.join(self.broke)}, which passed "
                f"before it, so {undone}")

    def to_dict(self) -> dict[str, object]:
        return {"rule_id": self.rule_id, "broke": list(self.broke),
                "reverted": self.reverted, "detail": self.detail}


def statuses(report: Report) -> dict[str, Status]:
    """Every assessed rule's status in one audit report."""
    return {r.rule_id: r.status for r in report.results}


def standing(root: str | Path) -> dict[str, Status] | None:
    """Every rule's status in the project as it is on disk now.

    None when the project cannot be audited, in which case there is nothing to
    compare against and no regression can be claimed either way.
    """
    try:
        return statuses(audit.run(root))
    except (OSError, ValueError) as exc:
        logger.warning("cannot audit %s to guard against regressions: %s", root, exc)
        return None


def broken(before: dict[str, Status], after: dict[str, Status],
           rule_id: str) -> tuple[str, ...]:
    """Rules that passed before a change and fail after it, other than the one fixed."""
    return tuple(sorted(
        r for r, status in before.items()
        if status is Status.PASS and r != rule_id
        and after.get(r) in (Status.FAIL, Status.UNPARSED)
    ))


def fingerprint(root: Path) -> tuple[tuple[str, int, int], ...]:
    """Size and modification time of every project file, to tell if any changed."""
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            try:
                stat = os.stat(os.path.join(folder, name))
            except OSError:
                continue
            out.append((os.path.join(folder, name), stat.st_size, stat.st_mtime_ns))
    return tuple(out)


def changed(before: tuple, after: tuple, root: Path) -> dict[str, bool]:
    """Files that differ between two fingerprints, each with whether it is new."""
    old = {path: rest for path, *rest in before}
    new = {path: rest for path, *rest in after}
    return {Path(p).relative_to(root).as_posix(): p not in old
            for p in old.keys() | new.keys() if old.get(p) != new.get(p)}


def strayed(rule_id: str, files, before: tuple, root: Path) -> tuple[str, ...]:
    """Files changed since a delegated contract was handed out that it did not allow."""
    if not constraints.covers(rule_id):
        return ()
    return constraints.outside(rule_id, files, changed(before, fingerprint(root), root))


def keep(root: Path, fix: Fix) -> dict[Path, bytes | None]:
    """The files a content contract can touch, as they are before it is applied."""
    kept: dict[Path, bytes | None] = {}
    for name in {str(fix.body.get("file_path") or ""), "package.json", ".env.example",
                 ".env.sample", ".env.template"} - {""}:
        path = root / name
        try:
            kept[path] = path.read_bytes() if path.is_file() else None
        except OSError:
            continue
    return kept


def restore(kept: dict[Path, bytes | None]) -> bool:
    """Put kept files back as they were, removing any that did not exist."""
    try:
        for path, data in kept.items():
            if data is None:
                path.unlink(missing_ok=True)
            elif not path.is_file() or path.read_bytes() != data:
                path.write_bytes(data)
    except OSError as exc:
        logger.warning("could not revert a change: %s", exc)
        return False
    return True


def outcome_of(result):
    """Turn one verification verdict into the outcome the loop speaks.

    Kept here rather than in verify.py so the loop vocabulary stays on this
    side of the seam, and kept in one place so the in process loop and the MCP
    report tool can never drift into reading the same verdict differently.

    A verdict of SKIPPED means the rule could not be evaluated against this
    project at all, which no number of retries would change, so it blocks
    rather than spending the budget.
    """
    from prodpilot.findings import Status
    from prodpilot.loop import Outcome, Step

    if result.passed:
        return Step(Outcome.RESOLVED, result.reason)
    if result.status is Status.SKIPPED:
        return Step(Outcome.BLOCKED, result.reason)
    return Step(Outcome.UNRESOLVED, result.reason)


class Fixer:
    """Routes issues to the resolver that owns their fix type.

    Holds the three resolvers the fix modules provide and hands each of
    them the same apply step, so the per fix type behaviour those modules built
    stays exactly as they built it. This class adds routing and the agent round
    trip, and the regression guard, nothing else.
    """

    def __init__(self, root: str | Path, agent: Agent, verify: Verify,
                 guard: bool = True) -> None:
        if agent is None or verify is None:
            raise DispatchError("Fixer needs both an agent and a verify step")
        self.root = Path(root)
        self.agent = agent
        self.verify = verify
        self.guard = guard
        self.regressions: list[Regression] = []
        self.seen: tuple[tuple, dict[str, Status] | None] | None = None
        self.known: dict[str, list[set]] = {}
        self.kept: dict[Path, bytes | None] = {}
        self.strays: dict[str, tuple[str, ...]] = {}
        # Two parallel records of the same events, kept side by side so what the
        # agent said and what the verifier found can be compared directly. The
        # delegated success rate the design asks for is measured from these.
        self.claims: list[Claim] = []
        self.verdicts: list[bool] = []
        self.resolvers = {
            FixType.STATIC: templates.resolver(self.apply, self.root),
            FixType.DYNAMIC_PARAMETRIC: extraction.resolver(self.apply, self.root),
            FixType.DYNAMIC_DELEGATED: constraints.resolver(self.apply),
        }

    def apply(self, payload: Instruction | Delegation) -> bool:
        """Send one contract to the agent, then return verify.py's verdict.

        This is the callable each fix module expects. The agent's claim is
        recorded and then set aside: the boolean returned is the verifier's,
        whatever the agent reported. A claim of failure is verified too, since
        an untrusted report is untrusted in both directions.

        The one exception is a regression. A change that broke another rule
        returns False whatever the verifier said, after reverting it, because a
        fix bought by breaking something else is not a fix.
        """
        fix = as_fix(payload)
        before = self.now() if self.guard else None
        mark = fingerprint(self.root) if fix.form is Form.CONSTRAINT else ()
        kept = keep(self.root, fix) if before is not None else {}
        self.kept = kept if fix.form is Form.CONTENT else {}
        claim = self.agent(fix)
        self.claims.append(claim)
        verdict = self.verify(fix.rule_id)
        self.verdicts.append(verdict)
        logger.info(
            "%s: agent claims applied=%s, verifier says passes=%s",
            fix.rule_id,
            claim.applied,
            verdict,
        )
        stray = strayed(fix.rule_id, fix.body.get("files") or (), mark, self.root)
        if stray:
            self.strays[fix.rule_id] = stray
            logger.warning("%s: changed outside its boundary: %s", fix.rule_id, ", ".join(stray))
            verdict = False
        if before is None:
            return verdict
        after = self.now()
        broke = broken(before, after, fix.rule_id) if after is not None else ()
        if not broke:
            return verdict
        # A constraint contract lets the agent choose what to edit, so the files
        # it named are not known to be all it touched. Only a content change,
        # which is fully determined, is put back automatically.
        reverted = fix.form is Form.CONTENT and restore(kept)
        found = Regression(fix.rule_id, broke, reverted)
        self.regressions.append(found)
        self.seen = None
        logger.warning("%s", found.detail)
        return False

    def now(self) -> dict[str, Status] | None:
        """Every rule's status as the files stand, audited only if they changed."""
        mark = fingerprint(self.root)
        if self.seen is None or self.seen[0] != mark:
            self.seen = (mark, standing(self.root))
        return self.seen[1]

    def instruct(self, issue: RuleResult) -> Fix:
        """The module level instruct, bound to this run's project root."""
        return instruct(self.root, issue)

    def resolve(self, issue: RuleResult, attempt: int):
        """The resolve step the loop controller calls, routed by fix type."""
        from prodpilot.loop import Outcome, Step

        pick = self.resolvers.get(issue.rule.fix_type)
        if pick is None:
            return Step(
                Outcome.BLOCKED,
                f"{issue.rule_id} has no resolver for {issue.rule.fix_type.value}",
            )
        # Earlier fixes change the project, so the finding this issue was queued
        # with may be gone, or may name a file that has since been dealt with.
        issue, before = self.fresh(issue)
        if issue is None:
            return Step(Outcome.RESOLVED, "an earlier change already made the rule pass")
        count = len(self.regressions)
        self.kept = {}
        step = pick(issue, attempt)
        if len(self.regressions) > count:
            return Step(Outcome.BLOCKED, self.regressions[-1].detail)
        if issue.rule_id in self.strays:
            return Step(Outcome.BLOCKED, OUTSIDE.format(", ".join(self.strays.pop(issue.rule_id))))
        if step.outcome is Outcome.UNRESOLVED:
            stuck = self.unread(issue.rule_id)
            left = {(f.file, f.line, f.detail) for f in (self.fresh(issue)[0] or issue).where}
            known = self.known.setdefault(issue.rule_id, [before])
            if left not in known:
                known.append(left)
                return Step(step.outcome, step.detail, progress=True)
            # The change did nothing for the rule, so it does not stay.
            restore(self.kept)
            # Read again now: a file this change itself broke is whole once more, and
            # the rule can be tried again.
            if stuck and not parse_file(self.root / stuck).ok:
                return Step(Outcome.BLOCKED, f"the rule cannot be confirmed while {stuck} cannot be "
                                             f"parsed, so the change was not kept")
        return step

    def unread(self, rule_id: str) -> str:
        """The file that keeps a rule from being decided, when no violation is left
        and only a file the parser cannot read stands in the way."""
        try:
            now = verify.check(self.root, rule_id)
        except (verify.VerifyError, OSError, ValueError):
            return ""
        return now.findings[0].file if now.status is Status.UNPARSED and now.findings else ""

    def fresh(self, issue: RuleResult) -> tuple[RuleResult | None, set]:
        """The issue as the project stands now, None when its rule passes."""
        try:
            now = verify.check(self.root, issue.rule_id)
        except (verify.VerifyError, OSError, ValueError):
            return issue, set()
        if now.passed and self.verify(issue.rule_id):
            return None, set()
        if now.status is Status.FAIL:
            issue = replace(issue, evidence=now.findings)
        return issue, {(f.file, f.line, f.detail) for f in issue.where}
