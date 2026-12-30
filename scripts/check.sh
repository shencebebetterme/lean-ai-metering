#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
if (( $# > 1 )) || [[ $# == 1 && $1 != "--live" ]]; then
    echo 'Usage: scripts/check.sh [--live]' >&2
    exit 2
fi
export LEAN_NUM_THREADS="${LEAN_NUM_THREADS:-4}"
lake --wfail build
lake env leanchecker --verbose AIMetering.Model AIMetering
lake env lean --trust=0 -DwarningAsError=true tests/Audit.lean
"${PYTHON:-python3}" -S tests/test_offline.py
if [[ ${1:-} == "--live" ]]; then
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    "${PYTHON:-.venv/bin/python}" scripts/capture.py "$work/data" --sources "$work/source"
    for name in baseline good alternate bad pending; do
        cmp "$work/data/$name.json" "examples/$name.json"
        python3 -S scripts/export.py "$work/source/$name" "$work/$name.json"
        cmp "$work/$name.json" "examples/$name.json"
    done
    for name in good bad reopened; do
        diff -r "examples/source/$name" "$work/source/$name"
    done
    echo "Matched all five live windows and all three exported source sets."
fi
