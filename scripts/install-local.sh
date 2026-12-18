#!/usr/bin/env bash
# Kept for existing callers: the same as `lg install <path-in-repo>`.
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 <path-in-repo>" >&2; exit 2; }
exec "$(dirname "$(readlink -f "$0")")/lg" install --cwd "$1"
