"""Records which acceptance criterion each test verifies, plus its outcome.

build/test_results.json holds {"tree": <work-tree id at session start>, "results": [...]}.
The tree id (gitstate.worktree_tree) lets the gate tell whether files changed after
the tests ran, so stale results cannot pass.

When a logic-gate task is frozen in this work tree (lg freeze), each pytest
session is also appended to the task trace as `run_tests pass|fail`, from pytest's
own exit status (0 is pass; failures, errors, interrupts and "no tests" are fail),
with the actor who ran it: $LG_ACTOR when set (lg sets "user"), else "agent" inside
Claude Code ($CLAUDECODE) or agy ($ANTIGRAVITY_AGENT), else "unknown". Files changed
since the last record are appended first, so edits made in the same shell command keep their order.

With $LG_UNRECORDED=1 (lg's rerun of one criterion) the session writes no results and
no trace step: a partial run must not replace the results of the full criterion run.
"""
import json
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent  # repo root: this file sits beside verify/
sys.path.insert(0, str(ROOT / "verify"))
import gitstate  # noqa: E402  installed next to extract_facts.py

RESULTS: list[dict[str, object]] = []
TREE: list[str] = []  # the work-tree id taken at session start


# Set in the shell of a command the agent runs: Claude Code, Antigravity (agy).
AGENT_ENV = ("CLAUDECODE", "ANTIGRAVITY_AGENT")


def actor() -> str:
    explicit = os.environ.get("LG_ACTOR")
    if explicit is not None:
        if explicit not in gitstate.ACTORS:
            raise pytest.UsageError(f"LG_ACTOR={explicit!r}: want one of {gitstate.ACTORS}")
        return explicit
    return "agent" if any(os.environ.get(v) for v in AGENT_ENV) else "unknown"


def repo_nodeid(item: pytest.Item) -> str:
    """The item's node id with its path relative to the repo, not to pytest's rootdir."""
    path = item.path.resolve().relative_to(ROOT).as_posix()
    return "::".join([path, *item.nodeid.split("::", 1)[1:]])


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "criterion(id): acceptance criterion this test verifies")


def pytest_sessionstart(session: pytest.Session) -> None:
    TREE.append(gitstate.worktree_tree(ROOT))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.failed):
        RESULTS.append({
            "test": item.name,
            "nodeid": repo_nodeid(item),
            "criteria": [m.args[0] for m in item.iter_markers("criterion")],
            "outcome": rep.outcome,
        })


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if os.environ.get("LG_UNRECORDED") == "1":
        return
    out = ROOT / "build" / "test_results.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"tree": TREE[0], "results": RESULTS}, indent=2))
    slug = gitstate.active_slug(ROOT)
    if slug is not None:
        gitstate.record(ROOT, slug, ("pass" if exitstatus == 0 else "fail", actor()))
