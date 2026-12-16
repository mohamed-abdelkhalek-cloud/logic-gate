"""Records which acceptance criterion each test verifies, plus its outcome."""
import json
import pathlib

import pytest

RESULTS = []


def pytest_configure(config):
    config.addinivalue_line("markers", "criterion(id): acceptance criterion this test verifies")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" or (rep.when == "setup" and rep.failed):
        RESULTS.append({
            "test": item.name,
            "criteria": [m.args[0] for m in item.iter_markers("criterion")],
            "outcome": rep.outcome,
        })


def pytest_sessionfinish(session):
    out = pathlib.Path(session.config.rootpath) / "build" / "test_results.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(RESULTS, indent=2))
