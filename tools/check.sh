#!/usr/bin/env bash
# Checks formatting and the changelog, lints and runs the unit tests, for `just check`, the pre-commit hook and CI.
set -euo pipefail

unset CDPATH
cd -P "$(dirname "${BASH_SOURCE[0]}")/.."

echo "== format"
tools/format.sh --check
python3 -B tools/test_format.py

echo "== changelog"
grep -Fxq '## Unreleased' CHANGELOG.md || {
  echo 'error: CHANGELOG.md needs a "## Unreleased" heading' >&2
  exit 1
}
size=$(wc -c <CHANGELOG.md)
if ((size > 8192)); then
  echo "error: CHANGELOG.md has $size of at most 8192 bytes, see CONTRIBUTING.md#changelog" >&2
  exit 1
fi

echo "== nix"
statix check .
deadnix --fail .

echo "== sources"
blood --frozen check
blood --frozen lint

echo "== tests"
blood --frozen test
echo "ok"
