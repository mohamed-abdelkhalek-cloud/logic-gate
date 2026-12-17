"""Shared constants and subprocess helpers for the fixture tests."""
import json
import pathlib
import subprocess
import sys

LG = pathlib.Path(__file__).resolve().parents[1]
CORE = LG / "core"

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
       ) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True, input=stdin)


def git(repo: pathlib.Path, *args: str) -> str:
    return sh(repo, "git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args).stdout


def freeze(repo: pathlib.Path, slug: str = "t1") -> None:
    sh(repo, sys.executable, "verify/freeze.py", slug, "--src", "pkg")


def hook(repo: pathlib.Path, tool: str = "Edit", event: str = "PostToolUse") -> None:
    payload = {"cwd": str(repo), "hook_event_name": event, "tool_name": tool, "tool_input": {}}
    sh(repo, sys.executable, str(CORE / "trace_hook.py"), stdin=json.dumps(payload))


def write(repo: pathlib.Path, name: str, text: str, tool: str = "Write") -> None:
    (repo / name).write_text(text)
    hook(repo, tool)


def run_tests(repo: pathlib.Path) -> int:
    return sh(repo, sys.executable, "-m", "pytest", "-q", check=False).returncode


def trace(repo: pathlib.Path, slug: str = "t1") -> list[tuple[str, str]]:
    path = repo / ".git" / "logic-gate" / slug / "trace.jsonl"
    return [(s["tool"], s["arg"]) for s in map(json.loads, path.read_text().splitlines())]


def extract(repo: pathlib.Path, *args: str) -> list[str]:
    sh(repo, sys.executable, "verify/extract_facts.py", "--src", "pkg", *args)
    return (repo / "verify" / "facts.pl").read_text().splitlines()


def changed(facts: list[str]) -> set[str]:
    return {f[len("changed_file('"):-len("').")] for f in facts if f.startswith("changed_file(")}


def no_results(repo: pathlib.Path) -> pathlib.Path:
    """Empty pytest results and an empty trace under the ignored build/ dir."""
    build = repo / "build"
    build.mkdir(exist_ok=True)
    (build / "test_results.json").write_text("[]")
    (build / "empty.jsonl").write_text("")
    return build / "empty.jsonl"


def gate(repo: pathlib.Path) -> subprocess.CompletedProcess[str]:
    return sh(repo, "swipl", "verify/run.pl", check=False)
