"""Freeze an approved spec and start tracing, without committing anything.

    lg freeze <slug> --src <dir> [--src <dir>] [--test-cmd CMD]   # after approval
    lg release                                # stop tracing once the task is done

Freezing records the current HEAD, the spec's content and the whole work tree in
local refs, snapshots the work tree (so files that were already dirty or untracked
are not blamed on the agent), starts an empty trace and marks the task active for the
trace hook. A spec change needs fresh approval and a new slug.

task.json keeps the source dirs for the extractor and the command that runs the
criterion tests (`lg gate --run-tests` appends the spec's test dirs to it).
"""
import json
import pathlib
import shlex
import subprocess

import gitstate


def ref_exists(root: pathlib.Path, ref: str) -> bool:
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", ref], cwd=root,
                          check=False).returncode == 0


DEFAULT_TEST_CMD = "uv run pytest -m criterion"


def freeze(root: pathlib.Path, slug: str, spec: pathlib.Path, src: list[str],
           test_cmd: list[str]) -> None:
    gitstate.git(root, "check-ref-format", gitstate.base_ref(slug))
    if ref_exists(root, gitstate.base_ref(slug)):
        raise SystemExit(f"task '{slug}' was frozen before: pick a new slug for a new spec")
    active = gitstate.active_slug(root)
    if active is not None:
        raise SystemExit(f"task '{active}' is still active: run lg release first")
    if not (root / spec).is_file():
        raise SystemExit(f"no spec at {spec}")
    missing = [d for d in src if not (root / d).is_dir()]
    if missing:
        raise SystemExit(f"--src is not a directory: {', '.join(missing)}")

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
        raise SystemExit(f"active task is {active!r}, not '{slug}'")
    (gitstate.state_dir(root) / "active").unlink()
    (gitstate.state_dir(root) / "last").write_text(slug + "\n")
    print(f"released '{slug}': tracing stopped, refs and trace kept")
