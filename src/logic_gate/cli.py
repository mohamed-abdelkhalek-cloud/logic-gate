"""lg: read and run the logic-gate artifacts of the frozen task in a work tree.

    lg install                              copy the gate into the repo, ignored by git
    lg freeze <slug> --src DIR [--test-cmd CMD] [--spec FILE]   freeze the approved spec, trace
    lg show    [--color auto|always|never]  last verdict (or the spec), then the trace timeline
    lg gate    [--run-tests] [--quiet]      (run the criterion tests,) extract facts, run swipl,
                                            save the verdict
    lg status                               one line: TDD state, verdict, test freshness
    lg watch   [--once]                     live dashboard (herdr pane): keys r g s q
    lg criterion <id> [--once]              review one criterion: its tests' code and outcomes;
                                            keys 1-9 d r q (--once or a pipe: print only)
    lg release                              stop tracing and clear the herdr badge
    lg hook                                 agent hook (Claude Code, agy): trace + herdr badge
    lg herdr-event                          herdr plugin event: gate when the task's agent idles
    lg herdr-action <dashboard|check|send-violations|open-criterion>   herdr plugin actions
    lg approve                              run the tests and gate, then hunk's approve-commit
                                            only on PASS

Every command takes --cwd (default: the current directory) and --slug (default: the
active task, else the task released last, with a notice; approve and the idle gate
use the active task only). herdr is reached through $HERDR_BIN_PATH, which herdr sets in its panes,
popups and plugin commands; without it the herdr steps are skipped.

Test runs started by lg are recorded in the trace as the user's (LG_ACTOR=user): they
verify the code, but never stand in for the agent's own red and green runs.
"""
import argparse
import contextlib
import datetime
import json
import os
import pathlib
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import termios
import textwrap
import tty
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import gitstate
import trace_hook
from logic_gate import freeze, install, testsource

BADGE_SOURCE = "logic-gate"
APPROVE_ACTION = "jhochenbaum.hunkdiff.approve-commit"
IDLE_STATES = ("idle", "done")
PLUGIN_ID = "logic-gate"
LINK_SCHEME = "logic-gate://"
WATCH_POLL_S = 2.0
PYTEST_OK = (0, 1)  # all passed, some failed: both leave results for the gate to judge
COLORS = {"red": "31", "green": "32", "yellow": "33", "cyan": "36", "dim": "2", "bold": "1"}


@dataclass(frozen=True)
class Task:
    root: pathlib.Path
    slug: str

    @property
    def dir(self) -> pathlib.Path:
        return gitstate.task_dir(self.root, self.slug)

    def trace(self) -> list[dict[str, str]]:
        return [json.loads(line) for line in (self.dir / "trace.jsonl").read_text().splitlines()
                if line.strip()]

    def config(self) -> dict[str, Any]:
        path = self.dir / "task.json"
        if not path.exists():
            src = " ".join(f'"{d}"' for d in spec_layout(self).source_dirs) or '"<dir>"'
            raise SystemExit(
                f"task '{self.slug}' was frozen by an older logic-gate and has no {path}.\n"
                "Create it with the dirs the extractor should scan, e.g.:\n"
                f"  python3 -c 'import json,sys; json.dump({{\"src\": sys.argv[1:], "
                f"\"spec\": \"verify/spec.pl\"}}, open(\"{path}\", \"w\"))' {src}")
        return json.loads(path.read_text())

    def frozen_spec(self) -> str:
        return gitstate.git(self.root, "cat-file", "blob", gitstate.spec_ref(self.slug))

    def spec_drifted(self) -> bool:
        spec = self.root / str(self.config()["spec"])
        return not spec.is_file() or spec.read_text() != self.frozen_spec()

    def last_gate(self) -> dict[str, Any] | None:
        path = self.dir / "last_gate.json"
        return json.loads(path.read_text()) if path.exists() else None

    @property
    def active(self) -> bool:
        return gitstate.active_slug(self.root) == self.slug


# ---------- locating the task ----------

def frozen_slugs(root: pathlib.Path) -> list[str]:
    refs = gitstate.git(root, "for-each-ref", "--format=%(refname)", "refs/logic-gate/")
    return sorted({r.split("/")[2] for r in refs.split() if r.endswith("/base")})


def locate(root: pathlib.Path, slug: str | None) -> Task | None:
    """--slug, else the active task, else the task released last; None when there is none."""
    slug = slug or gitstate.active_slug(root) or gitstate.last_slug(root)
    if slug is None:
        return None
    task = Task(root, slug)
    if not task.dir.is_dir():
        raise SystemExit(f"task '{slug}' has no state in {task.dir}")
    return task


def find_task(cwd: pathlib.Path, slug: str | None) -> Task:
    root = gitstate.repo_root(cwd)
    task = locate(root, slug)
    if task is None:
        known = ", ".join(frozen_slugs(root)) or "none"
        raise SystemExit(f"no active or released logic-gate task in {root} (frozen before: "
                         f"{known}); pass --slug or run lg freeze")
    if slug is None and not task.active:
        print(f"lg: no active task; using '{task.slug}', released last. Edits after the "
              "release are not in its trace.", file=sys.stderr)
    return task


def active_task(cwd: pathlib.Path) -> Task | None:
    """The active task under cwd, or None when cwd is outside git or nothing is frozen."""
    try:
        root = gitstate.repo_root(cwd)
    except subprocess.CalledProcessError:
        return None
    slug = gitstate.active_slug(root)
    return Task(root, slug) if slug else None


# ---------- reading the spec through Prolog ----------

@dataclass(frozen=True)
class Layout:
    criteria: list[tuple[str, str, str]]
    source_dirs: list[str]
    test_dirs: list[str]

    def kind(self, path: str) -> str:
        if any(path.startswith(d) for d in self.test_dirs):
            return "test"
        if any(path.startswith(d) for d in self.source_dirs):
            return "code"
        return "other"


