"""Records which acceptance criterion each test verifies, plus its outcome.

When a logic-gate task is frozen in this work tree (verify/freeze.py), each pytest
session is also appended to the task trace as `run_tests pass|fail`, from pytest's
own exit status (0 is pass; failures, errors, interrupts and "no tests" are fail).
Files changed since the last record are appended first, so edits made in the same
shell command as the test run keep their order.
"""
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent  # repo root: this file sits beside verify/
RESULTS: list[dict[str, object]] = []


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "criterion(id): acceptance criterion this test verifies")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.failed):
        RESULTS.append({
            "test": item.name,
            "criteria": [m.args[0] for m in item.iter_markers("criterion")],
            "outcome": rep.outcome,
        })


def record_run(passed: bool) -> None:
    sys.path.insert(0, str(ROOT / "verify"))
    import gitstate  # installed next to extract_facts.py

    slug = gitstate.active_slug(ROOT)
    if slug is not None:
        gitstate.record(ROOT, slug, ["pass" if passed else "fail"])


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    out = ROOT / "build" / "test_results.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(RESULTS, indent=2))
    record_run(exitstatus == 0)
