#!/bin/sh
set -eu
python -m companion_harness.graph_storage
set -- --mode "$PAIRED_MODE" --case "$PAIRED_CASE" --project "$PAIRED_PROJECT" --output /logs/artifacts/episode
if [ -n "$PAIRED_BUDGET" ]; then set -- "$@" --budget "$PAIRED_BUDGET"; fi
if [ "$PAIRED_SMOKE" = 1 ]; then
    test -n "$FALLBACK_API_KEY"
    set -- "$@" --smoke
fi
exec python -m learning_eval.paired_trial "$@"
