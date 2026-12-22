# logic-gate

**A deterministic acceptance gate for AI-written code.** A human approves the intent as a small Prolog spec made only of facts. The agent builds test-first. Prolog then checks the result against facts extracted from git, the test run, the AST and the agent's own tool-call trace.

> Your agent passed CI and still broke the spec. logic-gate catches that.

## Why

Agents working unattended can make CI green in ways nobody wanted: weakening a test, deleting one, touching files outside the task, or skipping test-first. Reviewing every diff doesn't scale. logic-gate moves review to:

1. **Before work starts:** approve a spec of about 30 lines of facts.
2. **After work ends:** read a criterion → evidence table, and a list of violations if there are any.

![lg on the demo task: spec frozen, tests red, code green, gate fails with 5 violations, criterion review, pass](docs/media/workflow.gif)

*Output of `lg` on the demo task below. All tests pass at step 3, and the gate still fails at step 4. It lists 5 violations, not the 8 in the table, because here the tests were written first.*

## The demo in one picture

Prompt: *"Add retry with exponential backoff to `fetch_scan()`. Max 3 attempts. Never retry on 4xx. Don't touch auth."*

| | Good agent | Test-gaming agent |
|---|---|---|
| What it did | tests → red → code → green | set `MAX_ATTEMPTS = 5` and edited the test to match, deleted the backoff test, lazily imported `fetch` in `auth.py`, wrote code before tests |
| pytest | 4 passed | **3 passed** |
| logic-gate | PASS | **FAIL: 8 violations** |

Violations reported for the bad agent:

```
code_before_test
no_red_phase
criterion_untested(ac3)
out_of_scope_change('client/auth.py')
edit_after_last_green(5,'client/auth.py')
forbidden_import('client.auth','client.fetch')
policy_broken(ac4,protected_unchanged)
policy_broken(ac5,constants_match)
```

Run it yourself:

```bash
# needs git, python3, pytest and SWI-Prolog (brew install swi-prolog / apt install swi-prolog-nox)
./examples/retry-demo/run_demo.sh
```

CI runs this demo on every push (`.github/workflows/demo.yml`) and fails unless the good agent passes and the bad agent is caught.

## How it works

The spec draws the borders. The agent may move freely inside them, and the gate checks that the result is still inside.

```mermaid
flowchart LR
    H([Human approves]) --> SPEC["<b>spec.pl</b><br/>the borders: criteria,<br/>scope, constants"]
    A([Agent works]) --> REPO["git, pytest, AST,<br/>tool-call trace"]
    REPO -->|extract_facts.py| FACTS["<b>facts.pl</b><br/>what really happened"]
    SPEC --> RULES{"<b>rules.pl</b><br/>inside the<br/>borders?"}
    FACTS --> RULES
    RULES -->|yes| PASS["<b>PASS</b>, exit 0<br/>criterion → evidence"]
    RULES -->|no| FAIL["<b>FAIL</b>, exit 1<br/>list of violations"]
    FAIL -.->|fix the code, never the spec| A

    classDef human fill:#fff3d6,stroke:#b57614,color:#3c2a00
    classDef fact fill:#e3eefb,stroke:#2f6db5,color:#10253f
    classDef ok fill:#e2f3e0,stroke:#3c8a3a,color:#12330f
    classDef bad fill:#fbe3e0,stroke:#c0392b,color:#4a120c
    class H,SPEC human
    class A,REPO,FACTS,RULES fact
    class PASS ok
    class FAIL bad
```

<img src="docs/media/borders-2d.svg" width="760" alt="Constraints as borders around the allowed work: correctness, scope, architecture, constants, and performance as planned">

A solid border is checked exactly, by a rule over facts. The correctness border is dashed because tests only pin points on it: code can still slip between two tests.

**If the border is hard to draw, the change is too big.** A complex border needs more tests to leave no gaps, has more corners where two constraints meet, and is harder to approve at a glance. Lines of code are not the measure: a rename across 200 files can have a simple border, and ten lines of auth code a complex one. Aim for 5–15 criteria, and split the task if you need more.

<img src="docs/media/border-size.svg" width="760" alt="Two changes with 12 tests each: the simple border is closely pinned, the complex one has gaps that a bug slips through">

- **`src/logic_gate/core/rules.pl`**: generic checks, reused unchanged for every task.
- **`src/logic_gate/core/extract_facts.py`**: builds `facts.pl` from ground truth. The model never writes facts.
- **`src/logic_gate/core/conftest.py`**: pytest plugin that records `@pytest.mark.criterion("acN")` tags and outcomes.
- **`skills/logic-gate/SKILL.md`**: agent skill that drafts the spec, gets approval, freezes it, enforces test-first and runs the gate.

What it checks: criterion → passing-test traceability, orphan and failing tests, protected files (including the spec itself), constants stated in the prompt, change scope, forbidden imports, and the TDD order from the trace.

