"""Edits outside a delegated contract are seen, though the rule's checker passes."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from prodpilot import audit, constraints, dispatch
from prodpilot.dispatch import Claim, Fixer
from prodpilot.loop import Outcome
from prodpilot.verify import verifier

BAD = 'const User = require("../models/user");\nexports.all = async (req, res) => res.json(await User.find());\n'
CLEAN = 'const users = require("../services/users");\nexports.all = async (req, res) => res.json(await users.all());\n'
SERVICE = 'const User = require("../models/user");\nexports.all = () => User.find();\n'


@pytest.fixture
def root(tmp_path: Path) -> Path:
    for path, text in {
        "package.json": json.dumps({"name": "p", "dependencies": {"express": "^4.18.0"}}),
        "app.js": 'const express = require("express");\nconst app = express();\napp.get("/", (q, s) => s.end());\n',
        "controllers/a.js": BAD, "controllers/b.js": BAD, "controllers/a.test.js": BAD,
    }.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    return tmp_path


def issue(root: Path, rule_id: str = "STR-001"):
    return dispatch.failing(audit.run(root), rule_id)


def author(root: Path, extra: dict[str, str]):
    """An agent that fixes both controllers and also writes the extra files."""
    def agent(fix):
        for path, text in {"controllers/a.js": CLEAN, "controllers/b.js": CLEAN,
                           "services/users.js": SERVICE, **extra}.items():
            (root / path).parent.mkdir(exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
        return Claim(fix.rule_id, True, "done")
    return agent


def test_one_contract_names_every_file_that_fails(root: Path):
    """The rule passes only when the last file is clean, so one file is not enough."""
    contract = dispatch.instruct(root, issue(root)).body

    assert contract["files"] == ["controllers/a.js", "controllers/b.js"]
    assert "controllers/b.js" in contract["violation"]


def test_work_inside_the_boundary_resolves(root: Path):
    fixer = Fixer(root, author(root, {}), verifier(root))
    assert fixer.resolve(issue(root), 1).outcome is Outcome.RESOLVED


def test_an_agent_that_says_it_failed_is_checked_all_the_same(root: Path):
    done = author(root, {})
    fixer = Fixer(root, lambda fix: replace(done(fix), applied=False), verifier(root))
    assert fixer.resolve(issue(root), 1).outcome is Outcome.RESOLVED


def test_an_edit_outside_the_boundary_does_not(root: Path):
    fixer = Fixer(root, author(root, {"controllers/a.test.js": CLEAN, "notes.md": "x"}), verifier(root))
    step = fixer.resolve(issue(root), 1)

    assert step.outcome is Outcome.BLOCKED
    assert "controllers/a.test.js, notes.md" in step.detail


@pytest.mark.parametrize("rule_id, files, changed, out", [
    ("STR-002", ["routes/a.js"], {"controllers/x.js": True, "routes/b.js": False}, ("routes/b.js",)),
    ("STR-003", ["src/main.jsx"], {"src/main.jsx": False, "src/Boundary.jsx": True}, ()),
    ("STR-003", ["src/main.jsx"], {"src/A.jsx": True, "src/B.jsx": True}, ("src/B.jsx",)),
    ("STR-004", ["src/App.jsx"], {"src/Home.jsx": False}, ("src/Home.jsx",)),
    ("GIT-003", [], {"anything.js": False}, ()),
])
def test_how_far_each_contract_reaches(rule_id, files, changed, out):
    assert constraints.outside(rule_id, files, changed) == out


class Tools:
    """The server's tools, called in process."""

    def __init__(self):
        self.held = {}

    def tool(self, name, **_):
        def keep(fn):
            self.held[name] = fn
            return fn
        return keep


@pytest.fixture
def tools(monkeypatch):
    from prodpilot import server

    monkeypatch.setattr(server, "HANDED", {})
    found = Tools()
    server.register_tools(found)
    return found.held["prodpilot_fix_instruction"], found.held["prodpilot_fix_applied"]


def test_the_report_tool_names_the_stray_edit_until_it_is_undone(root: Path, tools):
    ask, report = tools
    fix = ask(str(root), "STR-001")["fix"]
    author(root, {"app.js": "1;\n"})(dispatch.Fix(fix["rule_id"], None, None, {}))
    said = report(str(root), "STR-001", True)

    assert said["verdict"]["passed"] and not said["verified"]
    assert said["outcome"] == "unresolved" and said["outside"] == ["app.js"]


def test_the_report_tool_asks_for_the_lockfile_a_fix_left_behind(root: Path, tools):
    ask, report = tools
    lock = {"lockfileVersion": 3, "packages": {"": {"dependencies": {"express": "^4.18.0"}}}}
    (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    fix = ask(str(root), "SEC-002")["fix"]
    from prodpilot.applying import write
    from prodpilot.dispatch import Form
    from prodpilot.rules import FixType
    write(root, dispatch.Fix("SEC-002", FixType.STATIC, Form.CONTENT, fix["contract"]))
    said = report(str(root), "SEC-002", True)

    assert said["outcome"] == "unresolved" and "npm install --package-lock-only" in said["detail"]

    lock["packages"][""]["dependencies"] = json.loads((root / "package.json").read_text())["dependencies"]
    (root / "package-lock.json").write_text(json.dumps(lock), encoding="utf-8")
    assert report(str(root), "SEC-002", True)["outcome"] == "resolved"