SPEC_QUERY = ("forall(criterion(I,H,D), format('C\\t~q\\t~q\\t~w~n', [I,H,D])), "
              "forall(source_dir(S), format('S\\t~w~n', [S])), "
              "forall(test_dir(T), format('T\\t~w~n', [T]))")


def spec_layout(task: Task) -> Layout:
    """Criteria and dirs of the approved (frozen) spec, parsed by swipl itself."""
    with tempfile.NamedTemporaryFile("w", suffix=".pl") as fh:
        fh.write(task.frozen_spec())
        fh.flush()
        out = subprocess.run(["swipl", "-q", "-g", f"consult('{fh.name}')", "-g", SPEC_QUERY,
                              "-t", "halt"], check=True, capture_output=True, text=True).stdout
    rows = [line.split("\t") for line in out.splitlines()]
    return Layout(criteria=[(r[1], r[2], r[3]) for r in rows if r[0] == "C"],
                  source_dirs=[r[1] for r in rows if r[0] == "S"],
                  test_dirs=[r[1] for r in rows if r[0] == "T"])


# ---------- status ----------

def tdd_state(trace: list[dict[str, str]]) -> str:
    runs = [i for i, s in enumerate(trace) if s["tool"] == "run_tests"]
    if not runs:
        edits = len(trace)
        return f"no test runs, {edits} edits" if edits else "no steps yet"
    state = "green" if trace[runs[-1]]["arg"] == "pass" else "red"
    after = len(trace) - runs[-1] - 1
    return f"{state} +{after} edits" if after else state


def verdict(task: Task, trace_len: int) -> str:
    gate = task.last_gate()
    if gate is None:
        return "gate not run"
    text = "PASS" if gate["exit"] == 0 else f"FAIL {gate['violations']}"
    return f"{text} (stale)" if gate["trace_len"] != trace_len else text


GATE_OUTPUTS = {"verify/facts.pl", "build/test_results.json"}


def stale_files(task: Task) -> list[str] | None:
    """Files changed since the last test run; None when no results carry a work-tree id."""
    path = task.root / "build" / "test_results.json"
    if not path.is_file():
        return None
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict) or "tree" not in doc:
        return None  # written by an older conftest.py: the extractor refuses it loudly
    now = gitstate.worktree_tree(task.root)
    return [p for p in gitstate.changed_since(task.root, doc["tree"], now)
            if p not in GATE_OUTPUTS]


def freshness(stale: list[str] | None) -> str:
    if stale is None:
        return "no test results"
    return f"TESTS STALE ({len(stale)} changed)" if stale else "tests fresh"


def status_line(task: Task) -> str:
    trace = task.trace()
    name = task.slug if task.active else f"{task.slug} (released)"
    drift = " · SPEC CHANGED" if task.spec_drifted() else ""
    return (f"{name}: {tdd_state(trace)} · {verdict(task, len(trace))} · "
            f"{freshness(stale_files(task))}{drift}")


# ---------- tests ----------

def test_command(task: Task) -> list[str]:
    """task.json's test_cmd plus the approved spec's test dirs."""
    test_dirs = spec_layout(task).test_dirs
    if not test_dirs:
        raise SystemExit(f"the spec of '{task.slug}' names no test_dir/1: nothing to run")
    return [*base_test_command(task), *test_dirs]


def base_test_command(task: Task) -> list[str]:
    config = task.config()
    if "test_cmd" not in config:
        raise SystemExit(f"task '{task.slug}' has no test_cmd in {task.dir / 'task.json'} "
                         '(frozen by an older logic-gate): add e.g. "test_cmd": '
                         '["uv", "run", "pytest", "-m", "criterion"]')
    return list(config["test_cmd"])


def run_tests(task: Task, log: pathlib.Path | None) -> None:
    """Run the criterion tests as the user; output to `log`, or to the terminal when None."""
    cmd = test_command(task)
    env = {**os.environ, "LG_ACTOR": "user"}
    if log is None:
        print(f"$ {' '.join(cmd)}", flush=True)
        code = subprocess.run(cmd, cwd=task.root, env=env, check=False).returncode
    else:
        with open(log, "w") as fh:
            code = subprocess.run(cmd, cwd=task.root, env=env, stdout=fh,
                                  stderr=subprocess.STDOUT, check=False).returncode
    if code not in PYTEST_OK:
        where = f"; output in {log}" if log else ""
        raise SystemExit(f"tests could not run: {' '.join(cmd)} exited {code}{where}")


# ---------- gate ----------

def run_gate(task: Task) -> tuple[dict[str, Any], str]:
    """Extract facts, run the Prolog gate, save and return (summary, report text)."""
    if not (task.root / "build" / "test_results.json").is_file():
        raise SystemExit("no build/test_results.json: run the tests before the gate")
    src = [arg for d in task.config()["src"] for arg in ("--src", d)]
    extract = subprocess.run([sys.executable, "verify/extract_facts.py", "--slug", task.slug, *src],
                             cwd=task.root, capture_output=True, text=True, check=False)
    if extract.returncode != 0:
        raise SystemExit(f"extract_facts.py failed:\n{extract.stderr}")
    gate = subprocess.run(["swipl", "verify/run.pl"], cwd=task.root, capture_output=True,
                          text=True, check=False)
    if gate.returncode not in (0, 1):
        raise SystemExit(f"swipl exited {gate.returncode}:\n{gate.stdout}{gate.stderr}")
    violations = 0
    if gate.returncode == 1:
        match = re.search(r"RESULT: FAIL \((\d+) violations\)", gate.stdout)
        if match is None:
            raise SystemExit(f"gate exited 1 without a RESULT line:\n{gate.stdout}")
        violations = int(match.group(1))
    report = gate.stdout + (f"\nswipl stderr:\n{gate.stderr}" if gate.stderr.strip() else "")
    summary = {"exit": gate.returncode, "violations": violations,
               "trace_len": len(task.trace()),
               "at": datetime.datetime.now().isoformat(timespec="seconds")}
    (task.dir / "last_gate.txt").write_text(report)
    (task.dir / "last_gate.json").write_text(json.dumps(summary, indent=1) + "\n")
    return summary, report


