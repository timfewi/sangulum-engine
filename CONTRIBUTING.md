# Contributing to Sangulum Engine

Start with the [local forks](README.md#local-forks) and the
[CLI reference](docs/cli-v1.md). Follow the [code of conduct](CODE_OF_CONDUCT.md).
Report suspected vulnerabilities [privately](SECURITY.md).

## Proposing a change

For a bug, include the exact commands, expected and actual output, exit code, backend
and tool versions. For a new operation, option or JSON field, open an issue first with
a concrete example and compatibility implications.

Keep pull requests focused. Write the engine and its unit tests in Blood. Add a
regression test, update the [CLI reference](docs/cli-v1.md) and explain any change to exit
codes, error codes or JSON fields. Keep generated files, private paths and
credentials out of commits.

## Source layout

Keep each `*_tests.blood` file beside the module it exercises.

- `src/main.blood` parses options, dispatches operations and prints the result.
- `src/help.blood` holds the help of every command.
- `src/contract.blood` defines names, requests and the JSON v1 responses.
- `src/execution/` runs commands, with the sandbox, replay, evidence and admission limits.
- `src/storage/` owns named objects, locks, Git snapshots, workspace comparisons and garbage collection.
- `src/builds/` shares builds, with their recipe, jobs and artifact cache.
- `src/vm/` speaks the guest protocol and drives Firecracker. `src/vm/kvm/` is the
  experimental direct monitor, whose C code is `native/kvm.c`.
- `guest/` assembles the boot bundle for both [VM backends](docs/firecracker.md#local-setup).
- `tests/` exercises the compiled CLI from Python and `fixtures/` holds the projects for it.
- `tools/` holds the scripts behind the [Justfile](Justfile) and the test of the formatter.

## Local checks

Use Linux (x86-64-v3 or Arm64 with dot product support) with Git and Nix with flakes enabled.
The development shell provides Blood at the version in `flake.nix`, and Clang and all other tools
from the Nixpkgs revision in `flake.lock`. This command checks formatting, the changelog, Nix files and Blood sources and runs the unit tests:

```sh
nix develop
just check
```

To let Git run it before every commit in your clone, use `git config core.hooksPath .githooks`.
Git then ignores the hooks in `.git/hooks` or in another path you had configured.

`just format` formats Nix, shell, Just, Markdown, YAML and JSON files. In Blood sources it only fixes line endings and trailing whitespace, and `just check` reports wrong indentation.

After changes to CLI behavior, build the program and exercise it with separate clients:

```sh
just build
just test-clients
```

The client tests clone the last commit of the checkout and use temporary state. The sandbox
tests need [unprivileged user namespaces](docs/cli-v1.md#sandbox). `just verify` runs all of this
and evaluates the flake for both Linux systems, as CI does.

Include the checks you ran and any missing prerequisites in the pull request.

### Sangulum Build

`BUILD.sangulum` describes the program for [Sangulum Build](https://github.com/timfewi/sangulum.build),
which builds it and runs the unit tests in private workspaces that hold only the declared files.
This is optional and replaces neither `just check` nor the client and VM tests, which it cannot
run. Run it inside `nix develop`. The command names the revision that the manifest was checked with:

```sh
nix run github:timfewi/sangulum.build/eb153a7c1d1a56ee31319c2f4da2b26d2f4a6820 -- verify sangulum-engine
```

`src/engine.files` names every source below `src/`, with `test` before files that contain tests.
After you add, move or remove a source, run the command with `plan` instead of `verify`. It fails
if a source is missing from the list or a listed file does not exist, and says which. The flake has
no input for Sangulum Build, because that project already pins the Engine.

## Virtual machines

CI has no VM tests. Run them on Linux x86-64 with read and write access to `/dev/kvm`
after changes in `src/vm/`, `native/` or `guest/`. All of them use the program from `just build`.

| Command                                                  | Needs the [boot bundle](docs/firecracker.md#local-setup) |
| -------------------------------------------------------- | -------------------------------------------------------- |
| `just test-kvm`                                          | No                                                       |
| `just test-kvm-boot`                                     | `kernel` and `initrd`                                    |
| `just test-kvm-disk`, `just test-kvm-restore`            | also `mkfs`                                              |
| `just test-kvm-backend`, with `--shared` or `--specific` | also `mkfs`                                              |
| `just test-firecracker`                                  | complete                                                 |

Set `SANGULUM_VM_DIR` to the bundle, outside the checkout and the engine state.

## Blood version

These places name the Blood version. Change them in one commit:

- the version and both archive hashes in [flake.nix](flake.nix) and the
  [release workflow](.github/workflows/release.yml)
- the manifests of the [engine](package.blood) and the [fixture](fixtures/hello/package.blood)
- the shared [build recipe](src/builds/recipe.blood) and its [tests](src/builds/recipe_tests.blood)
- [README.md](README.md)
- the vendored [Blood skill](.agents/skills/blood/SKILL.md) with its license

Run `blood pkg lock` after a change of dependencies.

## Changelog

Summarize user-visible changes under `Unreleased` in [CHANGELOG.md](CHANGELOG.md).
Group entries by Added, Changed, Deprecated, Removed, Fixed or Security as
needed. Omit empty groups and internal housekeeping.

For a release, move those entries under a heading such as
`## [0.1.0] - YYYY-MM-DD` and leave an empty `## Unreleased` above it. The
[release workflow](.github/workflows/release.yml) publishes the section whose version matches the tag.
Keep the entire file at or below 8,192 bytes. Remove the oldest complete
released sections first. Preserve unreleased changes and condense entries
if necessary. Git history retains older sections.
