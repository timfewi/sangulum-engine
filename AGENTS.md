# Sangulum Engine

Native Linux CLI, written in Blood, that forks, runs and replays local
workspaces. Read the [README](README.md) for setup, [CLI v1](docs/cli-v1.md)
for the public contract and the [Justfile](Justfile) for all commands.

## Principles

- Keep the engine local and independent of model providers. Tuning policy
  and hosted integrations belong in clients.
- Directory copies do not isolate anything. `--sandbox` restricts one command
  with Linux namespaces, and only the VM backends run commands in a guest. Keep
  the three distinct in code, output and docs.
- JSON v1 is public. Change `src/contract.blood`, `docs/cli-v1.md` and the
  tests together.
- Child processes inherit locks. Close descriptors and never unlock
  explicitly, so the last holder releases the lock.
- Publish by atomic rename. Only the name manifest commits a result.

## Code map

- `src/main.blood`: options, dispatch and output
- `src/execution/`: runner, sandbox, replay, evidence and admission limits
- `src/storage/`: named objects, locks, Git snapshots, diffs and GC
- `src/builds/`: shared build recipes, jobs and artifact cache
- `src/vm/`: guest protocol, Firecracker and direct KVM (`kvm/`, `native/kvm.c`)
- `guest/`: guest image setup, see [Firecracker](docs/firecracker.md)
- `src/**/*_tests.blood`: unit tests; `tests/*.py`: tests of the built CLI

## Blood

Load the `blood` skill before touching Blood code, manifests or diagnostics,
or read [SKILL.md](.agents/skills/blood/SKILL.md). The skill directory is
vendored: do not edit it, and refresh its revision and license together.
Blood has no formatter yet. Indent with four spaces.

## Workflow

Run everything inside `nix develop`, and `just hooks` once per clone.

| Command                                          | Use                                                 |
| ------------------------------------------------ | --------------------------------------------------- |
| `just test`                                      | unit tests while editing                            |
| `just fmt`                                       | format supported files                              |
| `just check`                                     | fast final check, also run by the pre-commit hook   |
| `just build && just test-clients`                | after changes to CLI behavior or `tests/clients.py` |
| `just verify`                                    | everything above plus `nix flake check`             |
| `just test-firecracker`, `just test-kvm-backend` | VM changes; need KVM and `SANGULUM_VM_DIR`          |

- Let the hook run `just check` when committing. Never bypass it.
- Find the cause of a failure before retrying. Report skipped checks.
- Shared tools live in `flake.nix`. Commit lockfile changes with their cause.
  The README lists every place that pins the Blood version.
- Set `SANGULUM_HOME` outside the checkout. Keep credentials, personal data
  and generated files out of Git.
- Others may work in the same checkout. Review staged and unstaged changes
  first and stage only your own files.
