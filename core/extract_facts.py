"""Turn ground truth (git, pytest, Python AST, agent trace) into Prolog facts.

The agent never writes facts.pl itself: every fact is derived from artifacts
the agent cannot fake. The trace must come from the agent harness's own
tool-call log (e.g. a Claude Code PostToolUse hook), not the model's account.

Usage (from the repo root):
    python verify/extract_facts.py --slug <slug>        # frozen task: src dirs come from freeze
    python verify/extract_facts.py --trace trace.jsonl --base <rev> --src <dir>   # spec committed

The extractor only reads git: it never stages, commits or touches the index.
"""
import argparse
import ast
import json
import pathlib
from typing import Any

import gitstate

ROOT = pathlib.Path.cwd()


def atom(s):
    return "'" + str(s).replace("\\", "\\\\").replace("'", "\\'") + "'"


def term(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return repr(v)
    return atom(v)


def changed_files(base: str, baseline: gitstate.Snapshot) -> list[str]:
    """Files whose content differs from what the task started with.

    A path dirty or untracked at freeze (in `baseline`) counts only if its content
    moved on since. Any other path counts if it differs from `base`: tracked changes,
    staged or not, plus untracked non-ignored files. Renames count as delete + add,
    so moving a protected file away still shows the protected path.
    """
    tracked = gitstate.git(ROOT, "diff", "--name-only", "--no-renames", "-z", base, "--")
    untracked = gitstate.git(ROOT, "ls-files", "--others", "--exclude-standard",
                             "--full-name", "-z")
    differs = {p for p in (tracked + untracked).split("\0") if p}
    current = gitstate.hash_paths(ROOT, differs | set(baseline))
    return sorted(p for p, h in current.items()
                  if (baseline[p] != h if p in baseline else p in differs))


def spec_changed(spec_ref: str, spec: str) -> bool:
    """True when the spec on disk differs from the blob frozen at `spec_ref`."""
    frozen = gitstate.git(ROOT, "rev-parse", "--verify", spec_ref + "^{blob}").strip()
    return gitstate.git(ROOT, "hash-object", "--", spec).strip() != frozen


def read_results(path: pathlib.Path) -> tuple[str, list[dict[str, Any]]]:
    """(work-tree id the tests ran on, per-test results) from the conftest plugin."""
    if not path.is_file():
        raise SystemExit(f"no {path}: run the tests first")
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict) or {"tree", "results"} - doc.keys():
        raise SystemExit(f"{path} has no work-tree id: it was written by an older "
                         "conftest.py; re-run install-local.sh, then the tests")
    return doc["tree"], doc["results"]


def changed_since_tests(tested_tree: str, ignore: set[str]) -> list[str]:
    """Files whose content changed after the tests ran (the gate's own outputs aside)."""
    now = gitstate.worktree_tree(ROOT)
    return [p for p in gitstate.changed_since(ROOT, tested_tree, now) if p not in ignore]


def step_facts(trace: pathlib.Path) -> list[str]:
    """step(N, Tool, Arg), plus run_by(N, Actor) for each test run (unknown if unrecorded)."""
    lines = []
    for i, raw in enumerate(trace.read_text().splitlines(), 1):
        if raw.strip():
            s = json.loads(raw)
            lines.append(f"step({i}, {s['tool']}, {atom(s['arg'])}).")
            if s["tool"] == "run_tests":
                lines.append(f"run_by({i}, {atom(s.get('actor', 'unknown'))}).")
    return lines


def module_name(path):
    rel = path.relative_to(ROOT).with_suffix("")
    return ".".join(rel.parts)


def code_facts(src_dirs):
    imports, consts = [], []
    for src in src_dirs:
        if not (ROOT / src).is_dir():
            raise SystemExit(f"--src {src!r} is not a directory under {ROOT}")
        for path in sorted((ROOT / src).rglob("*.py")):
            mod = module_name(path)
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):  # includes function-local (lazy) imports
                if isinstance(node, ast.Import):
                    imports += [(mod, a.name) for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imports.append((mod, node.module))
                    # `from pkg import sub` may import a submodule: record both
                    imports += [(mod, f"{node.module}.{a.name}") for a in node.names]
            for node in tree.body:  # module-level UPPERCASE constants
                if (isinstance(node, ast.Assign) and len(node.targets) == 1
                        and isinstance(node.targets[0], ast.Name)
                        and isinstance(node.value, ast.Constant)
                        and node.targets[0].id.isupper()):
                    consts.append((mod, node.targets[0].id, node.value.value))
    return imports, consts


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--slug", help="task frozen by freeze.py: sets base, trace and spec check")
    ap.add_argument("--trace", type=pathlib.Path, help="trace JSONL (spec-committed mode)")
    ap.add_argument("--base", help="git rev of the approved spec (spec-committed mode)")
    ap.add_argument("--src", action="append",
                    help="source dir(s) to scan (default: the frozen task's, else client)")
    ap.add_argument("--spec", default="verify/spec.pl")
    ap.add_argument("--results", default="build/test_results.json")
    ap.add_argument("--out", default="verify/facts.pl")
    args = ap.parse_args()

    if args.slug:
        if args.trace or args.base:
            ap.error("--slug sets --trace and --base: give one or the other")
        task = gitstate.task_dir(ROOT, args.slug)
        base, trace = gitstate.base_ref(args.slug), task / "trace.jsonl"
        baseline = gitstate.read_snapshot(task / "baseline.json")
        args.src = args.src or json.loads((task / "task.json").read_text())["src"]
    else:
        if not (args.trace and args.base):
            ap.error("give --slug, or both --trace and --base")
        base, trace, baseline = args.base, args.trace, {}

    tested_tree, results = read_results(ROOT / args.results)
    stale = changed_since_tests(tested_tree, ignore={args.out, args.results})
    imports, consts = code_facts(args.src or ["client"])
    changed = changed_files(base, baseline)
    if args.slug and spec_changed(gitstate.spec_ref(args.slug), args.spec):
        changed = sorted(set(changed) | {args.spec})

    lines = [
        "%% AUTO-GENERATED by extract_facts.py -- do not edit",
        ":- dynamic test/2, test_result/2, changed_file/1, imports/2, const/3, step/3,",
        "           run_by/2, changed_since_tests/1.",
        ":- discontiguous test/2, test_result/2, step/3, run_by/2.",
    ]
    for r in results:
        lines.append(f"test_result({atom(r['test'])}, {r['outcome']}).")
        lines += [f"test({atom(r['test'])}, {c})." for c in r["criteria"]]
    lines += [f"changed_file({atom(f)})." for f in changed]
    lines += [f"imports({atom(a)}, {atom(b)})." for a, b in imports]
    lines += [f"const({atom(m)}, {atom(n)}, {term(v)})." for m, n, v in consts]
    lines += [f"changed_since_tests({atom(f)})." for f in stale]
    lines += step_facts(trace)

    out = ROOT / args.out
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {args.out} ({len(lines) - 4} facts)")


if __name__ == "__main__":
    main()
