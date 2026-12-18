"""Fixture tests for scripts/lg: status, show, gate, the hook badge, herdr events, approve.

herdr is replaced by a stub on $HERDR_BIN_PATH that logs its argv and answers `pane get`.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest
from helpers import CODE, LG, TEST, freeze, run_tests, sh, steps, write

LG_BIN = LG / "scripts" / "lg"
Stub = tuple[dict[str, str], pathlib.Path]


def lg(repo: pathlib.Path, *args: str, env: dict[str, str] | None = None, stdin: str = "",
       ) -> subprocess.CompletedProcess[str]:
    full_env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
    full_env.update(env or {})
    return subprocess.run([sys.executable, str(LG_BIN), *args, "--cwd", str(repo)],
                          capture_output=True, text=True, env=full_env, input=stdin)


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
    assert lg(repo, "status").stdout.strip() == "t1: no steps yet · gate not run"


def test_gate_pass_then_stale(repo: pathlib.Path) -> None:
    tdd_flow(repo)
    res = lg(repo, "gate")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "RESULT: PASS" in res.stdout
    assert lg(repo, "status").stdout.strip() == "t1: green · PASS"
    write(repo, "pkg/mod.py", CODE + "# more\n")
    assert lg(repo, "status").stdout.strip() == "t1: green +1 edits · PASS (stale)"


def test_gate_fail_counts_violations(repo: pathlib.Path) -> None:
    freeze(repo)
    write(repo, "pkg/mod.py", CODE)
    write(repo, "pkg/tests/test_mod.py", TEST)
    run_tests(repo)
    res = lg(repo, "gate", "--quiet")
    assert res.returncode == 1
    assert res.stdout.strip() == "t1: green · FAIL 2"  # code_before_test, no_red_phase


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


def test_no_active_task_lists_frozen_ones(repo: pathlib.Path) -> None:
    freeze(repo)
    sh(repo, sys.executable, "verify/freeze.py", "--release", "t1")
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
                         capture_output=True, text=True)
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
        "1 edits · gate not run"]


def test_hook_outside_herdr_only_records(repo: pathlib.Path) -> None:
    freeze(repo)
    (repo / "pkg" / "mod.py").write_text(CODE)
    res = lg(repo, "hook", stdin=json.dumps({"cwd": str(repo), "tool_name": "Edit"}))
    assert res.returncode == 0, res.stderr
    assert not (repo / ".git" / "logic-gate" / "t1" / "herdr_pane").exists()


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