def violation_lines(report: str) -> list[str]:
    tail = report.split("== Violations ==", 1)
    return [line.strip() for line in tail[1].splitlines() if line.startswith("  ")] \
        if len(tail) == 2 else []


# ---------- herdr ----------

def herdr(*args: str) -> str | None:
    """Run the herdr CLI; None when not inside herdr (no $HERDR_BIN_PATH)."""
    binary = os.environ.get("HERDR_BIN_PATH")
    if not binary:
        return None
    res = subprocess.run([binary, *args], capture_output=True, text=True, check=False)
    if res.returncode != 0:  # herdr reports errors as JSON on stdout: keep its message
        raise SystemExit(f"herdr {' '.join(args[:3])} failed: "
                         f"{(res.stdout + res.stderr).strip()}")
    return res.stdout


def badge_pane(task: Task) -> str | None:
    path = task.dir / "herdr_pane"
    return path.read_text().strip() if path.exists() else None


def report_badge(task: Task, text: str | None) -> None:
    """Set (or with None clear) the $gate sidebar token on the task's agent pane."""
    pane = badge_pane(task)
    if pane is None:
        return  # no herdr agent pane has touched this task yet
    token = ["--token", f"gate=gate: {text}"[:80]] if text else ["--clear-token", "gate"]
    try:
        herdr("pane", "report-metadata", pane, "--source", BADGE_SOURCE, *token)
    except SystemExit as err:  # display only: say so, keep the verdict
        print(f"lg: could not update the herdr badge on {pane}: {err.code}", file=sys.stderr)


def notify(title: str, body: str, sound: str) -> None:
    herdr("notification", "show", title, "--body", body[:300], "--sound", sound)


@contextlib.contextmanager
def toast_on_error(title: str) -> Iterator[None]:
    """Detached commands have no visible stderr: raise a toast, then fail as usual."""
    try:
        yield
    except SystemExit as err:
        if err.code not in (0, None):
            notify(title, str(err.code), "request")
        raise
    except Exception as err:
        notify(title, f"{type(err).__name__}: {err}", "request")
        raise


# ---------- rendering ----------

@dataclass(frozen=True)
class Style:
    on: bool  # ANSI colours and OSC 8 links

    def paint(self, text: str, color: str) -> str:
        return f"\033[{COLORS[color]}m{text}\033[0m" if self.on else text

    def link(self, text: str, url: str) -> str:
        return f"\033]8;;{url}\033\\{text}\033]8;;\033\\" if self.on else text


def style_for(mode: str) -> Style:
    return Style(mode == "always" or (mode == "auto" and sys.stdout.isatty()))


def criterion_url(task: Task, cid: str) -> str:
    """Ctrl+click target for the herdr link handler (see herdr/herdr-plugin.toml)."""
    query = urllib.parse.urlencode({"root": str(task.root), "slug": task.slug})
    return f"{LINK_SCHEME}criterion/{urllib.parse.quote(cid)}?{query}"


def link_ids(task: Task, layout: Layout, style: Style, line: str) -> str:
    """Turn each criterion id in `line` into a link that opens the criterion."""
    ids = [cid for cid, _, _ in layout.criteria]
    if not style.on or not ids:
        return line
    pattern = re.compile(r"\b(" + "|".join(map(re.escape, ids)) + r")\b")
    return pattern.sub(lambda m: style.link(m.group(1), criterion_url(task, m.group(1))), line)


def trace_lines(layout: Layout, style: Style, steps: list[tuple[int, dict[str, str]]],
                ) -> list[str]:
    out = []
    for n, step in steps:
        if step["tool"] == "run_tests":
            passed = step["arg"] == "pass"
            by = step.get("actor", "unknown")
            out.append(style.paint(f"{n:>4}  tests {'PASS' if passed else 'FAIL'}",
                                   "green" if passed else "red")
                       + (style.paint(f"  ({by})", "dim") if by != "agent" else ""))
        else:
            kind = layout.kind(step["arg"])
            color = {"test": "cyan", "code": "yellow", "other": "dim"}[kind]
            out.append(f"{n:>4}  {style.paint(f'edit  {kind:<5}', color)} {step['arg']}")
    return out


def gate_line_color(line: str) -> str | None:
    if "PASS" in line or "covered_by" in line or "holds(" in line:
        return "green"
    if line.startswith("  ") or "FAIL" in line or "UNCOVERED" in line or "BROKEN" in line:
        return "red"
    return None


def render_show(task: Task, style: Style) -> str:
    trace, layout = task.trace(), spec_layout(task)
    base = gitstate.git(task.root, "rev-parse", "--short", gitstate.base_ref(task.slug)).strip()
    status = status_line(task)
    out = [style.paint(f"logic-gate · {task.slug} · base {base} · {task.root}", "bold"),
           style.paint(status, "yellow" if "FAIL" in status or "STALE" in status else "cyan"),
           ""]
    if task.spec_drifted():
        out += [style.paint("verify/spec.pl differs from the approved spec: the gate will fail",
                            "red"), ""]
    gate = task.last_gate()
    if gate is None:
        out.append(style.paint("── Approved spec (gate not run yet: lg gate) ──", "bold"))
        out += [link_ids(task, layout, style, f"{cid:<6} {how:<28} {desc}")
                for cid, how, desc in layout.criteria]
    else:
        out.append(style.paint(f"── Last gate {gate['at']} ──", "bold"))
        for line in (task.dir / "last_gate.txt").read_text().splitlines():
            color = gate_line_color(line)
            text = link_ids(task, layout, style, line)  # before paint: \b needs a bare id
            out.append(style.paint(text, color) if color else text)
    out += ["", style.paint(f"── Trace ({len(trace)} steps) ──", "bold")]
    out += trace_lines(layout, style, list(enumerate(trace, 1)))
    return "\n".join(out)


