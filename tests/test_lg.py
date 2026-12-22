"""Fixture tests for scripts/lg: status, show, gate, the hook badge, herdr events, approve.

herdr is replaced by a stub on $HERDR_BIN_PATH that logs its argv and answers `pane get`.
"""
import contextlib
import json
import os
import pathlib
import pty
import select
import signal
import subprocess
import sys
import time

import pytest

from helpers import CODE, LG_BIN, TEST, freeze, release, run_tests, steps, trace, write

Stub = tuple[dict[str, str], pathlib.Path]


def lg(repo: pathlib.Path, *args: str, env: dict[str, str] | None = None, stdin: str = "",
       ) -> subprocess.CompletedProcess[str]:
    full_env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
    full_env.update(env or {})
    return subprocess.run([sys.executable, str(LG_BIN), *args, "--cwd", str(repo)],
                          capture_output=True, text=True, env=full_env, input=stdin,
                          check=False)


@pytest.fixture
def herdr_stub(tmp_path_factory: pytest.TempPathFactory, repo: pathlib.Path) -> Stub:
    """Env pointing at a fake herdr, and the file it logs calls to."""
    d = tmp_path_factory.mktemp("herdr")
    log = d / "calls.log"
    pane = json.dumps({"result": {"pane": {"cwd": str(repo), "foreground_cwd": str(repo)}}})
    stub = d / "herdr"
    stub.write_text(f"""#!/bin/sh
printf '%s\\n' "$*" >> '{log}'
[ "$1 $2" = "pane get" ] && printf '%s\\n' '{pane}'
exit 0
""")
    stub.chmod(0o755)
    log.touch()
    return {"HERDR_BIN_PATH": str(stub), "HERDR_PANE_ID": "w1:p1"}, log


