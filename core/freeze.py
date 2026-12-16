"""Freeze an approved spec and start tracing, without committing anything.

    python verify/freeze.py <slug>            # after the human approves verify/spec.pl
    python verify/freeze.py --release <slug>  # stop tracing once the task is done

Freezing records the current HEAD and the spec's content in local refs, snapshots
the work tree (so files that were already dirty or untracked are not blamed on the
agent), starts an empty trace and marks the task active for the trace hook. A spec
change needs fresh approval and a new slug.
"""
import argparse
import pathlib
import subprocess
import sys

import gitstate


def ref_exists(root: pathlib.Path, ref: str) -> bool:
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", ref], cwd=root).returncode == 0


def freeze(root: pathlib.Path, slug: str, spec: pathlib.Path) -> None:
    gitstate.git(root, "check-ref-format", gitstate.base_ref(slug))
    if ref_exists(root, gitstate.base_ref(slug)):
        sys.exit(f"task '{slug}' was frozen before: pick a new slug for a new spec")
    active = gitstate.active_slug(root)
    if active is not None:
        sys.exit(f"task '{active}' is still active: run freeze.py --release {active} first")
    if not (root / spec).is_file():
        sys.exit(f"no spec at {spec}")

    head = gitstate.git(root, "rev-parse", "--verify", "HEAD^{commit}").strip()
    blob = gitstate.git(root, "hash-object", "-w", "--", str(spec)).strip()
    gitstate.git(root, "update-ref", gitstate.base_ref(slug), head)
    gitstate.git(root, "update-ref", gitstate.spec_ref(slug), blob)

    task = gitstate.task_dir(root, slug)
    task.mkdir(parents=True)
    baseline = gitstate.snapshot(root)
    gitstate.write_snapshot(task / "baseline.json", baseline)
    gitstate.write_snapshot(task / "snapshot.json", baseline)
    (task / "trace.jsonl").touch()
    (gitstate.state_dir(root) / "active").write_text(slug + "\n")

    print(f"frozen '{slug}' at {head[:10]}; {len(baseline)} pre-existing dirty paths ignored")
    print(f"gate: python verify/extract_facts.py --slug {slug} --src <dir> && swipl verify/run.pl")


def release(root: pathlib.Path, slug: str) -> None:
    active = gitstate.active_slug(root)
    if active != slug:
        sys.exit(f"active task is {active!r}, not '{slug}'")
    (gitstate.state_dir(root) / "active").unlink()
    print(f"released '{slug}': tracing stopped, refs and trace kept")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("slug")
    ap.add_argument("--spec", type=pathlib.Path, default=pathlib.Path("verify/spec.pl"))
    ap.add_argument("--release", action="store_true")
    args = ap.parse_args()
    root = gitstate.repo_root(pathlib.Path.cwd())
    if args.release:
        release(root, args.slug)
    else:
        freeze(root, args.slug, args.spec)


if __name__ == "__main__":
    main()
