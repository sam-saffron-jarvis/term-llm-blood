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
case "${1:-build}" in
    build) run build --opt "${OPT:-2}" -o "$root/term-llm" ;;
    test) run check; run test --engine native ;;
    *) echo "usage: scripts/build.sh [build|test]" >&2; exit 2 ;;
esac
