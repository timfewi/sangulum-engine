#!/usr/bin/env bash
# Formats the files of this repository with the pinned tools. With --check it only reports what would change.
# Blood has no formatter yet, so EditorConfig checks its indentation and fixes line endings and trailing spaces.
set -euo pipefail

unset CDPATH
cd -P "$(dirname "${BASH_SOURCE[0]}")/.."

case "$#:${1-}" in
0:)
  nix=() shell=(-w) just=() markup=(--write) blood=(-fix)
  ;;
1:--check)
  nix=(--check) shell=(-d) just=(--check) markup=() blood=()
  ;;
*)
  echo "usage: tools/format.sh [--check]" >&2
  exit 2
  ;;
esac

# Prints the files that match $1, also new ones, but neither ignored nor vendored ones. Case matters. A type keeps the
# ignore rules, which a positive glob would override. That nothing matches (status 1) is no error.
files() {
  local status=0
  rg --no-config --files --hidden --no-require-git --null --type-add "chosen:$1" --type chosen \
    --glob '!/.agents/skills/blood/' --glob '!.git' . || status=$?
  ((status <= 1))
}

files '*.nix' | xargs -0 -r nixfmt "${nix[@]}"
files '*.{sh,bash}' | xargs -0 -r shfmt "${shell[@]}"
files '{Justfile,justfile,.justfile,*.just}' | xargs -0 -r -n 1 just --unstable --fmt "${just[@]}" --justfile
files '*.{json,jsonc,md,yml,yaml}' | xargs -0 -r biome format "${markup[@]}"
files '*.blood' | xargs -0 -r editorconfig-checker "${blood[@]}"
