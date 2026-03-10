#!/usr/bin/env bash
set -e

echo "1. Run Linting..."
FAIL_ON_ERROR=true bash ./run_lint.sh

echo "2. Slice Specs..."
python slice_specs.py

echo "3. Validate Keys..."
python validate_keys.py

echo "4. Running MCP Agent (Dry Run)..."
python mcp_runner.py --workflow workflows.json --specs specs/sliced --trace traces/test_trace.jsonl --dry-run

echo "5. Grading Traces..."
mkdir -p reports
# Passing args even though script ignores them (flagged in report as bug)
python ax_grader.py --trace traces/test_trace.jsonl --out reports/test_report.pdf

echo "✓ End-to-end dry-run accomplished."
