"""The behaviour check: what it asks, what it compares, and when it does not judge."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from prodpilot import behaviour, builds
from prodpilot.behaviour import MARK, Seen, addresses, check, compare

APP = ('const express = require("express");\nconst app = express();\nconst users = require("./users");\n'
       'app.get("/", (q, s) => s.json({ a: 1 }));\napp.get("/item/:id", (q, s) => s.json({ id: "1" }));\n'
       'app.get("/account/delete", (q, s) => s.end());\napp.post("/new", (q, s) => s.end());\n'
       'app.use("/users", users);\napp.listen(process.env.PORT || 3000);\n')
USERS = 'const r = require("express").Router();\nr.get("/all", (q, s) => s.json([{ n: 1 }]));\nmodule.exports = r;\n'


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir()
    (root / "package.json").write_text(json.dumps(
        {"name": "app", "scripts": {"start": "node app.js"}, "dependencies": {"express": "^4.18.0"}}))
    (root / "app.js").write_text(APP)
    (root / "users.js").write_text(USERS)
    for args in (["init", "-q"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--no-verify", "-m", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


def test_only_addresses_that_can_be_read_safely_are_asked_for(repo: Path):
    asked = addresses(repo)

    assert {"/", "/item/1", "/users/all"} <= set(asked)
    assert not any("delete" in a for a in asked) and "/new" not in asked


OK = Seen(True, True, {"/": [200, "text/html", None], "/j": [200, "application/json", {"a": "number"}],
                       "/gone": [404, "text/html", None]})


@pytest.mark.parametrize("answers, said", [
    ({**OK.answers, "/gone": [200, "text/html", None]}, []),
    ({**OK.answers, "/": [404, "text/html", None]}, ["GET / changed its status, 200 to 404"]),
    ({**OK.answers, "/": [200, "text/plain", None]}, ['GET / changed its content type, "text/html" to "text/plain"']),
    ({**OK.answers, "/j": [200, "application/json", {}]}, ['GET /j changed its JSON shape, {"a": "number"} to {}']),
    ({**OK.answers, "/": ["no answer"]}, ['GET / changed its status, 200 to "no answer"']),
])
def test_a_difference_is_named_by_address_and_kind(answers, said):
    assert list(compare(OK, Seen(True, True, answers))) == said


def test_a_project_that_stops_installing_or_starting_is_a_change():
    assert "no longer installs" in compare(OK, Seen(reason="ERESOLVE"))[0]
    assert "no longer starts" in compare(OK, Seen(True, reason="Cannot find module"))[0]


def scripted(monkeypatch, *replies):
    """Docker answering with each reply in turn, the original first."""
    monkeypatch.setattr(builds, "images", lambda run=None: {24: "node:24"})
    asked, left = [], list(replies)

    def run(args, limit):
        asked.append(args)
        return left.pop(0)
    return asked, run


def said(started=True, **answers) -> tuple[int, str]:
    body = {"started": started, "answers": {k.replace("_", "/"): v for k, v in answers.items()}}
    return 0, f"{MARK}installed\n{MARK}{json.dumps(body)}\nError: refused\n"


def test_the_two_copies_are_the_ref_and_the_disk_and_get_the_same_requests(repo: Path, monkeypatch):
    (repo / "app.js").write_text(APP.replace('app.get("/item/:id"', 'app.get("/v2/item/:id"'))
    asked, run = scripted(monkeypatch, said(_=[200, "", None]), said(_=[200, "", None]))
    found = check(repo, "HEAD", run)

    mounts = [next(a for a in args if a.endswith(":/src:ro")) for args in asked]
    asks = [next(a for a in args if a.startswith("ASKS=")) for args in asked]
    assert found.same and found.compared == 1
    assert mounts[0] != mounts[1] == f"{repo.resolve()}:/src:ro"
    assert asks[0] == asks[1] and '"/item/1"' in asks[0], "the original decides what is asked"
    left = subprocess.run(["git", "worktree", "list"], cwd=repo, capture_output=True, text=True).stdout
    assert len(left.strip().splitlines()) == 1


def test_an_application_that_did_not_start_before_is_not_judged(repo: Path, monkeypatch):
    _, run = scripted(monkeypatch, said(False), said(False))
    found = check(repo, "HEAD", run)

    assert not found.judged and not found.same
    assert "Error: refused" in found.detail


@pytest.mark.parametrize("found, code", [
    (behaviour.Result("p", "HEAD", True, 3), 0),
    (behaviour.Result("p", "HEAD", True, 3, ("GET / changed",)), 1),
    (behaviour.Result("p", "HEAD", False), 2),
])
def test_the_command_exits_by_what_was_found(monkeypatch, found, code):
    from typer.testing import CliRunner

    from prodpilot.cli import app

    monkeypatch.setattr(behaviour, "check", lambda project, ref: found)
    assert CliRunner().invoke(app, ["verify", "--behaviour", "."]).exit_code == code
    assert CliRunner().invoke(app, ["verify", "."]).exit_code == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_probe_is_valid_javascript(tmp_path: Path):
    (tmp_path / "p.js").write_text(behaviour.PROBE, encoding="utf-8")
    assert subprocess.run(["node", "--check", str(tmp_path / "p.js")], capture_output=True).returncode == 0