def tdd_flow(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    write(repo, "pkg/mod.py", CODE)
    run_tests(repo)


def event(status: str) -> dict[str, str]:
    payload = {"event": "pane.agent_status_changed",
               "data": {"type": "pane_agent_status_changed", "pane_id": "w1:p1",
                        "agent_status": status}}
    return {"HERDR_PLUGIN_EVENT_JSON": json.dumps(payload)}


# ---------- status / show / gate ----------

def test_status_before_anything(repo: pathlib.Path) -> None:
    freeze(repo)
    assert lg(repo, "status").stdout.strip() == "t1: no steps yet · gate not run · no test results"


def test_gate_pass_then_stale(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    res = lg(repo, "gate")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "RESULT: PASS" in res.stdout
    assert lg(repo, "status").stdout.strip() == "t1: green · PASS · tests fresh"
    write(repo, "pkg/mod.py", CODE + "# more\n")
    assert lg(repo, "status").stdout.strip() == \
        "t1: green +1 edits · PASS (stale) · TESTS STALE (1 changed)"


def test_gate_fail_counts_violations(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    res = lg(repo, "gate", "--quiet")
    assert res.returncode == 1
    # code_before_test, no_red_phase
    assert res.stdout.strip() == "t1: green · FAIL 2 · tests fresh"


def test_show_before_gate_lists_spec_and_trace(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    out = lg(repo, "show", "--color", "never").stdout
    assert "Approved spec (gate not run yet" in out
    assert "ac1" in out and "policy(protected_unchanged)" in out
    assert "1  edit  test  pkg/tests/test_mod.py" in out
    assert "2  tests FAIL" in out


def test_show_after_gate_has_verdict(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    lg(repo, "gate")
    out = lg(repo, "show", "--color", "always").stdout
    assert "Last gate" in out and "RESULT: PASS" in out and "\033[32m" in out


def test_spec_drift_is_flagged(repo: pathlib.Path) -> None:
    freeze(repo)
    (repo / "verify" / "spec.pl").write_text("% relaxed\n")
    assert "SPEC CHANGED" in lg(repo, "status").stdout


def test_released_task_is_used_with_a_notice(repo: pathlib.Path) -> None:
    freeze(repo)
    release(repo)
    res = lg(repo, "status")
    assert res.returncode == 0 and res.stdout.startswith("t1 (released): ")
    assert "released last" in res.stderr


def test_no_task_at_all_lists_frozen_ones(repo: pathlib.Path) -> None:
    freeze(repo)
    release(repo)
    (repo / ".git" / "logic-gate" / "last").unlink()  # as released by an older freeze.py
    res = lg(repo, "status")
    assert res.returncode == 1 and "frozen before: t1" in res.stderr


def test_task_without_task_json_explains_the_fix(repo: pathlib.Path) -> None:
    freeze(repo)
    (repo / ".git" / "logic-gate" / "t1" / "task.json").unlink()
    res = lg(repo, "status")
    assert res.returncode == 1 and "task.json" in res.stderr and "'pkg/'" not in res.stderr
    assert '"pkg/"' in res.stderr  # suggested src comes from the spec's source_dir


def test_empty_cwd_is_an_error(repo: pathlib.Path) -> None:
    res = subprocess.run([sys.executable, str(LG_BIN), "show", "--cwd", ""],
                         capture_output=True, text=True, check=False)
    assert res.returncode == 2 and "not a directory" in res.stderr


# ---------- herdr integration ----------

def test_hook_records_and_sets_badge(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    (repo / "pkg" / "mod.py").write_text(CODE)
    res = lg(repo, "hook", env=env, stdin=json.dumps({"cwd": str(repo), "tool_name": "Edit"}))
    assert res.returncode == 0, res.stderr
    assert log.read_text().splitlines() == [
        "pane report-metadata w1:p1 --source logic-gate --token gate=gate: t1: no test runs, "
        "1 edits · gate not run · no test results"]


def test_hook_outside_herdr_only_records(repo: pathlib.Path) -> None:
    freeze(repo)
    (repo / "pkg" / "mod.py").write_text(CODE)
    res = lg(repo, "hook", stdin=json.dumps({"cwd": str(repo), "tool_name": "Edit"}))
    assert res.returncode == 0, res.stderr
    assert not (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").exists()


def test_hook_accepts_an_agy_payload_and_prints_json(repo: pathlib.Path) -> None:
    """agy sends camelCase keys plus `cwd`, and parses the hook's stdout as JSON."""
    freeze(repo)
    (repo / "pkg" / "mod.py").write_text(CODE)
    payload = {"cwd": str(repo), "hookEventName": "PostToolUse",
               "toolCall": {"name": "write_to_file", "args": {}}}
    res = lg(repo, "hook", stdin=json.dumps(payload))
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {}
    assert ("edit", "pkg/mod.py") in trace(repo)


def test_idle_event_gates_once_and_toasts_on_fail(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p1\n")

    assert lg(repo, "herdr-event", env={**env, **event("working")}).returncode == 0
    assert log.read_text() == ""  # only idle/done trigger the gate

    res = lg(repo, "herdr-event", env={**env, **event("idle")})
    assert res.returncode == 0, res.stderr
    calls = log.read_text().splitlines()
    assert calls[0] == "pane get w1:p1"
    assert any(c.startswith("notification show logic-gate: t1 FAIL 2") for c in calls)

    log.write_text("")
    lg(repo, "herdr-event", env={**env, **event("done")})
    assert log.read_text().splitlines() == ["pane get w1:p1"]  # no change since: no re-gate


def test_approve_invokes_hunk_only_on_pass(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    tdd_flow(repo)
    assert lg(repo, "approve", env=env).returncode == 0
    assert "plugin action invoke jhochenbaum.hunkdiff.approve-commit" in log.read_text()

    log.write_text("")
    write(repo, "pkg/mod.py", "def double(x):\n    return x\n")  # approve re-runs: red
    res = lg(repo, "approve", env=env)
    assert res.returncode == 1
    assert "approve-commit" not in log.read_text()
    assert "not approved" in log.read_text()


def test_release_clears_badge(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p1\n")
    assert lg(repo, "release", env=env).returncode == 0
    assert "pane report-metadata w1:p1 --source logic-gate --clear-token gate" in log.read_text()
    assert not (repo / ".git" / "logic-gate" / "active").exists()


def test_idle_event_waits_for_a_test_run(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    assert lg(repo, "herdr-event", env={**env, **event("idle")}).returncode == 0
    assert log.read_text().splitlines() == ["pane get w1:p1"]
    assert not (repo / ".git" / "logic-gate" / "t1" / "last_gate.json").exists()


def test_detached_errors_raise_a_toast(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    (repo / ".git" / "logic-gate" / "t1" / "task.json").unlink()
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p1\n")
    res = lg(repo, "herdr-event", env={**env, **event("idle")})
    assert res.returncode == 1
    assert "notification show logic-gate: idle gate failed" in log.read_text()


def test_idle_event_ignores_other_agents_in_the_same_tree(repo: pathlib.Path,
                                                          herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p9\n")
    assert lg(repo, "herdr-event", env={**env, **event("idle")}).returncode == 0
    assert not (repo / ".git" / "logic-gate" / "t1" / "last_gate.json").exists()


def test_hook_does_not_steal_the_badge(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p9\n")
    (repo / "pkg" / "mod.py").write_text(CODE)
    lg(repo, "hook", env=env, stdin=json.dumps({"cwd": str(repo), "tool_name": "Edit"}))
    assert log.read_text() == ""
    assert (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").read_text() == "w1:p9\n"


# ---------- running the tests from lg ----------

def test_gate_refuses_results_older_than_the_code(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    (repo / "pkg" / "mod.py").write_text(CODE + "# edited after the tests\n")
    res = lg(repo, "gate")
    assert res.returncode == 1 and "tests_not_rerun('pkg/mod.py')" in res.stdout


def test_gate_run_tests_refreshes_results_as_the_user(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    write(repo, "pkg/mod.py", CODE + "# edited after the tests\n")
    res = lg(repo, "gate", "--run-tests")
    assert res.returncode == 0, res.stdout + res.stderr
    assert steps(repo)[-1] == {"tool": "run_tests", "arg": "pass", "actor": "user"}
    assert "tests PASS  (user)" in lg(repo, "show", "--color", "never").stdout


def test_task_without_test_cmd_names_the_fix(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    config = repo / ".git" / "logic-gate" / "t1" / "task.json"
    config.write_text(json.dumps({"src": ["pkg"], "spec": "verify/spec.pl"}))
    res = lg(repo, "gate", "--run-tests")
    assert res.returncode == 1 and '"test_cmd"' in res.stderr


# ---------- Tier 3: dashboard, criterion links, plugin actions ----------

def context(repo: pathlib.Path, **extra: str) -> dict[str, str]:
    ctx = {"focused_pane_id": "w1:p2", "focused_pane_cwd": str(repo), **extra}
    return {"HERDR_PLUGIN_CONTEXT_JSON": json.dumps(ctx)}


def test_dashboard_shows_live_freshness_and_criteria(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    out = lg(repo, "watch", "--once", "--color", "never").stdout
    assert "tests fresh" in out and "ac1   ✓ 1 passed" in out
    (repo / "pkg" / "mod.py").write_text(CODE + "# edited\n")
    out = lg(repo, "watch", "--once", "--color", "never").stdout
    assert "Tests are stale: changed since the last run: pkg/mod.py" in out


def test_dashboard_without_a_task_says_how_to_start(repo: pathlib.Path) -> None:
    out = lg(repo, "watch", "--once", "--color", "never").stdout
    assert "No frozen or released task here" in out


def test_criterion_ids_are_links_when_coloured(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    out = lg(repo, "show", "--color", "always").stdout
    assert "\033]8;;logic-gate://criterion/ac1?root=" in out
    lg(repo, "gate")  # coloured verdict rows are links too
    out = lg(repo, "show", "--color", "always").stdout
    assert "\033[32m\033]8;;logic-gate://criterion/ac1?root=" in out
    assert "logic-gate://" not in lg(repo, "show", "--color", "never").stdout


def test_criterion_shows_test_code_and_outcome(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    out = lg(repo, "criterion", "ac1", "--color", "never").stdout
    assert "[1] ✓ 1 passed  test_double  pkg/tests/test_mod.py:5  new since freeze" in out
    assert "    6 ▸     assert double(2) == 4" in out
    assert "Marker also at" not in out  # the only marker is in the code shown
    res = lg(repo, "criterion", "ac9")
    assert res.returncode == 1 and "criteria: ac1, ac2" in res.stderr


CLASS_TEST = """\
import pytest
from pkg.mod import double

@pytest.mark.criterion("ac1")
class TestDouble:
    @pytest.mark.parametrize("n", [1, 2])
    def test_it(self, n):
        assert double(n) == 2
"""


def test_criterion_groups_cases_and_finds_class_markers(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    write(repo, "pkg/tests/test_mod.py", CLASS_TEST)
    run_tests(repo)
    out = lg(repo, "criterion", "ac1").stdout
    assert "[1] ✗ 1 passed, 1 failed  TestDouble::test_it  pkg/tests/test_mod.py:7" in out
    assert "failed: test_it[2]" in out and "[2]  " not in out
    assert "pkg/tests/test_mod.py:4:@pytest.mark.criterion" in out


def test_criterion_flags_a_test_weakened_since_freeze(repo: pathlib.Path) -> None:
    (repo / "pkg" / "mod.py").write_text(CODE)
    (repo / "pkg" / "tests" / "test_mod.py").write_text(TEST)  # untracked at freeze
    freeze(repo)
    run_tests(repo)
    assert "unchanged since freeze" in lg(repo, "criterion", "ac1").stdout
    write(repo, "pkg/tests/test_mod.py", TEST.replace("== 4", "is not None"))
    out = lg(repo, "criterion", "ac1").stdout
    assert "CHANGED since freeze" in out and "Outcomes are stale: 1 files" in out


def test_criterion_refuses_results_without_node_ids(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    path = repo / "build" / "test_results.json"
    doc = json.loads(path.read_text())
    del doc["results"][0]["nodeid"]
    path.write_text(json.dumps(doc))
    res = lg(repo, "criterion", "ac1")
    assert res.returncode == 1 and "older conftest.py" in res.stderr


def review(repo: pathlib.Path, keys: list[tuple[str, str]], env: dict[str, str]) -> str:
    """Drive `lg criterion ac1` on a pty: after each expected text, type its keys."""
    pid, fd = pty.fork()
    if pid == 0:
        os.environ.update(env)
        os.execv(sys.executable, [sys.executable, str(LG_BIN), "criterion", "ac1",
                                  "--cwd", str(repo)])
    out, seen, deadline = "", 0, time.monotonic() + 60
    try:
        for expected, typed in keys:
            while expected not in out[seen:]:
                ready, _, _ = select.select([fd], [], [], max(0, deadline - time.monotonic()))
                assert ready, f"timed out waiting for {expected!r} in {out[seen:]!r}"
                try:
                    out += os.read(fd, 65536).decode(errors="replace")
                except OSError as err:  # Linux: EIO once the child is gone
                    raise AssertionError(f"lg exited before {expected!r}: {out[seen:]}") from err
            seen = len(out)
            os.write(fd, typed.encode())
        with contextlib.suppress(OSError):  # Linux: EIO once the child closes the pty
            while chunk := os.read(fd, 65536):
                out += chunk.decode(errors="replace")
    except BaseException:
        os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)
        raise
    finally:
        os.close(fd)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0, out
    return out


def test_review_keys_edit_diff_and_rerun(repo: pathlib.Path, tmp_path_factory) -> None:
    tdd_flow(repo)
    tmp = tmp_path_factory.mktemp("editor")
    editor = tmp / "hx"
    editor.write_text(f"#!/bin/sh\necho \"$@\" > '{tmp}/args'\n")
    editor.chmod(0o755)
    results = (repo / "build" / "test_results.json").read_text()
    before = steps(repo)
    footer = "q close"
    out = review(repo, [(footer, "1"), (footer, "d"), (footer, "r"),
                        ("[Enter to go back]", "\n"), ("rerun passed; not recorded", "9"),
                        ("failed: no test [9]", "q")],
                 {"VISUAL": str(editor), "GIT_PAGER": "cat", "TERM": "xterm"})
    assert (tmp / "args").read_text().strip() == f"{repo}/pkg/tests/test_mod.py:5"
    assert "new file mode" in out and "1 passed" in out
    assert (repo / "build" / "test_results.json").read_text() == results
    assert steps(repo) == before


def test_dashboard_action_opens_a_split_on_the_work_tree(repo: pathlib.Path,
                                                         herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    res = lg(repo, "herdr-action", "check", env={**env, **context(repo)})
    assert res.returncode == 0, res.stderr
    call = log.read_text().strip()
    assert call.startswith("plugin pane open --plugin logic-gate --entrypoint dashboard "
                           "--placement split --direction right --target-pane w1:p2")
    assert f"--env LG_CWD={repo}" in call and "--env LG_WATCH_RUN=1" in call


def test_clicked_criterion_link_opens_an_overlay(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    url = f"logic-gate://criterion/ac1?root={repo}&slug=t1"
    res = lg(repo, "herdr-action", "open-criterion",
             env={**env, **context(repo, clicked_url=url)})
    assert res.returncode == 0, res.stderr
    call = log.read_text()
    assert "--entrypoint criterion --placement overlay" in call
    assert "--target-pane" not in call  # herdr refuses it for overlays
    assert "--env LG_CRITERION=ac1" in call and "--env LG_SLUG=t1" in call


def test_send_violations_prompts_the_task_agent(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)  # code first: the gate fails
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p1\n")
    res = lg(repo, "herdr-action", "send-violations", env={**env, **context(repo)})
    assert res.returncode == 0, res.stderr
    calls = log.read_text()
    assert "agent prompt w1:p1 logic-gate FAIL for task 't1'" in calls
    assert "code_before_test" in calls and "Never edit verify/spec.pl" in calls
    assert "notification show logic-gate: t1 --body sent 2 violations to w1:p1" in calls


def test_send_violations_on_pass_sends_nothing(repo: pathlib.Path, herdr_stub: Stub) -> None:
    env, log = herdr_stub
    tdd_flow(repo)
    (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").write_text("w1:p1\n")
    assert lg(repo, "herdr-action", "send-violations",
              env={**env, **context(repo)}).returncode == 0
    assert "agent prompt" not in log.read_text()
    assert "nothing to send" in log.read_text()


def test_send_violations_without_an_agent_pane_fails_loudly(repo: pathlib.Path,
                                                           herdr_stub: Stub) -> None:
    env, log = herdr_stub
    tdd_flow(repo)
    res = lg(repo, "herdr-action", "send-violations", env={**env, **context(repo)})
    assert res.returncode == 1 and "no agent pane is linked" in log.read_text()
