#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# run_lint.sh — Lint all OpenAPI specs in /specs with Spectral and export CSV
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SPECS_DIR="${SCRIPT_DIR}/specs"
RULESET="${SCRIPT_DIR}/.spectral.yaml"
OUTPUT_CSV="${SCRIPT_DIR}/lint_results.csv"
TMP_JSON=$(mktemp /tmp/spectral_lint_XXXXXX.json)

# Cleanup temp file on exit
trap 'rm -f "$TMP_JSON"' EXIT

# ── Pre-flight checks ───────────────────────────────────────────────────────
if ! command -v spectral &>/dev/null; then
  echo "ERROR: 'spectral' CLI not found. Install it with:"
  echo "  npm install -g @stoplight/spectral-cli"
  exit 1
fi

if ! command -v jq &>/dev/null; then
  echo "ERROR: 'jq' not found. Install it with:  brew install jq"
  exit 1
fi

if [ ! -d "$SPECS_DIR" ]; then
  echo "ERROR: Specs directory not found at $SPECS_DIR"
  exit 1
fi

if [ ! -f "$RULESET" ]; then
  echo "ERROR: Spectral ruleset not found at $RULESET"
  exit 1
fi

# ── Discover spec files ─────────────────────────────────────────────────────
SPEC_FILES=()
while IFS= read -r -d '' f; do
  SPEC_FILES+=("$f")
done < <(find "$SPECS_DIR" -maxdepth 1 -type f \( -name "*.yaml" -o -name "*.yml" -o -name "*.json" \) -print0 | sort -z)

if [ ${#SPEC_FILES[@]} -eq 0 ]; then
  echo "ERROR: No .yaml, .yml, or .json files found in $SPECS_DIR"
  exit 1
fi

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║          Agentic Readiness — Spectral Lint Runner           ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  Ruleset : .spectral.yaml                                  ║"
echo "║  Specs   : ${#SPEC_FILES[@]} file(s) in specs/                          ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# ── Write CSV header ────────────────────────────────────────────────────────
echo '"file","line","column","severity","rule","message","path"' > "$OUTPUT_CSV"

TOTAL_ERRORS=0
TOTAL_WARNINGS=0
TOTAL_INFOS=0
TOTAL_HINTS=0

# Map Spectral severity codes (0=error, 1=warn, 2=info, 3=hint)
severity_label() {
  case "$1" in
    0) echo "error"   ;;
    1) echo "warning" ;;
    2) echo "info"    ;;
    3) echo "hint"    ;;
    *) echo "unknown" ;;
  esac
}

# ── Lint each file ──────────────────────────────────────────────────────────
for spec in "${SPEC_FILES[@]}"; do
  BASENAME=$(basename "$spec")
  echo "🔍  Linting: $BASENAME"

  # Run Spectral; capture JSON output. Spectral exits non-zero when issues found,
  # so we temporarily allow that.
  set +e
  spectral lint "$spec" \
    --ruleset "$RULESET" \
    --format json \
    --quiet \
    > "$TMP_JSON" 2>/dev/null
  LINT_EXIT=$?
  set -e

  # If the file produced no output at all (empty or exit 0 with no issues)
  if [ ! -s "$TMP_JSON" ]; then
    echo "   ✅  No issues found."
    echo ""
    continue
  fi

  # Count issues by severity for this file
  FILE_ERRORS=$(jq '[.[] | select(.severity == 0)] | length' "$TMP_JSON")
  FILE_WARNINGS=$(jq '[.[] | select(.severity == 1)] | length' "$TMP_JSON")
  FILE_INFOS=$(jq '[.[] | select(.severity == 2)] | length' "$TMP_JSON")
  FILE_HINTS=$(jq '[.[] | select(.severity == 3)] | length' "$TMP_JSON")

  TOTAL_ERRORS=$((TOTAL_ERRORS + FILE_ERRORS))
  TOTAL_WARNINGS=$((TOTAL_WARNINGS + FILE_WARNINGS))
  TOTAL_INFOS=$((TOTAL_INFOS + FILE_INFOS))
  TOTAL_HINTS=$((TOTAL_HINTS + FILE_HINTS))

  echo "   ❌ Errors: $FILE_ERRORS  |  ⚠️  Warnings: $FILE_WARNINGS  |  ℹ️  Info: $FILE_INFOS  |  💡 Hints: $FILE_HINTS"

  # Append results to CSV — escape double quotes in message field
  jq -r --arg file "$BASENAME" '
    .[] |
    [
      $file,
      (.range.start.line + 1 | tostring),
      (.range.start.character + 1 | tostring),
      (if .severity == 0 then "error"
       elif .severity == 1 then "warning"
       elif .severity == 2 then "info"
       elif .severity == 3 then "hint"
       else "unknown" end),
      .code,
      (.message | gsub("\""; "\"\"") ),
      (.path | join("."))
    ] | "\"" + join("\",\"") + "\""
  ' "$TMP_JSON" >> "$OUTPUT_CSV"

  echo ""
done

# ── Summary ─────────────────────────────────────────────────────────────────
TOTAL=$((TOTAL_ERRORS + TOTAL_WARNINGS + TOTAL_INFOS + TOTAL_HINTS))

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║                      LINT SUMMARY                          ║"
echo "╠══════════════════════════════════════════════════════════════╣"
printf "║  %-56s  ║\n" "Total issues:  $TOTAL"
printf "║  %-56s  ║\n" "  ❌ Errors:   $TOTAL_ERRORS"
printf "║  %-56s  ║\n" "  ⚠️  Warnings: $TOTAL_WARNINGS"
printf "║  %-56s  ║\n" "  ℹ️  Info:     $TOTAL_INFOS"
printf "║  %-56s  ║\n" "  💡 Hints:    $TOTAL_HINTS"
echo "╠══════════════════════════════════════════════════════════════╣"
printf "║  %-56s  ║\n" "Results saved to: lint_results.csv"
echo "╚══════════════════════════════════════════════════════════════╝"

FAIL_ON_ERROR="${FAIL_ON_ERROR:-false}"
if [ "$FAIL_ON_ERROR" = "true" ] && [ "$TOTAL_ERRORS" -gt 0 ]; then
  echo "⛔ FAIL_ON_ERROR is set and $TOTAL_ERRORS error(s) found. Exiting with code 1."
  exit 1
fi

