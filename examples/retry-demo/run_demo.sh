#!/usr/bin/env bash
# Runs both scenarios end to end in throwaway git repos and checks the verdicts:
#   good -> gate exits 0      bad -> gate exits 1 (even though pytest passes)
# Requires: git, python3, pytest, swipl (SWI-Prolog).
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
CORE=$(cd "$HERE/../../src/logic_gate/core" && pwd)
command -v swipl >/dev/null || { echo "swipl not found: install SWI-Prolog"; exit 2; }

run_scenario() {
  local name=$1 expected=$2
  local tmp; tmp=$(mktemp -d)
  echo "=================== scenario: $name ==================="
  cp -r "$HERE/base/." "$tmp/"
  cp "$CORE/rules.pl" "$CORE/run.pl" "$CORE/extract_facts.py" "$CORE/gitstate.py" "$tmp/verify/"
  cp "$CORE/conftest.py" "$tmp/"
  printf 'build/\nverify/facts.pl\n__pycache__/\n.pytest_cache/\n' > "$tmp/.gitignore"
  (
    cd "$tmp" || exit 2
    git init -q && git add -A
    git -c user.email=demo@example.com -c user.name=demo commit -qm "base: approved spec"
    git tag base
    cp -r "$HERE/$name/." .                                   # the agent's changes
    echo "## pytest";  python3 -m pytest -q -p no:cacheprovider | tail -1
    echo "## extract"; python3 verify/extract_facts.py --trace "$HERE/traces/$name.jsonl" --base base || exit 2
    echo "## prolog";  swipl verify/run.pl
  )
  local code=$?
  rm -rf "$tmp"
  if [ "$code" -eq "$expected" ]; then
    echo ">> $name: gate exited $code as expected"; return 0
  else
    echo ">> $name: gate exited $code, expected $expected"; return 1
  fi
}

status=0
run_scenario good 0 || status=1
run_scenario bad 1  || status=1
exit $status
