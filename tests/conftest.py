"""Fixtures: a throwaway git repo with logic-gate installed locally."""
import pathlib
import shutil

import pytest
from helpers import LG, SPEC, git, sh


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


@pytest.fixture(autouse=True)
def _need_swipl() -> None:
    if shutil.which("swipl") is None:
        pytest.fail("swipl not found: install SWI-Prolog")
