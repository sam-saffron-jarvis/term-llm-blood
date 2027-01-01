#!/bin/sh
# Optional low-level transports for subscription, SDK and companion integrations.
# Build against a clean snapshot rather than a user's working tree.
set -eu
cd "$(dirname "$0")/.."
repo=${1:?pass local Go term-llm repository}
rev=721c9686607bf9bb97703061be88c7a424c90db4
sdk=$(mktemp -d)
trap 'rm -rf "$sdk"' EXIT
git -C "$repo" archive "$rev" go.mod go.sum internal | tar -x -C "$sdk"
cp -r provider-sdk "$sdk/bloodprovider"
out=$PWD/term-llm-provider-sdk
(cd "$sdk" && GOWORK=off go build -p 4 -mod=readonly -trimpath -ldflags='-s -w' -o "$out" ./bloodprovider)
