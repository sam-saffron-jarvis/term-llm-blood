# Renderer checks

The product never links Go. This directory contains test-only adapters. `compare.py` first builds a temporary shared library with the same vendored cmark source and uses the reference HTML output on the official spec examples. The raw HTML option is confined to this test; never render this output in a browser. Then it makes a private copy of the Blood package, swaps its entry point for a batch driver and compares actual `app.ask.markdown` output with the Go renderer at 80 columns. The text comparison removes SGR, trailing ASCII spaces and outer empty lines. It does not assert ANSI equivalence. The test does not write to the installed executable.

Use a local copy of https://spec.commonmark.org/0.31.2/spec.json (John MacFarlane, CommonMark 0.31.2, CC BY-SA 4.0). In a disposable checkout of term-llm at 721c9686 containing this CLI, from blood-port/cli:

```sh
work=$(mktemp -d)
# Put the oracle within the Go module for the internal package rule.
cp tests/render/oracle.go.txt tests/render/oracle_tmp.go
go build -o "$work/go-render" tests/render/oracle_tmp.go
rm tests/render/oracle_tmp.go
BLOOD=/absolute/path/to/blood python3 -B tests/render/compare.py \
  --spec /path/to/spec.json --go "$work/go-render" \
  --output "$work/compared.json" --scratch "$work/driver"
# For the following two, run in the scratch dir (they write .colors diagnostics).
scripts=$PWD/tests/render
(cd "$work" && python3 -B "$scripts/measure.py" ./driver/render && python3 -B "$scripts/samples.py" ./driver/render)
```

Use a fresh scratch directory, not an existing source tree. `measure.py` uses the original Go palette and the named scenes in cases.py and prints matching vs total non-space glyph style counts on text-matched inputs. `samples.py` uses 250 deterministic combinations of Unicode, spaces, punctuation and partial syntax per lexer to flag source loss; this is a preservation test after tab normalization and trimming right padding, not a grammar test. `verify.sh` independently exercises the CLI through a PTY using a synthetic HTTP server. The offline viewer shows final xterm.js screenshots and the separately captured live Qwen run.
