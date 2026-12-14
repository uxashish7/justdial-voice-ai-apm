#!/usr/bin/env bash
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

MODE="offline"
for arg in "$@"; do
  case "$arg" in
    --live)
      MODE="live"
      ;;
    --live-full)
      MODE="live-full"
      ;;
    -h|--help)
      cat <<'EOF'
Usage: bash scripts/run_all_tests.sh [--live | --live-full]

Modes:
  (default)     Run all offline (₹0) compile, unit, dry-run eval, JS syntax, and dist bundle checks.
  --live        Run all offline checks, then live multi-turn evals (evals.run_eval --multiturn-only).
  --live-full   Run all offline checks, then full live evals (--no-judge --live-ws --speech-bench --multiturn).
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

cleanup() {
  rm -rf "$ROOT_DIR/dist"
}
trap cleanup EXIT

RESULTS=()
PASS_COUNT=0
FAIL_COUNT=0

run_step() {
  local label="$1"
  shift
  local start_ts end_ts dur rc
  echo ""
  echo "======================================================================"
  echo "[RUN] $label"
  echo "======================================================================"
  start_ts="$(date +%s)"
  "$@"
  rc=$?
  end_ts="$(date +%s)"
  dur="$((end_ts - start_ts))s"
  if [ "$rc" -eq 0 ]; then
    PASS_COUNT=$((PASS_COUNT + 1))
    RESULTS+=("PASS | ${dur} | ${label}")
    echo "[PASS] $label (${dur})"
  else
    FAIL_COUNT=$((FAIL_COUNT + 1))
    RESULTS+=("FAIL | ${dur} | ${label} (exit ${rc})")
    echo "[FAIL] $label (${dur}, exit ${rc})"
  fi
}

check_js_syntax() {
  local f
  for f in playground/*.js justdial-voice-hub/assets/widget.js; do
    echo "  node --check $f"
    node --check "$f" || return 1
  done
  for f in justdial-voice-hub/assets/app.js justdial-voice-hub/assets/render.js justdial-voice-hub/assets/cart.js; do
    echo "  node --input-type=module --check < $f"
    node --input-type=module --check < "$f" || return 1
  done
}

check_dist_bundle() {
  rm -rf dist && cp -RL justdial-voice-hub dist || return 1
  local required=(
    "dist/index.html"
    "dist/playground/playground.html"
    "dist/playground/voice.html"
    "dist/playground/hotline.html"
    "dist/playground/rag.html"
  )
  local p
  for p in "${required[@]}"; do
    test -f "$p" || {
      echo "Missing bundled file: $p" >&2
      rm -rf dist
      return 1
    }
    echo "  verified $p"
  done
  rm -rf dist
}

run_step "Python compileall (app, evals, tests)" \
  backend/.venv/bin/python -m compileall -q backend/app backend/evals backend/tests

run_step "Backend unit tests (unittest)" \
  bash -c 'cd backend && .venv/bin/python -m unittest discover -s tests -v'

run_step "Single-turn eval suite (--dry-run)" \
  bash -c 'cd backend && .venv/bin/python -m evals.run_eval --dry-run'

run_step "Multi-turn state & recovery eval suite (--multiturn-only --dry-run)" \
  bash -c 'cd backend && .venv/bin/python -m evals.run_eval --multiturn-only --dry-run'

run_step "28-case product & service matrix (--dry-run)" \
  bash -c 'cd backend && .venv/bin/python -m evals.run_matrix --dry-run'

run_step "Frontend JS & ES module syntax checks" \
  check_js_syntax

run_step "Vercel static dist bundle verification" \
  check_dist_bundle

if [ "$MODE" = "live" ]; then
  run_step "Live multi-turn state & recovery eval (--multiturn-only)" \
    bash -c 'cd backend && .venv/bin/python -m evals.run_eval --multiturn-only'
elif [ "$MODE" = "live-full" ]; then
  run_step "Live full benchmark (--no-judge --live-ws --speech-bench --multiturn)" \
    bash -c 'cd backend && .venv/bin/python -m evals.run_eval --no-judge --live-ws --speech-bench --multiturn'
fi

echo ""
echo "======================================================================"
echo "TEST SUMMARY (mode: $MODE)"
echo "======================================================================"
for row in "${RESULTS[@]}"; do
  echo "  $row"
done
echo "----------------------------------------------------------------------"
echo "Total passed: $PASS_COUNT | Failed: $FAIL_COUNT"
echo "======================================================================"

[ "$FAIL_COUNT" -eq 0 ]
