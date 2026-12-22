---
name: logic-gate
description: Turn an approved spec or grilling outcome into a Prolog fact spec, tag tests to its criteria, and gate agent work with a deterministic Prolog check before review.
---

# logic-gate

A machine-checkable acceptance gate for agent-written code. The human approves a small spec made only of facts. The agent builds test-first. A generic Prolog rule set (`verify/rules.pl`) checks the result against facts pulled from git, the test run, the AST and the agent's tool-call log.

Use it after `/grill-me`, `/grilling` or `/to-spec` has settled what to build, and before `/tdd` or `/implement`. In a `/wayfinder` effort, run it at the handoff point, once the map is clear and before any implementation ticket starts.

## Setup (once per repo)

`lg` below is the installed command, or `<logic-gate>/scripts/lg` from the checkout if it is not on `PATH`.

Two modes. Check which one the repo uses before step 4: local mode if `verify/` is git-ignored (`git check-ignore -q verify/rules.pl`), committed mode otherwise.

- **Local mode** (nothing committed or pushed): run `lg install` in the repo. It copies the rules and the extractor into `verify/` and `conftest.py` to the repo root, and lists both in the clone's `.git/info/exclude`. Re-run it to update the copies, but not while a task is frozen.
- **Committed mode**: copy `<logic-gate>/src/logic_gate/core/{rules.pl,run.pl,extract_facts.py,gitstate.py}` into `verify/`, and `conftest.py` from the same place to the repo root (or merge its hooks into your existing conftest).

Either way, the trace comes from `lg hook`, registered from the logic-gate checkout or the installed tool (never a copy in the gated repo) as a Claude Code `PostToolUse` and `PostToolUseFailure` hook with matcher `Edit|Write|MultiEdit|NotebookEdit|Bash`. In agy it is a `PostToolUse` hook with matcher `*` in `~/.gemini/config/hooks.json`. Under herdr it also sets the `$gate` sidebar token. If the hook is not registered, stop and say so: without it the TDD checks have no evidence.

## Vocabulary (the spec may use ONLY these facts)

- `criterion(Id, test | policy(Name), 'Description')`. Policies available: `protected_unchanged`, `constants_match`.
- `expected_const(Module, Name, Value)`: a number or literal stated in the spec that must appear in the code.
- `protected_path(File)`: always include `verify/spec.pl` itself.
- `allowed_change(File)` or `allowed_prefix('dir/')`
- `forbidden_import(A, B)`
- `source_dir('dir/')`, `test_dir('dir/')`

No rules, no variables and no `:-` clauses in `spec.pl` other than its `:- dynamic` header. Reviewers read data, never logic. If a requirement can't be expressed in this vocabulary, it becomes a `test` criterion.

## Steps

1. **Source.** Read the spec, PRD or grilling summary. Every criterion must cite its source line or decision, e.g. `% from: spec.md#retry-policy`.
2. **Draft `verify/spec.pl`** using the vocabulary above. Aim for 5–15 criteria. If you need more, the scope is too big: split it, or send it back to `/wayfinder`.
3. **Show it in plain English.** Print a numbered table of criterion, how it is verified, and the source line. Ask the user to approve or edit it. Do not continue without explicit approval.
4. **Freeze.** In committed mode, first commit `spec.pl`. Then `lg freeze <slug> --src <dir> [--test-cmd CMD]` (`--src` names the source dirs the extractor scans, usually the spec's `source_dir`; `--test-cmd` is how this repo runs pytest, default `uv run pytest -m criterion`): it records HEAD and the spec in `refs/logic-gate/<slug>/`, snapshots files that are already dirty so they are not blamed on the work, and starts the trace. From now on the spec is read-only for the agent.
5. **Test first.** Every test must carry exactly one criterion marker, e.g. `@pytest.mark.criterion("ac2")`. Run only the criterion tests, `<test-cmd> <spec test dirs>` (e.g. `uv run pytest -m criterion pkg/tests/`), and confirm they fail (red) before writing implementation code. Unmarked tests become `orphan_test` violations, and every pytest session overwrites `build/test_results.json` and adds a trace step.
6. **Implement** until the criterion tests pass (green). Run regression tests if needed, then run the criterion tests again last.
7. **Gate.** Run the criterion tests, then `lg gate` (it runs `verify/extract_facts.py --slug <slug>` and `swipl verify/run.pl`, and saves the verdict for `lg show` and the herdr badge). `lg status` prints one line: TDD state and verdict.
   - The gate fails with `tests_not_rerun(F)` if a file changed after the last test run. The red and green rules count only your own runs: runs by the user (`lg gate --run-tests`, `lg approve`) verify the code but not your process.
   - The trace is written by the hook (file edits, from work-tree snapshots) and by the conftest plugin (each pytest session, from pytest's exit status, with who ran it). Never write, edit or delete anything under `.git/logic-gate/` or `refs/logic-gate/`.
   - When the task is done, `lg release` stops tracing and clears the herdr badge.
8. **On violations:**
   - Fix the code or the tests. Never edit `spec.pl`, `rules.pl` or `facts.pl`.
   - If the spec itself is wrong, stop. Report which criterion is wrong and why, and hand back to `/grill-me` or a wayfinder grilling ticket. A spec change needs fresh human approval and a new slug.
9. **Report.** Paste the traceability table (criterion → passing tests or policy status) into the PR description, so review starts from the spec rather than the diff.

## Rules

- `rules.pl` is generic and shared across tasks. Add a new policy only as a new `policy_holds/1` clause, with a test of its own.
- Treat the fact extractor as product code. Every extractor change needs a fixture test, because a missed fact makes `\+` rules pass without any warning.
- Exit code 1 from Prolog means the work is not done, even if every test passes.

## What this gate does NOT prove

It does not prove the code is semantically correct. Tests and review still carry that. The gate proves scope, traceability, the TDD process, the architecture rules, and the constants stated in the spec.