# ---------- one criterion (link handler target) ----------

def test_results(task: Task) -> list[dict[str, Any]]:
    """Per-test results of the last pytest session; [] when none were written."""
    path = task.root / "build" / "test_results.json"
    doc = json.loads(path.read_text()) if path.is_file() else {"results": []}
    return doc["results"] if isinstance(doc, dict) else doc


def criterion_state(task: Task, cid: str, how: str) -> tuple[str, str]:
    """(state, colour) now: tests from the current results, policies from the last gate."""
    if how == "test":
        outcomes = [r["outcome"] for r in test_results(task) if cid in r["criteria"]]
        failed, passed = outcomes.count("failed"), outcomes.count("passed")
        return (f"✗ {failed} failed", "red") if failed else \
            (f"✓ {passed} passed", "green") if passed else ("· no test", "yellow")
    report = task.dir / "last_gate.txt"
    match = re.search(rf"^{re.escape(cid)}\s+(\S+)", report.read_text(), re.M) \
        if report.exists() else None
    if match is None:
        return "· gate not run", "yellow"
    return ("✓ holds", "green") if match.group(1).startswith("holds(") else ("✗ broken", "red")


@dataclass(frozen=True)
class CriterionTest:
    """One test function tagged with the criterion; parametrized cases are grouped."""
    path: str
    names: list[str]                # class path, then function name
    cases: list[dict[str, Any]]     # its entries in test_results.json
    source: testsource.TestSource | None
    note: str                       # change since freeze, or why there is no source

    @property
    def line(self) -> int:
        return self.source.def_line if self.source else 1


def since_freeze(task: Task, path: str, names: list[str],
                 source: testsource.TestSource) -> str:
    tree = gitstate.frozen_tree(task.root, task.slug)
    if tree is None:
        return "no freeze snapshot (older logic-gate)"
    text = gitstate.file_in_tree(task.root, tree, path)
    try:
        before = testsource.find_test(text, names) if text is not None else None
    except SyntaxError:
        return "file did not parse at freeze"
    if before is None:
        return "new since freeze"
    return "unchanged since freeze" if before.lines == source.lines else "CHANGED since freeze"


def criterion_tests(task: Task, cid: str) -> list[CriterionTest]:
    """The tests of the last recorded run tagged `cid`, with their source as it is now."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for result in test_results(task):
        if cid not in result["criteria"]:
            continue
        if "nodeid" not in result:
            raise SystemExit("build/test_results.json has no test node ids: it was written by "
                             "an older conftest.py; run lg install, then the tests")
        path, names = testsource.split_nodeid(result["nodeid"])
        groups.setdefault("::".join([path, *names]), []).append(result)
    tests = []
    for key, cases in groups.items():
        path, names = testsource.split_nodeid(key)
        source, note = None, "file is gone"
        if (task.root / path).is_file():
            try:
                source = testsource.find_test((task.root / path).read_text(), names)
                note = since_freeze(task, path, names, source) if source else \
                    "not defined in this file now"
            except SyntaxError as err:
                note = f"file does not parse: {err}"
        tests.append(CriterionTest(path, names, cases, source, note))
    return tests


def marker_places(task: Task, cid: str, test_dirs: list[str],
                  shown: list[CriterionTest]) -> list[str]:
    """Places that name the criterion's marker outside the tests already shown."""
    if not test_dirs:
        return []
    grep = subprocess.run(["git", "grep", "--untracked", "-n", "-F",
                           "-e", f'criterion("{cid}")', "-e", f"criterion('{cid}')",
                           "--", *test_dirs], cwd=task.root, capture_output=True, text=True,
                          check=False)
    if grep.returncode not in (0, 1):  # 1: no match
        raise SystemExit(f"git grep failed: {grep.stderr}")
    spans = [(t.path, t.source.first, t.source.last) for t in shown if t.source]

    def is_shown(place: str) -> bool:
        path, line, _ = place.split(":", 2)
        return any(path == p and first <= int(line) <= last for p, first, last in spans)

    return [place for place in grep.stdout.splitlines() if not is_shown(place)]


def criterion_test_lines(number: int, test: CriterionTest, style: Style) -> list[str]:
    outcomes = [c["outcome"] for c in test.cases]
    ok = all(o == "passed" for o in outcomes)
    counts = ", ".join(f"{outcomes.count(o)} {o}" for o in dict.fromkeys(outcomes))
    place = f"{test.path}:{test.line}" if test.source else test.path
    key = f"[{number}]" if number <= 9 else "   "
    out = [f"{key} {style.paint(('✓' if ok else '✗') + ' ' + counts, 'green' if ok else 'red')}  "
           f"{style.paint('::'.join(test.names), 'bold')}  {place}  "
           f"{style.paint(test.note, 'dim' if test.note.startswith('unchanged') else 'yellow')}"]
    if len(test.cases) > 1:
        out += [style.paint(f"      {c['outcome']}: {c['test']}", "red")
                for c in test.cases if c["outcome"] != "passed"]
    if test.source:
        for n, line in enumerate(test.source.lines, test.source.first):
            asserts = n in test.source.asserts
            out.append(f"{n:>5} {style.paint('▸ ' + line, 'cyan') if asserts else '  ' + line}")
    return [*out, ""]


