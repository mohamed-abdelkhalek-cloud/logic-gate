---
name: logic-gate
description: Turn an approved spec or grilling outcome into a Prolog fact spec, tag tests to its criteria, and gate agent work with a deterministic Prolog check before review.
---

# logic-gate

A machine-checkable acceptance gate for agent-written code. The human approves a small spec made only of facts. The agent builds test-first. A generic Prolog rule set (`core/rules.pl`) checks the result against facts pulled from git, the test run, the AST and the agent's tool-call log.

Use it after `/grill-me`, `/grilling` or `/to-spec` has settled what to build, and before `/tdd` or `/implement`. In a `/wayfinder` effort, run it at the handoff point, once the map is clear and before any implementation ticket starts.

## Setup (once per repo)

Copy `core/rules.pl`, `core/run.pl` and `core/extract_facts.py` into `verify/`, and `core/conftest.py` to the repo root (or merge its hooks into your existing conftest).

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
4. **Freeze.** Commit `spec.pl` and tag it `logic-gate/base-<slug>`. From now on the spec is read-only for the agent.
5. **Test first.** Every test must carry exactly one criterion marker, e.g. `@pytest.mark.criterion("ac2")`. Run the tests and confirm they fail (red) before writing implementation code.
6. **Implement** until the tests pass (green).
7. **Gate.** Run the tests, then `python verify/extract_facts.py --trace <trace.jsonl> --base <tag> --src <dir>`, then `swipl verify/run.pl`.
   - The trace must come from the harness's tool-call log (e.g. a PostToolUse hook writing JSONL lines like `{"tool": "edit", "arg": "path"}`), never from the model's own account of what it did.
8. **On violations:**
   - Fix the code or the tests. Never edit `spec.pl`, `rules.pl` or `facts.pl`.
   - If the spec itself is wrong, stop. Report which criterion is wrong and why, and hand back to `/grill-me` or a wayfinder grilling ticket. A spec change needs fresh human approval and a new base tag.
9. **Report.** Paste the traceability table (criterion → passing tests or policy status) into the PR description, so review starts from the spec rather than the diff.

## Rules

- `rules.pl` is generic and shared across tasks. Add a new policy only as a new `policy_holds/1` clause, with a test of its own.
- Treat the fact extractor as product code. Every extractor change needs a fixture test, because a missed fact makes `\+` rules pass without any warning.
- Exit code 1 from Prolog means the work is not done, even if every test passes.

## What this gate does NOT prove

It does not prove the code is semantically correct. Tests and review still carry that. The gate proves scope, traceability, the TDD process, the architecture rules, and the constants stated in the spec.
