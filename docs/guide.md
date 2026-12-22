# logic-gate guide

1. [The workflow](#the-workflow)
2. [Writing a spec](#writing-a-spec)
3. [Predicate reference](#predicate-reference)
4. [Using it with grilling, wayfinder and TDD skills](#using-it-with-grilling-wayfinder-and-tdd-skills)
5. [Capturing the agent trace](#capturing-the-agent-trace)
6. [Limitations](#limitations)
7. [Prolog notation used here](#prolog-notation-used-here)

## The workflow

| Stage | Who | Artifact |
|---|---|---|
| 1. Settle intent | human + agent (grilling) | conversation / spec.md |
| 2. Prompt → spec | agent drafts, **human approves** | `verify/spec.pl`, committed and tagged |
| 3. Tests first | agent | each test tagged with one criterion id |
| 4. Red | agent | tests fail |
| 5. Code | agent | implementation |
| 6. Green | agent | tests pass |
| 7. Facts | script, not the model | `verify/facts.pl` |
| 8. Verdict | Prolog | traceability table + violations, exit 0 or 1 |

The design has three layers. `spec.pl` holds what the human approved, `facts.pl` holds what actually happened, and `rules.pl` compares them. All three load into one Prolog database.

## Writing a spec

The spec is **facts only**. A reviewer should be able to read it in two minutes without knowing Prolog.

```prolog
criterion(ac2, test, 'Never retry on 4xx').
criterion(ac4, policy(protected_unchanged), 'Auth module is not modified').
expected_const('client.fetch', 'MAX_ATTEMPTS', 3).
protected_path('verify/spec.pl').      % always: the agent may not relax its own spec
allowed_change('client/fetch.py').
allowed_prefix('tests/').
forbidden_import('client.auth', 'client.fetch').
source_dir('client/').
test_dir('tests/').
```

Guidelines:
- Aim for 5–15 criteria. More than that usually means the task should be split.
- Prefer `allowed_prefix` to long file whitelists. A strict whitelist blocks legitimate refactors.
- Anything the vocabulary can't express becomes a `test` criterion.

## Predicate reference

### spec.pl (human-approved)

| Predicate | Meaning |
|---|---|
| `criterion(Id, How, Desc)` | One acceptance criterion. `How` is `test` (needs a passing test tagged with `Id`) or `policy(Name)` (a named rule over the repo must hold). |
| `expected_const(Module, Name, Value)` | A number from the prompt that must appear as that module-level constant. |
| `protected_path(File)` | A file the agent must not change. |
| `allowed_change(File)` / `allowed_prefix(Dir)` | Files the agent may change. |
| `forbidden_import(A, B)` | Module A must never import B (layering). |
| `source_dir(Dir)` / `test_dir(Dir)` | Where code and tests live, for the TDD-process checks. |

### facts.pl (extracted)

| Predicate | Source |
|---|---|
| `test(TestName, Criterion)` | `@pytest.mark.criterion` markers |
| `test_result(TestName, passed\|failed)` | pytest outcome |
| `changed_file(File)` | `git diff --no-renames` against the base, plus untracked files, minus files unchanged since freeze. Read-only: never stages. |
| `imports(Module, Imported)` | Python AST, including function-local imports. `from pkg import sub` records both `pkg` and `pkg.sub`. |
| `const(Module, Name, Value)` | module-level UPPERCASE constants (AST) |
| `step(N, Tool, Arg)` | Nth trace step: `edit` (hook) or `run_tests` (pytest) |
| `run_by(N, Actor)` | who ran test step N: `agent` (inside Claude Code or agy), `user` (`lg`) or `unknown`. Trace lines without an actor are `unknown`. |
| `changed_since_tests(File)` | a file whose content differs from the work tree the tests ran on (`test_results.json`'s `tree`) |

### rules.pl (generic checks)

Each `violation(X)` clause is one kind of failure. Asking `violation(V)` returns every problem found.

**Criteria**
- `criterion_untested(C)`: a `test` criterion has no test that is both tagged with it and passing.
- `test_failed(T)`: any failing test.
- `tests_not_rerun(F)`: file `F` changed after the tests ran, so the results do not describe the code. Re-run the tests. This works without a trace, for example after release or in CI.
- `orphan_test(T)`: a test ran but isn't tagged with any criterion.
- `unknown_criterion(T, C)`: a test is tagged with an id that isn't in the spec.
- `policy_broken(C, P)`: a criterion's policy can't be proven.

**Policies** (`policy_holds/1`)
- `protected_unchanged`: no file is both protected and changed.
- `constants_match`: every `expected_const` has an identical `const` fact. This catches an agent that changes a constant *and* edits the test to agree with it.

**Scope and architecture**
- `out_of_scope_change(F)`: a changed file is not allowed by `allowed_change` or `allowed_prefix`.
- `forbidden_import(A, B)`: the spec forbids it and the AST shows it.

**TDD process** (from the trace)
- `first_code_edit(N)`: the step number of the earliest edit under a `source_dir` that is not under a `test_dir` (tests may sit inside a package). If there is none, the TDD rules don't fire.
- `code_before_test`: no test file was edited before the first code edit.
- `no_red_phase`: the agent ran no failing test run before the first code edit.
- `no_agent_green`: the agent ran no passing test run after the first code edit.
- `edit_after_last_green(N, F)`: an edit with no passing test run after it, by any actor.

The red and green rules count only `run_by(N, agent)`. A run by the user can show that the code passes, but it cannot show that the agent worked test-first.

**Report**
- `status/3` builds each traceability line. `main/0` prints the table and the de-duplicated violations, and exits 1 if there are any.

## Using it with grilling, wayfinder and TDD skills

logic-gate is designed to sit between "deciding what to build" and "building it":

- **`/grill-me`, `/grilling`:** every resolved branch of the decision tree is a candidate `criterion` or constraint fact.
- **`/to-spec`:** turn the prose spec into `spec.pl`, each fact citing its source line. A human approves it and it is frozen.
- **`/wayfinder`:** once the map is clear and the effort hands off to implementation, freeze `spec.pl`. Resolved grilling and research tickets supply the facts.
- **`/tdd`, `/implement`:** tests carry criterion markers, a hook records the trace, and the gate is the definition of done.
- **`/code-review`:** start from the traceability table, not the diff.

**The one rule that makes it work:** when the spec is wrong, the agent hands back to grilling. It never edits the spec. Otherwise the gate can be made to pass by loosening it.

## Capturing the agent trace

The trace is JSONL with one tool call per line:

```json
{"tool": "edit", "arg": "tests/test_fetch.py"}
{"tool": "run_tests", "arg": "fail", "actor": "agent"}
```

It must come from the harness, not from the model. Two writers append to `<git-dir>/logic-gate/<slug>/trace.jsonl` once `lg freeze <slug>` has marked a task active:

- **`lg hook`** (Claude Code hook) appends one `edit` step per file whose content changed since the last record. It compares content snapshots of the work tree, so it catches edits made by any tool, including `sed -i` in a Bash call.
- **`conftest.py`** (installed at the repo root) appends `run_tests pass|fail` at the end of each pytest session, from pytest's own exit status. A piped `pytest | tail` cannot pass for green. Edits made before the run in the same shell command are appended first. The step records the actor: `$LG_ACTOR` if set (`lg` sets `user`), else `agent` when `$CLAUDECODE` (Claude Code) or `$ANTIGRAVITY_AGENT` (agy) is set, else `unknown`.

The conftest also writes `build/test_results.json` as `{"tree": ..., "results": [...]}`. Each result has the test's name, its node id relative to the repo, its criteria and its outcome. `tree` is the git tree id of the whole work tree when the session started, built in a copy of the index so the real index is not touched. The extractor compares it with the work tree at gate time.

With `LG_UNRECORDED=1`, a session writes neither results nor a trace step. `lg criterion` sets it for `r`, because a partial run would replace the results of the other criteria. Such a run is never evidence for the gate.

**Which tests to run.** The agent runs only the criterion tests: `pytest -m criterion <test dirs>`. A test without a marker is an `orphan_test`, and every pytest session overwrites `test_results.json` and adds a trace step. Run regression tests outside the gated work, or before the gate's final criterion run.

Register the hook in `~/.claude/settings.json`, from the logic-gate checkout or as the installed `lg hook`, never from a copy inside the gated repo:

```json
"hooks": {
  "PostToolUse":        [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
                          "hooks": [{"type": "command", "command": "python3 /path/to/logic-gate/scripts/lg hook"}]}],
  "PostToolUseFailure": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash",
                          "hooks": [{"type": "command", "command": "python3 /path/to/logic-gate/scripts/lg hook"}]}]
}
```

The hook does nothing in a work tree with no active task. `PostToolUseFailure` matters because a Bash command that exits non-zero can still have changed files.

For agy (Antigravity CLI), add a named hook to `~/.gemini/config/hooks.json`. agy fires `PostToolUse` also when a tool fails, so one event is enough. Its edit tools have other names (`write_to_file`, `edit_file`, `run_command`, ...), so match all tools: the hook only records files whose content changed.

```json
"logic-gate": {
  "PostToolUse": [{"matcher": "*",
                   "hooks": [{"type": "command", "command": "python3 /path/to/logic-gate/scripts/lg hook"}]}]
}
```

`lg hook` prints `{}` because agy reads hook output as JSON. Link the skill with `ln -s /path/to/logic-gate/skills/logic-gate ~/.agents/skills/logic-gate`. The herdr plugin needs no change: herdr detects agy's idle state from the screen.

The trace lives under the git dir, so it is out of the work tree and out of `git status`. An agent with shell access could still write there. The gate trusts the hook, not the agent, and the skill forbids touching `.git/logic-gate/`.

### Local mode

`lg install` installs everything without committing it: the rules and the extractor go to `verify/`, `conftest.py` to the root, and both go into `.git/info/exclude`. The repo keeps these copies, so upgrading `lg` does not change its rules until you run `lg install` again. `lg freeze` keeps the approved spec as a blob in `refs/logic-gate/<slug>/spec`. It also keeps the whole work tree in `refs/logic-gate/<slug>/tree`, so `lg criterion` can show what changed in a test since then. The extractor reports `verify/spec.pl` as changed when the file on disk no longer matches that blob, so `protected_unchanged` still guards an ignored spec. Files that were dirty or untracked at freeze are recorded in `baseline.json` and only count if their content changes afterwards.

## Viewing the artifacts: `lg` and herdr

`lg` (installed, or `scripts/lg` in the checkout) reads a task of the work tree in `--cwd` (default: the current directory): `--slug`, else the active task, else the task released last. The released fallback prints a notice, because edits after a release are not in the trace. `lg approve` and the idle gate use the active task only.

| Command | Does |
|---|---|
| `lg install` | Copies the gate into the repo and ignores it locally. Run it again to update the copies |
| `lg freeze <slug> --src <dir>` | Freezes the approved spec and starts the trace. `--src` can repeat. `--test-cmd` is how the repo runs its criterion tests (default `uv run pytest -m criterion`), `--spec` the spec's path |
| `lg show` | Last verdict (or the approved spec, before the first gate), then the trace as a numbered timeline: test edits, code edits, red and green runs |
| `lg gate [--run-tests]` | Runs the extractor and `swipl verify/run.pl`, saves the verdict in `<git-dir>/logic-gate/<slug>/last_gate.{txt,json}`, exits 0 or 1. `--run-tests` first runs `task.json`'s `test_cmd` on the spec's test dirs, as the user |
| `lg status` | One line, e.g. `retry: green +1 edits · PASS (stale) · TESTS STALE (1 changed)`. `(stale)` means the trace grew after the last gate. `TESTS STALE` means files changed after the last test run (checked live against `test_results.json`'s `tree`) |
| `lg watch [--once]` | Live dashboard, used as the herdr pane. It redraws when the trace, the results, the spec or the work tree change, and shows test freshness, each criterion's state from the current results, the last violations and the trace tail. Keys: `r` run the tests and gate, `g` gate, `s` send violations to the agent, `q` quit |
| `lg criterion <id> [--once]` | Review one criterion: its text, then each test tagged with it in the last recorded run, with its outcome, place, change since freeze (new, changed, unchanged) and current code. `▸` marks the assertions. Keys: `1`-`9` open the test at its line in `$VISUAL` or `$EDITOR`, `d` diff the test files since the freeze, `r` rerun only these tests, arrows scroll, `q` close. With `--once` or in a pipe it prints and exits |
| `lg release` | Stops tracing and clears the herdr badge |
| `lg hook` | Claude Code and agy hook: the trace hook, plus the herdr badge |
| `lg herdr-event` | herdr plugin event: gate when the task's agent goes idle; toast on FAIL |
| `lg herdr-action <name>` | herdr plugin actions: `dashboard`, `check` (the dashboard, running the tests and gate at once), `send-violations`, `open-criterion` |
| `lg approve` | Run the tests (output in `last_tests.txt`), gate, then invoke hunk's `approve-commit` only on PASS |

### herdr setup

1. Point the Claude Code or agy hook at `python3 /path/to/logic-gate/scripts/lg hook` (see above). The first herdr agent pane that acts after a freeze owns the task's badge; others in the same work tree do not overwrite it.
2. `herdr plugin link /path/to/logic-gate/herdr` (no build step: the manifest calls `scripts/lg` in the same checkout). The plugin has:
   - **Event** `pane.agent_status_changed`: when the badge owner goes idle or done, and the trace has a test run that the last verdict has not seen, `lg` gates and toasts on FAIL. It does not run tests: event time limits are not documented, and a stale result fails the gate anyway.
   - **Actions** `logic-gate.dashboard`, `logic-gate.check`, `logic-gate.send-violations`, `logic-gate.open-criterion`. The dashboard opens as a split on the focused pane's work tree. `check` opens it and runs the tests there, so long test runs stay visible.
   - **send-violations** re-gates (without running tests) and sends the violations to the task's agent pane with `herdr agent prompt`, framed as "fix the code or the tests, never the spec". With a PASS it sends nothing.
   - **Link handler**: in `lg show`, `lg watch` and `lg criterion` with colour on, criterion ids are OSC 8 links `logic-gate://criterion/<id>?root=…&slug=…`. Ctrl+click opens `lg criterion` in an overlay, where the tests can be read, edited, diffed and rerun. herdr needs `ui.mouse_capture` for link clicks.
3. Add keys and the sidebar token to `~/.config/herdr/config.toml`, then `herdr server reload-config`:

```toml
[[keys.command]]
key = "alt+g"
type = "popup"
command = "/path/to/logic-gate/scripts/lg show --color always --cwd \"$HERDR_ACTIVE_PANE_CWD\" 2>&1 | less -R"
width = "90%"
height = "90%"

[[keys.command]]
key = "alt+shift+g"
type = "popup"
command = "{ /path/to/logic-gate/scripts/lg gate --run-tests --cwd \"$HERDR_ACTIVE_PANE_CWD\"; echo \"[lg gate exited $?]\"; } 2>&1 | less -R"
width = "90%"
height = "90%"

[[keys.command]]
key = "alt+shift+c"
type = "shell"
command = "/path/to/logic-gate/scripts/lg approve --cwd \"$HERDR_ACTIVE_PANE_CWD\""

[[keys.command]]
key = "alt+l"
type = "plugin_action"
command = "logic-gate.dashboard"

[[keys.command]]
key = "alt+shift+l"
type = "plugin_action"
command = "logic-gate.check"

[[keys.command]]
key = "alt+shift+s"
type = "plugin_action"
command = "logic-gate.send-violations"

[ui.sidebar.agents]
rows = [["state_icon", "machine", "workspace", "tab"], ["agent", "$gate"]]
```

`lg approve`, `lg herdr-event` and `lg herdr-action` run detached, so any error they hit is raised as a herdr toast before they exit non-zero.

## Limitations

- **The gate sees only what the extractor turns into facts.** It checks scope, structure, constants and process, not behaviour. Tests still verify behaviour.
- **Missing facts pass silently.** Rules built on `\+` succeed when a fact is absent, so an extractor gap gives a false pass. Test the extractor with fixtures.
- **`no_red_phase` is loose.** It only requires some failing run before the first code edit. A stricter version would require it to fall between the test edit and the code edit.
- **`constants_match` compares exactly.** `3` and `3.0` are different terms in Prolog.
- **Python only for now.** Language-agnostic extraction (tree-sitter, JUnit XML) is on the roadmap.

## Prolog notation used here

- `Head :- Body.` means the head is true if every goal in the body is true. Commas mean AND.
- `\+ Goal` means "Goal can't be proven." This is the closed-world assumption: missing means false.
- Capitalised names are variables. Prolog tries every binding that makes the body true.
- `forall(A, B)` means "for every solution of A, B holds."
- `:- dynamic p/N.` declares a predicate so that having zero facts for it fails quietly instead of raising an error.

Recommended reading: Markus Triska, *The Power of Prolog* (free online); Sterling & Shapiro, *The Art of Prolog*.