def render_criterion(task: Task, cid: str, style: Style, width: int) -> str:
    layout = spec_layout(task)
    rows = [c for c in layout.criteria if c[0] == cid]
    if not rows:
        known = ", ".join(c[0] for c in layout.criteria)
        raise SystemExit(f"'{cid}' is not a criterion of '{task.slug}' (criteria: {known})")
    _, how, desc = rows[0]
    state, color = criterion_state(task, cid, how)
    out = [style.paint(f"{cid} · {how} · task {task.slug}", "bold") + "  "
           + style.paint(state, color), *textwrap.wrap(desc, width), ""]
    stale = stale_files(task)
    if stale:
        out += [style.paint(f"Outcomes are stale: {len(stale)} files changed since the last "
                            "recorded run", "yellow"), ""]
    tests = criterion_tests(task, cid)
    for number, test in enumerate(tests, 1):
        out += criterion_test_lines(number, test, style)
    if how == "test" and not tests:
        out += ["No test tagged with it in the last recorded run.", ""]
    places = marker_places(task, cid, layout.test_dirs, tests)
    if places:
        out.append(style.paint("── Marker also at ──", "bold"))
        out += [f"  {place}" for place in places]
    return "\n".join(out).rstrip("\n")


# ---------- reviewing a criterion (herdr overlay) ----------

CRITERION_KEYS = "1-9 edit test · d diff since freeze · r rerun these tests · ↑↓ scroll · q close"
# How editors take a line number; anything not listed gets vi's `+LINE FILE`.
FILE_COLON_LINE: dict[str, list[str]] = {"hx": [], "helix": [], "zed": [], "subl": [],
                                         "code": ["--goto"], "codium": ["--goto"],
                                         "cursor": ["--goto"]}


def editor_command(path: pathlib.Path, line: int) -> list[str]:
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "")
    if not editor:
        raise SystemExit("set $VISUAL or $EDITOR to open tests")
    flags = FILE_COLON_LINE.get(pathlib.Path(editor[0]).name)
    if flags is None:
        return [*editor, f"+{line}", str(path)]
    return [*editor, *flags, f"{path}:{line}"]


def run_in_terminal(cmd: list[str], cwd: pathlib.Path, env: dict[str, str]) -> int:
    try:
        return subprocess.run(cmd, cwd=cwd, env={**os.environ, **env}, check=False).returncode
    except FileNotFoundError as err:
        raise SystemExit(f"cannot run {cmd[0]}: {err.strerror}") from err


def edit_test(task: Task, tests: list[CriterionTest], number: int) -> str:
    if number > len(tests):
        raise SystemExit(f"no test [{number}]")
    test = tests[number - 1]
    path = task.root / test.path
    if not path.is_file():
        raise SystemExit(f"{test.path} is gone")
    cmd = editor_command(path, test.line)
    code = run_in_terminal(cmd, task.root, {})
    if code != 0:
        raise SystemExit(f"{cmd[0]} exited {code}")
    return ""


def diff_tests(task: Task, tests: list[CriterionTest]) -> str:
    """The test files' changes since the freeze, in git's configured pager."""
    if not tests:
        raise SystemExit("no tests to diff")
    tree = gitstate.frozen_tree(task.root, task.slug)
    if tree is None:
        raise SystemExit(f"task '{task.slug}' was frozen by an older logic-gate, which kept no "
                         "work-tree snapshot: no diff")
    now = gitstate.worktree_tree(task.root)
    files = sorted({t.path for t in tests} & set(gitstate.changed_since(task.root, tree, now)))
    if not files:
        return "test files unchanged since freeze"
    code = run_in_terminal(["git", "--literal-pathspecs", "diff", tree, now, "--", *files],
                           task.root, {"LESS": "-R"})  # git's default -F would not wait
    if code != 0:
        raise SystemExit(f"git diff exited {code}")
    return ""


def rerun_tests(task: Task, tests: list[CriterionTest]) -> str:
    """Run only these tests, unrecorded: a partial run must not replace the full results."""
    if not tests:
        raise SystemExit("no tests to run")
    cmd = [*base_test_command(task),
           *dict.fromkeys("::".join([t.path, *t.names]) for t in tests)]
    print(f"$ {shlex.join(cmd)}", flush=True)
    code = run_in_terminal(cmd, task.root, {"LG_ACTOR": "user", "LG_UNRECORDED": "1"})
    input("\n[Enter to go back] ")
    result = {0: "passed", 1: "FAILED"}.get(code, f"could not run (exit {code})")
    return f"rerun {result}; not recorded: use lg gate --run-tests for the gate"


def criterion_action(task: Task, cid: str, key: str) -> str:
    tests = criterion_tests(task, cid)
    if key == "d":
        return diff_tests(task, tests)
    if key == "r":
        return rerun_tests(task, tests)
    return edit_test(task, tests, int(key))


def scroll_steps(page: int) -> dict[str, int]:
    return {"j": 1, "\033[B": 1, "\033OB": 1, "k": -1, "\033[A": -1, "\033OA": -1,
            " ": page, "\033[6~": page, "b": -page, "\033[5~": -page}


