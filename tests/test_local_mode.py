"""Fixture tests for local mode: install, freeze, trace hook, pytest runs, extractor, gate.

Each test builds a throwaway git repo and drives the real entry points as
subprocesses, the way Claude Code and a developer would.
"""
import json
import pathlib
import sys

from helpers import (
    CODE,
    CORE,
    LG,
    LG_BIN,
    SPEC,
    TEST,
    changed,
    extract,
    freeze,
    gate,
    git,
    hook,
    no_results,
    release,
    run_tests,
    sh,
    steps,
    trace,
    write,
)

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


def test_reinstall_updates_copies_and_keeps_the_exclude_file(repo: pathlib.Path) -> None:
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_text()
    (repo / "verify" / "rules.pl").write_text("% stale\n")
    sh(repo, str(LG / "scripts" / "install-local.sh"), str(repo))
    assert (repo / "verify" / "rules.pl").read_text() == (CORE / "rules.pl").read_text()
    assert (repo / "verify" / "spec.pl").read_text() == SPEC
    assert exclude.read_text() == before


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
    release(repo)
    res = sh(repo, sys.executable, str(LG_BIN), "freeze", "t1", "--src", "pkg", check=False)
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


# ---------- stale results and who ran the tests ----------

def test_edit_after_the_tests_fails_even_without_a_trace(repo: pathlib.Path) -> None:
    empty = no_results(repo)  # results for the tree as it is now
    (repo / "pkg" / "mod.py").write_text(CODE)
    extract(repo, "--base", "HEAD", "--trace", str(empty))
    res = gate(repo)
    assert res.returncode == 1 and "tests_not_rerun('pkg/mod.py')" in res.stdout


def test_old_results_format_is_refused(repo: pathlib.Path) -> None:
    empty = no_results(repo)
    (repo / "build" / "test_results.json").write_text("[]")
    res = sh(repo, sys.executable, "verify/extract_facts.py", "--src", "pkg", "--base", "HEAD",
             "--trace", str(empty), check=False)
    assert res.returncode != 0 and "older" in res.stderr


def test_runs_record_who_ran_them(repo: pathlib.Path) -> None:
    freeze(repo)
    for actor in ("agent", "agy", "user", "unknown"):
        run_tests(repo, actor)
    assert [s["actor"] for s in steps(repo)] == ["agent", "agent", "user", "unknown"]


def test_user_runs_do_not_stand_in_for_the_agent(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    assert run_tests(repo, "user") != 0
    write(repo, "pkg/mod.py", CODE)
    assert run_tests(repo, "user") == 0
    extract(repo, "--slug", "t1")
    res = gate(repo)
    assert res.returncode == 1
    assert "no_red_phase" in res.stdout and "no_agent_green" in res.stdout
    assert "edit_after_last_green" not in res.stdout  # the user's green verifies the code
