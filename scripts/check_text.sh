#!/usr/bin/env bash
# check_text.sh — wrapper around scripts/check_golden.py for text-processing work.
#
# Always runs the FULL pipeline (no --skip-pipeline), because paragraph_filter
# changes regenerate the *_paragraphs.csv inputs that the rest of the regression
# depends on. Skipping the pipeline would silently use the previous run's CSVs
# and report "no change" — defeating the test.
#
# Usage:
#   scripts/check_text.sh                # all 8 sheets
#   scripts/check_text.sh 11_sheet_4     # one sheet
#
# Cost: ~$0.05 in Google Vision calls per full run, ~3-5 minutes wall time.
# Run after each paragraph-filter rule change before declaring the rule ready
# to merge forward.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKTREE_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$WORKTREE_ROOT"
echo "===================================================================="
echo "check_text.sh — running full regression with current paragraph filter"
echo "  worktree:   $WORKTREE_ROOT"
echo "  branch:     $(git branch --show-current)"
echo "  golden tip: $(git log --oneline -1)"
echo "===================================================================="
echo

# Forward all args to check_golden.py (sheet ids, etc.); don't allow
# --skip-pipeline since it would defeat the purpose for text-rule work.
for arg in "$@"; do
    if [[ "$arg" == "--skip-pipeline" ]]; then
        echo "ERROR: --skip-pipeline disabled in check_text.sh — paragraph"
        echo "       filter changes need fresh OCR + filter to take effect."
        echo "       If you really want to skip the pipeline, call"
        echo "       scripts/check_golden.py directly."
        exit 2
    fi
done

exec python3 scripts/check_golden.py "$@"