def review_criterion(task: Task, cid: str, style: Style) -> int:
    top, message = 0, ""
    lines: list[str] = []
    with cbreak() as saved:
        while True:
            size = shutil.get_terminal_size()
            if not lines:
                lines = render_criterion(task, cid, style, size.columns).splitlines()
            page = max(1, size.lines - 2)
            top = max(0, min(top, len(lines) - page))
            # ?7l: cut long lines instead of wrapping them, so the page height holds
            sys.stdout.write("\033[?7l\033[2J\033[H" + "\n".join(
                [*lines[top:top + page], "", style.paint(message, "yellow") if message
                 else style.paint(CRITERION_KEYS, "dim")]) + "\033[?7h")
            sys.stdout.flush()
            key, message = read_key(None), ""
            steps = scroll_steps(page)
            if key == "q":
                return 0
            if key in steps:
                top += steps[key]
            elif key in ("d", "r") or (len(key) == 1 and key in "123456789"):
                with cooked(saved):
                    try:
                        message = criterion_action(task, cid, key)
                    except SystemExit as err:  # show it and stay open
                        message = f"[{key}] failed: {err.code}"
                lines = []


# ---------- live dashboard (herdr pane) ----------

DASHBOARD_KEYS = "r run tests + gate · g gate · s send violations to the agent · q quit"


def criterion_rows(task: Task, layout: Layout, style: Style) -> list[str]:
    out = []
    for cid, how, desc in layout.criteria:
        state, color = criterion_state(task, cid, how)
        out.append(f"  {link_ids(task, layout, style, f'{cid:<6}')}"
                   f"{style.paint(f'{state:<14}', color)} {desc[:70]}")
    return out


def render_dashboard(root: pathlib.Path, task: Task | None, style: Style, height: int,
                     message: str) -> str:
    if task is None:
        return "\n".join([style.paint(f"logic-gate · {root}", "bold"), "",
                          "No frozen or released task here. Freeze one after spec approval:",
                          "  lg freeze <slug> --src <dir>", "",
                          style.paint("q quit", "dim")])
    layout, trace, stale = spec_layout(task), task.trace(), stale_files(task)
    state = "active" if task.active else "released: edits after release are not traced"
    out = [style.paint(f"logic-gate · {task.slug} · {state}", "bold"),
           style.paint(status_line(task), "cyan"), ""]
    if stale:
        shown = ", ".join(stale[:6]) + (" …" if len(stale) > 6 else "")
        out += [style.paint(f"Tests are stale: changed since the last run: {shown}", "yellow"),
                ""]
    out += [style.paint("── Criteria (now) ──", "bold"), *criterion_rows(task, layout, style)]
    gate = task.last_gate()
    if gate is not None and gate["exit"] != 0:
        lines = violation_lines((task.dir / "last_gate.txt").read_text())
        out += ["", style.paint(f"── Violations (gate {gate['at']}) ──", "bold")]
        out += [style.paint(link_ids(task, layout, style, f"  {v}"), "red") for v in lines]
    room = max(3, height - len(out) - 5)
    tail = list(enumerate(trace, 1))[-room:]
    out += ["", style.paint(f"── Trace (last {len(tail)} of {len(trace)}) ──", "bold")]
    out += trace_lines(layout, style, tail)
    out += ["", style.paint(DASHBOARD_KEYS, "dim")]
    if message:
        out.append(style.paint(message, "yellow"))
    return "\n".join(out)


def dashboard_state(root: pathlib.Path, slug: str | None) -> tuple[object, ...]:
    """Changes whenever anything the dashboard shows may have changed."""
    task = locate(root, slug)
    if task is None:
        return (None,)
    files = [task.dir / "trace.jsonl", task.dir / "last_gate.json",
             root / "build" / "test_results.json", root / str(task.config()["spec"])]
    stamps = tuple(f.stat().st_mtime_ns if f.exists() else 0 for f in files)
    return (task.slug, task.active, stamps, gitstate.worktree_tree(root))


@contextlib.contextmanager
def cbreak() -> Iterator[list[Any]]:
    """Single keypresses without Enter, cursor hidden; restored on exit.

    Yields the terminal's earlier settings, for cooked().
    """
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    tty.setcbreak(fd)
    sys.stdout.write("\033[?25l")
    try:
        yield saved
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write("\033[?25h\n")


@contextlib.contextmanager
def cooked(saved: list[Any]) -> Iterator[None]:
    """Inside cbreak(): lend the terminal, as it was, to a child program."""
    fd = sys.stdin.fileno()
    termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    sys.stdout.write("\033[2J\033[H\033[?25h")
    sys.stdout.flush()
    try:
        yield
    finally:
        tty.setcbreak(fd)
        sys.stdout.write("\033[?25l")


def read_key(timeout: float | None) -> str:
    """One keypress (an arrow key is one escape sequence); "" on timeout, "q" at end of input."""
    fd = sys.stdin.fileno()
    ready, _, _ = select.select([fd], [], [], timeout)
    if not ready:
        return ""
    return os.read(fd, 16).decode(errors="replace") or "q"


def check(task: Task, tests: bool) -> str:
    """Run (tests and) the gate in the dashboard; the outcome as one line."""
    sys.stdout.write("\033[2J\033[H")
    if tests:
        run_tests(task, log=None)
    summary, _ = run_gate(task)
    report_badge(task, status_line(task))
    return "gate PASS" if summary["exit"] == 0 else f"gate FAIL ({summary['violations']})"


def watch(root: pathlib.Path, slug: str | None, style: Style, run_now: bool) -> int:
    actions: dict[str, Callable[[Task], str]] = {
        "r": lambda t: check(t, tests=True), "g": lambda t: check(t, tests=False),
        "s": send_violations}
    seen: tuple[object, ...] | None = None
    message, key = "", "r" if run_now else ""
    with cbreak():
        while key != "q":
            task = locate(root, slug)
            if key in actions and task is not None:
                try:
                    message = f"[{key}] {actions[key](task)}"
                except SystemExit as err:  # show it and keep watching
                    message = f"[{key}] failed: {err.code}"
                seen = None
            state = dashboard_state(root, slug)
            if state != seen:
                height = shutil.get_terminal_size().lines
                sys.stdout.write("\033[2J\033[H" + render_dashboard(root, task, style, height,
                                                                    message))
                sys.stdout.flush()
                seen = state
            key = read_key(WATCH_POLL_S)
    return 0


