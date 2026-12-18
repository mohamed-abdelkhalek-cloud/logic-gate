"""Install the gate into a repo for local use only: nothing is committed or pushed.

The repo gets its own copies, so upgrading logic-gate does not change the rules of a
task that is under way. Install again to update them.
"""
import pathlib
import shutil

import gitstate
from logic_gate import CORE

VERIFY_FILES = ("rules.pl", "run.pl", "extract_facts.py", "gitstate.py")
IGNORED = ("/verify/", "/conftest.py", "/build/test_results.json")


def install(root: pathlib.Path) -> pathlib.Path:
    """Copy core/ to verify/ and conftest.py; ignore both in the clone's own info/exclude
    (not the shared .gitignore). Returns the exclude file."""
    for name in ("conftest.py", "verify"):
        if gitstate.git(root, "ls-files", "--", name):
            raise SystemExit(f"{root / name} is tracked by git; a local install would shadow it")

    exclude = pathlib.Path(gitstate.git(root, "rev-parse", "--path-format=absolute",
                                        "--git-path", "info/exclude").strip())
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    missing = [p for p in IGNORED if p not in text.splitlines()]
    if missing:
        separator = "" if not text or text.endswith("\n") else "\n"
        exclude.write_text(text + separator + "".join(f"{p}\n" for p in missing))

    (root / "verify").mkdir(exist_ok=True)
    for name in VERIFY_FILES:
        shutil.copyfile(CORE / name, root / "verify" / name)
    shutil.copyfile(CORE / "conftest.py", root / "conftest.py")

    shown = [p for p in gitstate.dirty_paths(root)
             if p == "conftest.py" or p.startswith("verify/")]
    if shown:
        raise SystemExit(f"not ignored by git: {', '.join(shown)}; check {exclude}")
    return exclude
