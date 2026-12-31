#!/usr/bin/env bash
# Compiles the CLI and moves it to build/sangulum-engine in one step, so that a running client never sees half a program.
set -euo pipefail

unset CDPATH
cd -P "$(dirname "${BASH_SOURCE[0]}")/.."

mkdir -p build
stage=$(mktemp -d build/.stage.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT

blood --frozen build -o "$stage/sangulum-engine" "$@"
mv -Tf -- "$stage/sangulum-engine" build/sangulum-engine
