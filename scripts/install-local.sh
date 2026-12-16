#!/usr/bin/env bash
# Install logic-gate into a repo for local use only: nothing is committed or pushed.
#   scripts/install-local.sh <path-in-repo>
# Copies core/ into <repo>/verify/ and conftest.py into the repo root, and lists both
# in the clone's own .git/info/exclude (not the shared .gitignore). Re-run it to
# update the copies after changing core/.
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 <path-in-repo>" >&2; exit 2; }
CORE=$(cd "$(dirname "$0")/../core" && pwd)
ROOT=$(git -C "$1" rev-parse --show-toplevel)
cd "$ROOT"

for tracked in conftest.py verify; do
  if [ -n "$(git ls-files -- "$tracked")" ]; then
    echo "error: $ROOT/$tracked is tracked by git; local install would shadow it" >&2
    exit 1
  fi
done

EXCLUDE=$(git rev-parse --git-path info/exclude)
mkdir -p "$(dirname "$EXCLUDE")"
touch "$EXCLUDE"
for pattern in /verify/ /conftest.py /build/test_results.json; do
  grep -qxF "$pattern" "$EXCLUDE" || echo "$pattern" >> "$EXCLUDE"
done

mkdir -p verify
cp "$CORE"/{rules.pl,run.pl,extract_facts.py,gitstate.py,freeze.py} verify/
cp "$CORE/conftest.py" conftest.py

for f in verify/rules.pl conftest.py; do
  git check-ignore -q "$f" || { echo "error: $f is not ignored; check $EXCLUDE" >&2; exit 1; }
done
echo "installed into $ROOT (ignored via $EXCLUDE)"