# ---------- sending violations to the agent ----------

FIX_PROMPT = """logic-gate FAIL for task '{slug}' ({n} violations):
{violations}

Fix the code or the tests so these violations go away. Never edit verify/spec.pl, \
verify/rules.pl, verify/facts.pl or anything under .git/logic-gate/: the spec is approved and \
frozen. If a criterion itself looks wrong, stop and tell me which one and why. When done, run \
only the criterion tests (pytest -m criterion <test dirs>), then lg gate."""


def send_violations(task: Task) -> str:
    """Re-gate (no test run) and send the violations to the task's agent pane."""
    pane = badge_pane(task)
    if pane is None:
        raise SystemExit(f"no agent pane is linked to '{task.slug}' yet: the first herdr agent "
                         "pane to act after the freeze is linked")
    summary, report = run_gate(task)
    report_badge(task, status_line(task))
    if summary["exit"] == 0:
        return "gate PASS: nothing to send"
    lines = violation_lines(report)
    text = FIX_PROMPT.format(slug=task.slug, n=len(lines), violations="\n".join(lines))
    if herdr("agent", "prompt", pane, text) is None:
        raise SystemExit("not inside herdr ($HERDR_BIN_PATH unset): cannot prompt the agent")
    return f"sent {len(lines)} violations to {pane}"


# ---------- commands ----------

def cmd_show(args: argparse.Namespace) -> int:
    print(render_show(find_task(args.cwd, args.slug), style_for(args.color)))
    return 0


def cmd_criterion(args: argparse.Namespace) -> int:
    if not args.target:
        raise SystemExit("usage: lg criterion <id>")
    task, style = find_task(args.cwd, args.slug), style_for(args.color)
    if sys.stdin.isatty() and sys.stdout.isatty() and not args.once:
        return review_criterion(task, args.target, style)
    print(render_criterion(task, args.target, style, shutil.get_terminal_size().columns))
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    root = gitstate.repo_root(args.cwd)
    style = style_for(args.color)
    if args.once:
        print(render_dashboard(root, locate(root, args.slug), style, 40, ""))
        return 0
    return watch(root, args.slug, style, run_now=os.environ.get("LG_WATCH_RUN") == "1")


def cmd_gate(args: argparse.Namespace) -> int:
    task = find_task(args.cwd, args.slug)
    if args.run_tests:
        run_tests(task, log=None)
    summary, report = run_gate(task)
    report_badge(task, status_line(task))
    print(status_line(task) if args.quiet else report.rstrip("\n"))
    return int(summary["exit"])


def cmd_status(args: argparse.Namespace) -> int:
    print(status_line(find_task(args.cwd, args.slug)))
    return 0


def cmd_release(args: argparse.Namespace) -> int:
    task = find_task(args.cwd, args.slug)
    freeze.release(task.root, task.slug)
    report_badge(task, None)
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    root = gitstate.repo_root(args.cwd)
    print(f"installed into {root} (ignored via {install.install(root)})")
    return 0


def cmd_freeze(args: argparse.Namespace) -> int:
    if not args.target or not args.src:
        raise SystemExit("usage: lg freeze <slug> --src <dir> [--src <dir>] [--test-cmd CMD]")
    freeze.freeze(gitstate.repo_root(args.cwd), args.target, args.spec, args.src,
                  shlex.split(args.test_cmd))
    return 0


def cmd_hook(args: argparse.Namespace) -> int:
    recorded = trace_hook.handle(json.load(sys.stdin))
    print("{}")  # agy parses hook stdout as JSON; Claude Code accepts an empty object
    pane = os.environ.get("HERDR_PANE_ID")
    if recorded is None or pane is None or "HERDR_BIN_PATH" not in os.environ:
        return 0
    task = Task(*recorded)
    claim = task.dir / "herdr_pane"
    if not claim.exists():  # first agent pane to act after freeze owns the badge
        claim.write_text(pane + "\n")
    if badge_pane(task) == pane:
        report_badge(task, status_line(task))
    return 0


def cmd_herdr_event(args: argparse.Namespace) -> int:
    with toast_on_error("logic-gate: idle gate failed"):
        return herdr_event()


def herdr_event() -> int:
    data = json.loads(os.environ["HERDR_PLUGIN_EVENT_JSON"])["data"]
    if str(data.get("type", "")).replace(".", "_") != "pane_agent_status_changed" \
            or data.get("agent_status") not in IDLE_STATES:
        return 0
    reply = herdr("pane", "get", str(data["pane_id"]))
    if reply is None:
        raise SystemExit("herdr-event runs from the herdr plugin, which sets $HERDR_BIN_PATH")
    pane = json.loads(reply)["result"]["pane"]
    task = active_task(pathlib.Path(pane["foreground_cwd"] or pane["cwd"]))
    if task is None or badge_pane(task) != data["pane_id"]:
        return 0  # gate only when the agent doing the task (the badge owner) goes idle
    trace, gate = task.trace(), task.last_gate()
    if not any(s["tool"] == "run_tests" for s in trace):
        return 0  # no test run yet: nothing to gate
    if gate is not None and gate["trace_len"] == len(trace):
        return 0  # nothing happened since the last verdict
    summary, report = run_gate(task)
    report_badge(task, status_line(task))
    if summary["exit"] != 0:
        notify(f"logic-gate: {task.slug} FAIL {summary['violations']}",
               "\n".join(violation_lines(report)), "request")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    with toast_on_error("logic-gate: gated approve failed"):
        return approve(args.cwd)