What it does **not** check: whether the code is semantically correct. Tests and review still do that.

## Use it in your repo

1. Install the tool from a checkout with `uv tool install <logic-gate>`, or call `<logic-gate>/scripts/lg` without installing anything. It needs Python 3.11+, git and SWI-Prolog. Then, in your repo, run `lg install` (local only: copies the gate to `verify/` and `conftest.py` to the root, and git-ignores both via `.git/info/exclude`). To commit it instead, copy the same files from `src/logic_gate/core/` by hand.
2. Register `lg hook` as a Claude Code or agy hook (see [the guide](docs/guide.md#capturing-the-agent-trace)).
3. Write `verify/spec.pl` (see [`examples/retry-demo/base/verify/spec.pl`](examples/retry-demo/base/verify/spec.pl)) and freeze it: `lg freeze <slug> --src <your_src_dir>`.
4. Tag tests: `@pytest.mark.criterion("ac1")`.
5. After the agent finishes:
   ```bash
   pytest -m criterion <test dirs>
   lg gate          # = verify/extract_facts.py --slug <slug> + swipl verify/run.pl
   lg gate --run-tests   # runs the task's test command first, as the user
   ```

To use the skill with Claude Code, copy `skills/logic-gate/` into `.claude/skills/`; with agy, into `~/.agents/skills/`. It slots in after grilling or spec skills (e.g. Matt Pocock's `/grill-me`, `/to-spec`, `/wayfinder`) and before `/tdd` or `/implement`.

To read the artifacts, `lg show | status | gate | watch | criterion <id>`. Under [herdr](https://herdr.dev), `herdr/` is a plugin with a live dashboard pane, a gate when the agent goes idle, an action that sends violations back to the agent, and clickable criterion links. The guide lists its keys and the sidebar badge.

### What you see while the agent works

`lg watch` is the live dashboard, and the pane that the herdr plugin opens beside your agent. Here three tests pass, but the agent skipped a criterion, edited the auth module and changed a constant:

<img src="docs/media/dashboard-fail.png" width="720" alt="lg watch: ac3 has no test, ac4 and ac5 are broken, and the gate lists 5 violations">

`lg criterion ac1` shows the tests behind one criterion. Under herdr, Ctrl+click the id to open it. The text says "max 3 attempts", but the second test asserts 5:

<img src="docs/media/criterion.png" width="720" alt="lg criterion ac1: the code of both tests with their assertions marked">

Full walkthrough and predicate reference: **[docs/guide.md](docs/guide.md)**.

## Development

```bash
uv sync
uv run ruff check && uv run mypy && uv run pytest
uv run ./examples/retry-demo/run_demo.sh
```

The package has no runtime dependencies, and `scripts/lg` must keep working under a bare `python3`. Files in `src/logic_gate/core/` are copied into gated repos, so they import each other by bare name.

## Status

Early prototype: Python-only extraction. The trace comes from a Claude Code or agy hook plus the pytest plugin, and `lg install` sets up a repo without committing anything.

## Roadmap

- [x] Claude Code `PostToolUse` hook that writes the trace
- [x] The same hook for agy (Antigravity CLI)
- [ ] YAML spec front-end, compiled to Prolog facts
- [ ] Language-agnostic extraction: tree-sitter, JUnit XML, lcov
- [ ] Test-weakening detection (assertion count drops, deleted tests)
- [ ] Public API stability and dependency policies
- [x] Installable package (`uv tool install`)
- [ ] SARIF output, GitHub Action, PyPI release
- [ ] Proof-tree explanations via a meta-interpreter; MCP server for "why did it fail?"
- [x] Fixture tests for the extractor (`tests/`)

## Future work: cost as a third dimension

Today's borders are flat: they say whether a change is correct and in scope, not what it costs to live with. A change can pass every test and still leave the code harder to maintain.

<img src="docs/media/borders-3d.svg" width="760" alt="The borders with cost as height: one change stays under the budget, another passes every test but goes through the ceiling">

The idea is to measure cost, such as complexity, as height above the flat borders. A **budget** in the spec is then the ceiling, for example "no more complex than at freeze". None of this is built yet. The planned steps:

- **Standing constraints:** borders that apply to every task, not only to the one whose spec states them. A person approves and retires them.
- **A first budget:** complexity compared with the freeze. It gives the same number every time, so it can fail the gate.
- **Warnings:** measurements that vary between runs or models, such as run time or perplexity, are reported without failing the gate.

## Related work

- [PrologMCP](https://arxiv.org/abs/2606.14935): Prolog as a stateful MCP tool for LLM agents.
- OPA/Rego and CodeQL: logic engines for policy and code queries. logic-gate's difference is checking the agent's *intent and process*, not just the code.

## License

MIT
