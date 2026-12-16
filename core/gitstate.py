"""Read-only views of a git work tree, and the per-task trace built from them.

A *snapshot* maps paths that differ from HEAD (dirty tracked files and untracked,
non-ignored files) to a content hash, or to DELETED. Comparing two snapshots says
which files changed between them, whatever tool changed them. Nothing here stages,
commits or writes to the index.

Per-task state lives under the git dir, outside the work tree:
    <git-dir>/logic-gate/active                slug of the frozen task
    <git-dir>/logic-gate/<slug>/baseline.json  snapshot taken at freeze
    <git-dir>/logic-gate/<slug>/snapshot.json  rolling snapshot, advanced by record()
    <git-dir>/logic-gate/<slug>/trace.jsonl    {"tool": "edit"|"run_tests", "arg": ...}
and in refs (never pushed by a plain `git push`):
    refs/logic-gate/<slug>/base                commit the task started from
    refs/logic-gate/<slug>/spec                blob of the approved spec.pl
"""
import contextlib
import fcntl
import json
import pathlib
import subprocess
from collections.abc import Iterable, Iterator

DELETED = "deleted"

Snapshot = dict[str, str]


def git(root: pathlib.Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True,
                          text=True, input=stdin).stdout


def repo_root(path: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(git(path, "rev-parse", "--show-toplevel").strip())


def state_dir(root: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(git(root, "rev-parse", "--absolute-git-dir").strip()) / "logic-gate"


def task_dir(root: pathlib.Path, slug: str) -> pathlib.Path:
    return state_dir(root) / slug


def base_ref(slug: str) -> str:
    return f"refs/logic-gate/{slug}/base"


def spec_ref(slug: str) -> str:
    return f"refs/logic-gate/{slug}/spec"


def active_slug(root: pathlib.Path) -> str | None:
    """Slug of the frozen task in this work tree, or None when no task is frozen."""
    marker = state_dir(root) / "active"
    return marker.read_text().strip() if marker.exists() else None


def dirty_paths(root: pathlib.Path) -> list[str]:
    """Repo-relative paths that differ from HEAD, untracked included, ignored excluded."""
    out = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    return [entry[3:] for entry in out.split("\0") if entry]


def hash_paths(root: pathlib.Path, paths: Iterable[str]) -> Snapshot:
    """Content hash per path; DELETED for a path with no file on disk."""
    paths = sorted(set(paths))
    present = [p for p in paths if (root / p).is_file()]
    hashes = git(root, "hash-object", "--no-filters", "--stdin-paths",
                 stdin="".join(p + "\n" for p in present)).split() if present else []
    snap = dict.fromkeys(paths, DELETED)
    snap.update(zip(present, hashes, strict=True))
    return snap


def snapshot(root: pathlib.Path, also: Iterable[str] = ()) -> Snapshot:
    """Snapshot of every dirty path plus `also` (paths dirty in an earlier snapshot)."""
    return hash_paths(root, set(dirty_paths(root)) | set(also))


def changed_between(old: Snapshot, new: Snapshot) -> list[str]:
    """Paths whose content differs, for `new` taken with `also=old`."""
    return sorted(p for p, h in new.items() if old.get(p) != h)


def read_snapshot(path: pathlib.Path) -> Snapshot:
    return json.loads(path.read_text())


def write_snapshot(path: pathlib.Path, snap: Snapshot) -> None:
    path.write_text(json.dumps(snap, indent=1, sort_keys=True) + "\n")


@contextlib.contextmanager
def locked(task: pathlib.Path) -> Iterator[None]:
    """Serialise record() calls from the hook and from pytest."""
    with open(task / "lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def record(root: pathlib.Path, slug: str, test_runs: Iterable[str] = ()) -> list[dict[str, str]]:
    """Append an edit step per file changed since the last record, then the test runs.

    Returns the steps appended. Raises if the task was never frozen.
    """
    task = task_dir(root, slug)
    with locked(task):
        old = read_snapshot(task / "snapshot.json")
        new = snapshot(root, also=old)
        steps = [{"tool": "edit", "arg": p} for p in changed_between(old, new)]
        steps += [{"tool": "run_tests", "arg": r} for r in test_runs]
        with open(task / "trace.jsonl", "a") as fh:
            fh.writelines(json.dumps(s) + "\n" for s in steps)
        write_snapshot(task / "snapshot.json", new)
    return steps
