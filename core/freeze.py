"""Freeze an approved spec and start tracing, without committing anything.

    python verify/freeze.py <slug> --src <dir> [--src <dir>] [--test-cmd CMD]   # after approval
    python verify/freeze.py --release <slug>  # stop tracing once the task is done

Freezing records the current HEAD, the spec's content and the whole work tree in
local refs, snapshots the work tree (so files that were already dirty or untracked are not blamed on the
agent), starts an empty trace and marks the task active for the trace hook. A spec
change needs fresh approval and a new slug.

task.json keeps the source dirs for the extractor and the command that runs the
criterion tests (`lg gate --run-tests` appends the spec's test dirs to it).
"""
import argparse
import json
import pathlib
import shlex
import subprocess
import sys

import gitstate


def ref_exists(root: pathlib.Path, ref: str) -> bool:
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", ref], cwd=root).returncode == 0


DEFAULT_TEST_CMD = "uv run pytest -m criterion"


def freeze(root: pathlib.Path, slug: str, spec: pathlib.Path, src: list[str],
           test_cmd: list[str]) -> None:
    gitstate.git(root, "check-ref-format", gitstate.base_ref(slug))
    if ref_exists(root, gitstate.base_ref(slug)):
        sys.exit(f"task '{slug}' was frozen before: pick a new slug for a new spec")
    active = gitstate.active_slug(root)
    if active is not None:
        sys.exit(f"task '{active}' is still active: run freeze.py --release {active} first")
    if not (root / spec).is_file():
        sys.exit(f"no spec at {spec}")
    missing = [d for d in src if not (root / d).is_dir()]
    if missing:
        sys.exit(f"--src is not a directory: {', '.join(missing)}")

    head = gitstate.git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    blob = gitstate.git(root, "hash-object", "-w", "--", str(spec)).strip()
    tree = gitstate.worktree_tree(root)
    gitstate.git(root, "update-ref", gitstate.base_ref(slug), head)
    gitstate.git(root, "update-ref", gitstate.tree_ref(slug), tree)
    gitstate.git(root, "update-ref", gitstate.spec_ref(slug), blob)

    task = gitstate.task_dir(root, slug)
    task.mkdir(parents=True)
    baseline = gitstate.snapshot(root)
    gitstate.write_snapshot(task / "baseline.json", baseline)
    gitstate.write_snapshot(task / "snapshot.json", baseline)
    (task / "trace.jsonl").touch()
    config = {"src": src, "spec": str(spec), "test_cmd": test_cmd}
    (task / "task.json").write_text(json.dumps(config, indent=1) + "\n")
    (gitstate.state_dir(root) / "active").write_text(slug + "\n")

    print(f"frozen '{slug}' at {head[:10]}; {len(baseline)} pre-existing dirty paths ignored")
    print(f"tests: {shlex.join(test_cmd)} <spec test dirs>   gate: lg gate [--run-tests]")


def release(root: pathlib.Path, slug: str) -> None:
    active = gitstate.active_slug(root)
    if active != slug:
        sys.exit(f"active task is {active!r}, not '{slug}'")
    (gitstate.state_dir(root) / "active").unlink()
    (gitstate.state_dir(root) / "last").write_text(slug + "\n")
    print(f"released '{slug}': tracing stopped, refs and trace kept")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--spec", type=pathlib.Path, default=pathlib.Path("verify/spec.pl"))
    ap.add_argument("--src", action="append", default=[],
                    help="source dir(s) the extractor scans; required when freezing")
    ap.add_argument("--test-cmd", default=DEFAULT_TEST_CMD,
                    help=f"runs the criterion tests; default: {DEFAULT_TEST_CMD!r}")
    ap.add_argument("--release", action="store_true")
    args = ap.parse_args()
    root = gitstate.repo_root(pathlib.Path.cwd())
    if args.release:
        release(root, args.slug)
    elif not args.src:
        ap.error("--src is required when freezing")
    else:
        freeze(root, args.slug, args.spec, args.src, shlex.split(args.test_cmd))


if __name__ == "__main__":
    main()
