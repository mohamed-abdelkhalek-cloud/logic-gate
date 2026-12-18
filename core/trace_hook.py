"""Claude Code hook (PostToolUse and PostToolUseFailure) that writes the logic-gate trace.

It does nothing unless the session's work tree has a frozen task (see freeze.py).
Then it appends one `edit` step per file whose content changed since the last
record, whatever tool changed it (Edit, Write, a Bash `sed -i`, ...). Test runs are
not read from here: the conftest plugin records them with pytest's own exit status,
so a piped `pytest | tail` cannot pass for green.

Install by pointing both events at this file, from the logic-gate checkout (not a
copy inside the gated repo, where the agent could edit it):
    python3 /path/to/logic-gate/core/trace_hook.py
"""
import json
import pathlib
import subprocess
import sys

import gitstate


def handle(payload: dict[str, object]) -> tuple[pathlib.Path, str] | None:
    """Record changes for the frozen task under the payload's cwd; (root, slug) or None."""
    cwd = pathlib.Path(str(payload["cwd"]))
    try:
        root = gitstate.repo_root(cwd)
    except subprocess.CalledProcessError:
        return None  # not a git work tree: no task can be frozen here
    slug = gitstate.active_slug(root)
    if slug is None:
        return None
    gitstate.record(root, slug)
    return root, slug


def main() -> int:
    handle(json.load(sys.stdin))
    return 0


if __name__ == "__main__":
    sys.exit(main())
