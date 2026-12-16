"""Fixture tests for local mode: install, freeze, trace hook, pytest runs, extractor, gate.

Each test builds a throwaway git repo and drives the real entry points as
subprocesses, the way Claude Code and a developer would.
"""
import json
import pathlib
import shutil
import subprocess
import sys

import pytest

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


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> pathlib.Path:
    files = {
        ".gitignore": "__pycache__/\n.pytest_cache/\nbuild/\n",
        "pytest.ini": "[pytest]\n",
        "pkg/__init__.py": "",
        "pkg/mod.py": "",
        "pkg/tests/__init__.py": "",
        "README": "base\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    sh(tmp_path, str(LG / "scripts" / "install-local.sh"), str(tmp_path))
    (tmp_path / "verify" / "spec.pl").write_text(SPEC)
    return tmp_path


def freeze(repo: pathlib.Path, slug: str = "t1") -> None:
    sh(repo, sys.executable, "verify/freeze.py", slug)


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


# ---------- install ----------

def test_install_ignores_everything_it_adds(repo: pathlib.Path) -> None:
    assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""


def test_install_refuses_tracked_conftest(tmp_path: pathlib.Path) -> None:
    (tmp_path / "conftest.py").write_text("")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    res = sh(tmp_path, str(LG / "scripts" / "install-local.sh"), str(tmp_path), check=False)
    assert res.returncode == 1 and "tracked" in res.stderr


# ---------- changed files: read-only, untracked, renames, baseline ----------

def test_extract_never_stages(repo: pathlib.Path) -> None:
    (repo / "pkg" / "mod.py").write_text(CODE)
    (repo / "pkg" / "new.py").write_text("")
    facts = extract(repo, "--base", "HEAD", "--trace", str(no_results(repo)))
    assert changed(facts) == {"pkg/mod.py", "pkg/new.py"}
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_rename_reports_old_and_new_path(repo: pathlib.Path) -> None:
    git(repo, "mv", "README", "README.md")
    facts = extract(repo, "--base", "HEAD", "--trace", str(no_results(repo)))
    assert changed(facts) == {"README", "README.md"}


def test_files_dirty_before_freeze_are_not_blamed(repo: pathlib.Path) -> None:
    (repo / "clutter.txt").write_text("mine")
    (repo / "README").write_text("local edit\n")
    freeze(repo)
    no_results(repo)
    assert changed(extract(repo, "--slug", "t1")) == set()

    (repo / "clutter.txt").write_text("touched by the agent")
    git(repo, "checkout", "README")  # reverting a pre-existing edit is also a change
    assert changed(extract(repo, "--slug", "t1")) == {"clutter.txt", "README"}


def test_spec_edit_after_freeze_breaks_protection(repo: pathlib.Path) -> None:
    freeze(repo)
    (repo / "verify" / "spec.pl").write_text(SPEC.replace("ac2, policy", "ac2, test"))
    no_results(repo)
    assert "verify/spec.pl" in changed(extract(repo, "--slug", "t1"))


def test_missing_src_dir_fails_loudly(repo: pathlib.Path) -> None:
    freeze(repo)
    no_results(repo)
    res = sh(repo, sys.executable, "verify/extract_facts.py", "--slug", "t1", "--src", "nope",
             check=False)
    assert res.returncode != 0 and "nope" in res.stderr


# ---------- freeze ----------

def test_refreeze_same_slug_is_refused(repo: pathlib.Path) -> None:
    freeze(repo)
    sh(repo, sys.executable, "verify/freeze.py", "--release", "t1")
    res = sh(repo, sys.executable, "verify/freeze.py", "t1", check=False)
    assert res.returncode != 0 and "new slug" in res.stderr


def test_freeze_writes_nothing_to_the_work_tree_or_index(repo: pathlib.Path) -> None:
    freeze(repo)
    assert git(repo, "status", "--porcelain", "--untracked-files=all") == ""
    assert git(repo, "rev-parse", "refs/logic-gate/t1/base").strip() == \
        git(repo, "rev-parse", "HEAD").strip()


# ---------- trace ----------

def test_hook_is_a_noop_without_a_frozen_task(repo: pathlib.Path) -> None:
    write(repo, "pkg/mod.py", CODE)
    assert not (repo / ".git" / "logic-gate").exists()


def test_hook_outside_git_is_a_noop(tmp_path: pathlib.Path) -> None:
    payload = {"cwd": str(tmp_path), "tool_name": "Edit"}
    sh(tmp_path, sys.executable, str(CORE / "trace_hook.py"), stdin=json.dumps(payload))


def test_bash_edits_are_traced(repo: pathlib.Path) -> None:
    freeze(repo)
    sh(repo, "bash", "-c", "echo X = 1 >> pkg/mod.py")
    hook(repo, tool="Bash", event="PostToolUseFailure")
    hook(repo, tool="Bash")  # nothing new: no duplicate step
    assert trace(repo) == [("edit", "pkg/mod.py")]


def test_piped_failing_pytest_is_recorded_as_fail(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    res = sh(repo, "bash", "-c", f"{sys.executable} -m pytest -q | tail -1")
    assert res.returncode == 0  # the pipe hides the failure from the shell...
    assert trace(repo)[-1] == ("run_tests", "fail")  # ...but not from the trace


def test_test_first_flow_passes_the_gate(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST, tool="Write")
    assert run_tests(repo) != 0
    write(repo, "pkg/mod.py", CODE, tool="Edit")
    assert run_tests(repo) == 0
    assert trace(repo) == [("edit", "pkg/tests/test_mod.py"), ("run_tests", "fail"),
                           ("edit", "pkg/mod.py"), ("run_tests", "pass")]
    extract(repo, "--slug", "t1")
    res = gate(repo)
    assert res.returncode == 0, res.stdout


def test_code_first_flow_fails_the_gate(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    write(repo, "pkg/tests/test_mod.py", TEST)
    assert run_tests(repo) == 0
    extract(repo, "--slug", "t1")
    res = gate(repo)
    assert res.returncode == 1
    assert "code_before_test" in res.stdout and "no_red_phase" in res.stdout


@pytest.fixture(autouse=True)
def _need_swipl() -> None:
    if shutil.which("swipl") is None:
        pytest.fail("swipl not found: install SWI-Prolog")
