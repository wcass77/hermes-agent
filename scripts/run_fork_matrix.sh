#!/usr/bin/env bash
# Run the fork test matrix defined in fork-test-matrix.txt (see FORK-UPGRADES.md §3).
#
# Usage:
#   scripts/run_fork_matrix.sh [run_tests.sh options]   # e.g. -j 3 --file-retries 0
#   scripts/run_fork_matrix.sh --list [files|nodes|adapted|upstream-pass]
#
# The matrix has three sections:
#   [files]          fork-owned test files, run whole
#   [nodes]          fork-added or fork-changed tests inside upstream test files,
#                    run by node id (run_tests.sh turns them into file + -k)
#   [adapted]        upstream tests the fork changed only for reliability; not
#                    run here, they run with their file in the upstream pass
#   [upstream-pass]  upstream test files the fork matrix does not run; the
#                    upstream regression pass must include them
# Both runnable sections go through scripts/run_tests.sh, so its per-file
# isolation, temporary-directory handling and interpreter checks still apply.
# Exit status is non-zero if either section fails or a listed path is missing.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
MATRIX="${FORK_MATRIX:-$ROOT/fork-test-matrix.txt}"

section() {
  awk -v want="[$1]" '/^\[/ { on = ($1 == want); next } on && NF && $1 !~ /^#/ { print $1 }' "$MATRIX"
}

if [ "${1:-}" = "--list" ]; then
  section "${2:-files}"
  exit 0
fi

missing=0
while read -r entry; do
  [ -f "$ROOT/${entry%%::*}" ] || { echo "missing: $entry" >&2; missing=1; }
done < <(section files; section nodes; section adapted; section upstream-pass)
[ "$missing" = 0 ] || exit 2

list="$(mktemp)"
trap 'rm -f "$list"' EXIT
section files > "$list"
mapfile -t nodes < <(section nodes)

rc=0
echo "▶ fork matrix [files]: $(wc -l < "$list") files"
bash "$ROOT/scripts/run_tests.sh" --files-from "$list" "$@" || rc=$?
if [ "${#nodes[@]}" -gt 0 ]; then
  echo "▶ fork matrix [nodes]: ${#nodes[@]} tests in upstream files"
  bash "$ROOT/scripts/run_tests.sh" "${nodes[@]}" "$@" || rc=$?
fi
exit "$rc"
