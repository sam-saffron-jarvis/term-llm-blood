#!/bin/sh
# Layout check, native tests, every CLI test, then Go comparisons when GO_TERM_LLM is set.
set -eu
cd "$(dirname "$0")/.."
root=$(pwd -P)
python3 -B scripts/check_layout.py
./scripts/build.sh test
python3 -B scripts/test.py
if [ -n "${GO_TERM_LLM:-}" ]; then
  export PYTHONPATH="$root/tests/support:$root/tests/parity"
  python3 -B tests/parity/compare_config.py "$GO_TERM_LLM" "$root/term-llm"
  python3 -B tests/parity/compare_exec.py "$root/term-llm" --go-bin "$GO_TERM_LLM"
  python3 -B tests/parity/ask_parity.py --go-bin "$GO_TERM_LLM" --blood-bin "$root/term-llm"
fi
