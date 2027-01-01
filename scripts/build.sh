#!/bin/sh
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
cd src
run() { "$sdk" --db "$cache/db" --frozen "$@"; }
run check
run test --engine native
run build --opt "${OPT:-2}" -o "$root/term-llm"
