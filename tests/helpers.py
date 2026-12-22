"""Shared constants and subprocess helpers for the fixture tests."""
import json
import os
import pathlib
import subprocess
import sys

import gitstate

LG = pathlib.Path(__file__).resolve().parents[1]
CORE = LG / "src" / "logic_gate" / "core"
LG_BIN = LG / "scripts" / "lg"

SPEC = """\
:- dynamic criterion/3, expected_const/3, protected_path/1, allowed_change/1,
           allowed_prefix/1, forbidden_import/2, source_dir/1, test_dir/1.
criterion(ac1, test, 'double() doubles').
criterion(ac2, policy(protected_unchanged), 'The spec is not modified').
protected_path('verify/spec.pl').
allowed_prefix('pkg/').
source_dir('pkg/').
test_dir('pkg/tests/').
"""
TEST = """\
import pytest
from pkg.mod import double

@pytest.mark.criterion("ac1")
def test_double():
    assert double(2) == 4
"""
CODE = "def double(x):\n    return 2 * x\n"


def sh(cwd: pathlib.Path, *cmd: str, check: bool = True, stdin: str | None = None,
       env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True, input=stdin,
                          env=None if env is None else {**os.environ, **env})


def git(repo: pathlib.Path, *args: str) -> str:
    return sh(repo, "git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args).stdout


TEST_CMD = f"{sys.executable} -m pytest -q -m criterion"


def freeze(repo: pathlib.Path, slug: str = "t1") -> None:
    sh(repo, sys.executable, str(LG_BIN), "freeze", slug, "--src", "pkg", "--test-cmd", TEST_CMD)


def release(repo: pathlib.Path) -> None:
    sh(repo, sys.executable, str(LG_BIN), "release")


def hook(repo: pathlib.Path, tool: str = "Edit", event: str = "PostToolUse") -> None:
    payload = {"cwd": str(repo), "hook_event_name": event, "tool_name": tool, "tool_input": {}}
    sh(repo, sys.executable, str(CORE / "trace_hook.py"), stdin=json.dumps(payload))


def write(repo: pathlib.Path, name: str, text: str, tool: str = "Write") -> None:
    (repo / name).write_text(text)
    hook(repo, tool)


# How each harness marks the commands it runs; "agy" is recorded as actor "agent".
ACTOR_ENV = {"agent": {"CLAUDECODE": "1"}, "agy": {"ANTIGRAVITY_AGENT": "1"},
             "user": {"LG_ACTOR": "user"}, "unknown": {}}


def run_tests(repo: pathlib.Path, actor: str = "agent") -> int:
    """pytest as `actor` would run it: Claude Code sets CLAUDECODE=1, agy ANTIGRAVITY_AGENT=1,
    lg sets LG_ACTOR."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDECODE", "ANTIGRAVITY_AGENT", "LG_ACTOR")}
    return subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=repo,
                          env={**env, **ACTOR_ENV[actor]}, capture_output=True,
                          text=True, check=False).returncode


def steps(repo: pathlib.Path, slug: str = "t1") -> list[dict[str, str]]:
    path = repo / ".git" / "logic-gate" / slug / "trace.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def trace(repo: pathlib.Path, slug: str = "t1") -> list[tuple[str, str]]:
    return [(s["tool"], s["arg"]) for s in steps(repo, slug)]


def extract(repo: pathlib.Path, *args: str) -> list[str]:
    sh(repo, sys.executable, "verify/extract_facts.py", "--src", "pkg", *args)
    return (repo / "verify" / "facts.pl").read_text().splitlines()


def changed(facts: list[str]) -> set[str]:
    return {f[len("changed_file('"):-len("').")] for f in facts if f.startswith("changed_file(")}


def no_results(repo: pathlib.Path) -> pathlib.Path:
    """Empty pytest results for the current work tree, and an empty trace, in ignored build/."""
    build = repo / "build"
    build.mkdir(exist_ok=True)
    doc = {"tree": gitstate.worktree_tree(repo), "results": []}
    (build / "test_results.json").write_text(json.dumps(doc))
    (build / "empty.jsonl").write_text("")
    return build / "empty.jsonl"


def gate(repo: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return sh(repo, "swipl", "verify/run.pl", check=False)