def approve(cwd: pathlib.Path) -> int:
    task = active_task(cwd)
    if task is None:
        notify("logic-gate: no frozen task", f"approving {cwd} without a gate", "none")
        herdr("plugin", "action", "invoke", APPROVE_ACTION)
        return 0
    notify(f"logic-gate: {task.slug}", "running the criterion tests, then the gate", "none")
    run_tests(task, log=task.dir / "last_tests.txt")
    summary, report = run_gate(task)
    report_badge(task, status_line(task))
    if summary["exit"] != 0:
        notify(f"logic-gate: {task.slug} FAIL {summary['violations']}, not approved",
               "\n".join(violation_lines(report)), "request")
        return 1
    herdr("plugin", "action", "invoke", APPROVE_ACTION)
    return 0


# ---------- herdr plugin actions ----------

def plugin_context() -> dict[str, Any]:
    raw = os.environ.get("HERDR_PLUGIN_CONTEXT_JSON")
    if raw is None:
        raise SystemExit("herdr-action runs from the herdr plugin, which sets "
                         "$HERDR_PLUGIN_CONTEXT_JSON")
    return json.loads(raw)


def context_cwd(ctx: dict[str, Any]) -> pathlib.Path:
    """The focused pane's cwd, else the workspace's (the same order hunk's plugin uses)."""
    cwd = ctx.get("focused_pane_cwd") or ctx.get("workspace_cwd")
    if not cwd:
        raise SystemExit(f"no focused_pane_cwd or workspace_cwd in the plugin context "
                         f"(keys: {', '.join(sorted(ctx))})")
    return pathlib.Path(cwd)


def open_pane(entry: str, placement: str, ctx: dict[str, Any], env: dict[str, str]) -> None:
    # herdr: "overlay and popup plugin panes target the active pane"
    target = ["--target-pane", ctx["focused_pane_id"]] \
        if placement == "split" and ctx.get("focused_pane_id") else []
    direction = ["--direction", "right"] if placement == "split" else []
    herdr("plugin", "pane", "open", "--plugin", PLUGIN_ID, "--entrypoint", entry,
          "--placement", placement, *direction, *target, "--cwd", env["LG_CWD"],
          *[arg for k, v in env.items() for arg in ("--env", f"{k}={v}")], "--focus")


def action_dashboard(ctx: dict[str, Any], run_now: bool) -> None:
    root = gitstate.repo_root(context_cwd(ctx))
    env = {"LG_CWD": str(root), **({"LG_WATCH_RUN": "1"} if run_now else {})}
    open_pane("dashboard", "split", ctx, env)


def action_send(ctx: dict[str, Any]) -> None:
    task = find_task(context_cwd(ctx), None)
    notify(f"logic-gate: {task.slug}", send_violations(task), "none")


def action_open_criterion(ctx: dict[str, Any]) -> None:
    url = ctx.get("clicked_url") or os.environ.get("HERDR_PLUGIN_CLICKED_URL")
    if not url or not url.startswith(LINK_SCHEME + "criterion/"):
        raise SystemExit(f"not a logic-gate criterion link: {url!r}")
    parsed = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parsed.query))
    cid = urllib.parse.unquote(parsed.path.lstrip("/"))
    if {"root", "slug"} - query.keys() or not cid:
        raise SystemExit(f"criterion link lacks an id, root or slug: {url}")
    open_pane("criterion", "overlay", ctx,
              {"LG_CWD": query["root"], "LG_SLUG": query["slug"], "LG_CRITERION": cid})


ACTIONS: dict[str, Callable[[dict[str, Any]], None]] = {
    "dashboard": lambda ctx: action_dashboard(ctx, run_now=False),
    "check": lambda ctx: action_dashboard(ctx, run_now=True),
    "send-violations": action_send,
    "open-criterion": action_open_criterion,
}


def cmd_herdr_action(args: argparse.Namespace) -> int:
    if args.target not in ACTIONS:
        raise SystemExit(f"usage: lg herdr-action {{{','.join(ACTIONS)}}}")
    with toast_on_error(f"logic-gate: {args.target} failed"):
        ACTIONS[args.target](plugin_context())
    return 0


def directory(value: str) -> pathlib.Path:
    """--cwd: an existing directory; an empty value (unset $HERDR_ACTIVE_PANE_CWD) is an error."""
    if not value or not pathlib.Path(value).is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {value!r}")
    return pathlib.Path(value)


COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "install": cmd_install, "freeze": cmd_freeze, "release": cmd_release,
    "show": cmd_show, "gate": cmd_gate, "status": cmd_status, "watch": cmd_watch,
    "criterion": cmd_criterion, "approve": cmd_approve, "hook": cmd_hook,
    "herdr-event": cmd_herdr_event, "herdr-action": cmd_herdr_action}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("target", nargs="?",
                    help="freeze: the slug; criterion: the id; herdr-action: the action")
    ap.add_argument("--cwd", type=directory, default=pathlib.Path.cwd())
    ap.add_argument("--slug")
    ap.add_argument("--color", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--quiet", action="store_true", help="gate: print only the status line")
    ap.add_argument("--once", action="store_true", help="watch, criterion: print once and exit")
    ap.add_argument("--run-tests", action="store_true",
                    help="gate: run task.json's test_cmd on the spec's test dirs first")
    ap.add_argument("--src", action="append", default=[],
                    help="freeze: source dir(s) the extractor scans")
    ap.add_argument("--spec", type=pathlib.Path, default=pathlib.Path("verify/spec.pl"),
                    help="freeze: the approved spec; default: verify/spec.pl")
    ap.add_argument("--test-cmd", default=freeze.DEFAULT_TEST_CMD,
                    help=f"freeze: runs the criterion tests; default: {freeze.DEFAULT_TEST_CMD!r}")
    args = ap.parse_args()
    return COMMANDS[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
