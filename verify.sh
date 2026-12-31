#!/bin/sh
set -eu
cd "$(dirname "$0")"
root=$(pwd -P)
for test in tests/test_*.py; do
  printf '%s\n' "$test"
  python3 -B "$test" "$root/term-llm"
done
if [ -n "${GO_TERM_LLM:-}" ]; then
  python3 -B tests/compare_config.py "$GO_TERM_LLM" "$root/term-llm"
  python3 -B tests/compare_exec.py "$root/term-llm" --go-bin "$GO_TERM_LLM"
  python3 -B tests/go_parity.py --go-bin "$GO_TERM_LLM" --blood-bin "$root/term-llm"
fi
