#!/bin/sh
# build.sh        build ./term-llm
# build.sh test   type-check everything and run the native Blood tests
set -eu
cd "$(dirname "$0")/.."
root=$(pwd -P)
sdk=${BLOOD:-blood}
case "$sdk" in */*) sdk=$(realpath "$sdk");; esac
# A store belongs to the compiler version that wrote it.
version=$("$sdk" --version | cut -d' ' -f2)
cache=${ASK_BUILD_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/blood-term-cli/$version}
mkdir -p "$cache/tmp"
export TMPDIR="$cache/tmp" BLOOD_DAEMON=0
# Blood 0.0.30 can mistake QuickJS comments for a suppressed -Wdate-time
# warning. A stable epoch lets it cache the unchanged C object.
export SOURCE_DATE_EPOCH="${SOURCE_DATE_EPOCH-0}"
cd src
run() { "$sdk" --db "$cache/db" --frozen "$@"; }

# Blood is silent until it finishes, so show the elapsed time while it works.
# Ending each tick with \r lets Blood's own output overwrite the line.
build() {
    opt=${OPT:-2}
    start=$(date +%s)
    ticker=
    echo "Building term-llm (blood $version, -O$opt)" >&2
    if [ -t 2 ]; then
        trap 'stop_ticker' EXIT
        trap 'exit 130' INT
        trap 'exit 143' TERM
        while sleep 1 && kill -0 $$ 2>/dev/null; do
            printf '\r\033[K  %ss elapsed\r' "$(($(date +%s) - start))" >&2
        done &
        ticker=$!
    fi
    status=0
    run build --opt "$opt" -o "$root/term-llm" || status=$?
    stop_ticker
    elapsed=$(($(date +%s) - start))
    if [ "$status" -ne 0 ]; then
        echo "Build failed after ${elapsed}s" >&2
        exit "$status"
    fi
    echo "Build finished in ${elapsed}s" >&2
}

stop_ticker() {
    [ -n "$ticker" ] || return 0
    kill "$ticker" 2>/dev/null || true
    wait "$ticker" 2>/dev/null || true
    ticker=
    printf '\r\033[K' >&2
}

case "${1:-build}" in
    build) build ;;
    test) run check; run test --engine native ;;
    *) echo "usage: scripts/build.sh [build|test]" >&2; exit 2 ;;
esac
