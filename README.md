# Sangulum Engine

Forkable local execution environments for coding agents. The project targets
Linux and uses [Blood](https://github.com/anomalyco/blood).

The native Linux CLI imports Git archives or working trees, forks writable
directories and replays commands from saved inputs. Directory copies are the default
and do not isolate processes or access to the host. On Linux x86-64,
Firecracker and the experimental direct KVM backend restore full guest
checkpoints. Use trusted workloads only.

## Command

The program is `sangulum-engine`. `sangulum-engine --help` lists its commands and
`sangulum-engine COMMAND --help` explains one. [Sangulum Build](https://github.com/timfewi/sangulum.build)
provides the command `sangulum` for both projects. From its version 0.0.11, `sangulum engine COMMAND`
starts this program with the same arguments, output and exit status.

In 0.1.0 this program was called `sangulum` as well. Replace that name in scripts by
`sangulum-engine`. JSON v1 and the state of 0.1.0 in `SANGULUM_HOME` stay as they are. In a checkout
that built 0.1.0, delete the old program `build/sangulum`, because the development shell has `build`
on its `PATH`.

## Local forks

After `just build` in the [development shell](#development), from a Git project:

```sh
sangulum-engine prepare --source . --rev HEAD --name dev --json
sangulum-engine fork dev --name trial --json
sangulum-engine exec trial --json -- pwd
sangulum-engine inspect trial --json
sangulum-engine checkpoint trial --name saved --json
sangulum-engine list --json
sangulum-engine drop trial --json
sangulum-engine gc --dry-run --json
```

The state goes to `SANGULUM_HOME` if you set it, else to `sangulum-engine` in `XDG_STATE_HOME` or
`~/.local/state`. Projects that use the same [state directory](docs/cli-v1.md#state-directory) share names,
limits and `gc`.

Edit the branch's `workspace_path` directly. Append `-- COMMAND ...` to
`prepare` for a one-time setup. `--rev` imports a commit and respects
Git archive attributes, including `export-ignore` and `export-subst`. Use
`--working-tree` instead to import the files as they are now, with uncommitted
edits and without ignored files. Submodule contents are excluded either way.
Keep a particular input for a second client with
`sangulum-engine retain RUN_ID --name evidence --brief --json` before dropping the
branch. The read-only base protects that input from collection until you expire it.
Use `sangulum-engine replay RUN_ID --name fresh --json` to repeat an `exec` from
its input. `sangulum-engine diff dev saved --json` compares the two workspaces.
Only `export` writes a patch, and applying it is up to the caller.

Every JSON response about a branch repeats all of its runs. Add `--brief` to
`exec` or `inspect` to get only the latest one.

A command inherits your environment, including any tokens in it, and can reach
your files. Add `--sandbox` to hide the network, your home and all other files
outside the fork and the system directories, or `--clean-env` to drop only the
variables. `--timeout SECONDS` stops a command that hangs. See [restricting a command](docs/cli-v1.md#restricting-a-command).

Each execution stores a copy of the workspace and private roots. Use
`gc --collect` to reclaim unreferenced inputs after dropping trials. Named
bases require explicit expiry. See [CLI v1](docs/cli-v1.md) for replay
comparisons, retention, private paths, logs and exit codes.

`sangulum-engine limits --json` reports project storage and optional local capacity
limits. [Project admission](docs/cli-v1.md#project-admission) is off by default.
Set budgets while idle to bound simultaneous clients sharing one state root.

[Sangulum Build](https://github.com/timfewi/sangulum.build) runs builds and tests
in forks made by this CLI.

## Local VM forks

Follow the [offline Firecracker setup](docs/firecracker.md) to assemble
the pinned guest outside the checkout. With `SANGULUM_VM_DIR` set, check
`sangulum-engine capabilities --backend firecracker --json` and run
`just test-firecracker` after building. These tests require real KVM.
Use `prepare --backend firecracker` to opt in and `exec BRANCH --backend
firecracker -- COMMAND ...` to require guest execution. VM workspace paths
are inside the guest; read command results from the host log paths.

For the [experimental direct monitor](docs/cli-v1.md#experimental-kvm-backend),
use the same bundle or assemble just `kernel`, `initrd` and `mkfs`.
Use the [offline setup](docs/firecracker.md#local-setup) inputs for the
kernel, BusyBox, TinyCC and formatter. Set `SANGULUM_VM_DIR` to a new
absolute path outside the checkout and engine state for this packer command:

```sh
python3 guest/setup.py --backend kvm --out "$SANGULUM_VM_DIR" \
  --kernel "$KERNEL" --busybox "$BUSYBOX" --tcc "$TCC" --mkfs "$MKFS"
sangulum-engine capabilities --backend kvm --json
just test-kvm-backend --shared
just test-kvm-backend --specific
sangulum-engine prepare --backend kvm --source . --rev HEAD --name boot --json
sangulum-engine fork boot --name trial --json
sangulum-engine exec trial --backend kvm --json -- pwd
```

Run both test commands for full coverage in two shorter sessions. `--shared`
runs the common VM tests on direct KVM; `--specific` runs the direct-only
checks. Use each flag alone. `just test-kvm-backend` still runs everything
in one session. For one test, use `just test-kvm-backend Kvm.test_dependent_build_publication`.

Check `available` before use. This backend requires the same host boot
and compatible KVM state support across runs. Keep the bundle and state
private. Restoring duplicates guest identities and random-generator state.
For either VM backend, see [dependent edits](docs/firecracker.md#dependent-edits)
for a TinyCC example and how to choose where to checkpoint.

## Experimental direct KVM diagnostics

After `just build`, run `sangulum-engine kvm-selftest --json` on Linux x86-64
with read/write access to `/dev/kvm`. Run `just test-kvm` for the opt-in
hardware tests. Neither needs a boot bundle or `SANGULUM_HOME`.
The [self-test](docs/cli-v1.md#experimental-direct-kvm-self-test) runs
one built-in serial guest, then restores it twice with different inputs.
It does not boot Linux.

For the [Linux boot check](docs/cli-v1.md#experimental-direct-linux-boot),
set `SANGULUM_VM_DIR` to the private [local bundle](docs/firecracker.md#local-setup).
Only `kernel` and `initrd` are read. Run `sangulum-engine kvm-boot --json` or
`just test-kvm-boot` to boot the pinned guest directly, wait for its serial
handshake and shut it down.

The [private disk check](docs/cli-v1.md#experimental-direct-disk-witness)
also needs the bundle's `mkfs`, Linux `memfd_create` and access to `/proc`
file descriptors. Run `sangulum-engine kvm-disk --json` or `just test-kvm-disk`.
The guest builds and runs a fixed TinyCC program on two independent disks
and runs it again after cold boots. All disks are temporary.

With the same bundle, run `sangulum-engine kvm-restore --json` or
`just test-kvm-restore` for the [full Linux checkpoint check](docs/cli-v1.md#experimental-direct-linux-restore).
It needs a readable host boot ID, stable guest TSC frequency and KVM
state support including SREGS2 and XSAVE2. One boot produces two writable
forks. Each fork and the original resume in fresh VMs on the same host.
The images are private, temporary and contain duplicated guest entropy.

These diagnostics accept no user commands, provide no execution backend
and require no `SANGULUM_HOME`.
Directory builds and tests require neither KVM headers nor a KVM device.

## Shared builds

Use `--reuse observe` on `prepare` or `exec` to measure duplicate work
while still running it. For the [standalone Blood recipe](docs/cli-v1.md#optional-shared-builds),
run in the pinned shell:

```sh
sangulum-engine prepare --source . --rev HEAD --name hello --recipe blood-v1 --package fixtures/hello --reuse artifact --json
sangulum-engine fork hello --name example --json
sangulum-engine exec example --json -- sh -ec '"$SANGULUM_OUTPUT_DIR/program"'
```

Blood 0.0.30 looks for the linker of LLVM and also finds the one of the host,
such as `ld.lld-18` in `/usr/bin` on Ubuntu. Clang from Nix cannot use that one
and fails with `invalid linker name`. The development shell therefore puts the
matching linker, such as `ld.lld-21`, next to `clang`. If you use your own
toolchain with the recipe, do the same: it only searches the directories of
`blood`, `clang`, `env` and `sh`.

Only the named build can share work. Use distinct names and `--reuse coalesce`
to share just a concurrent build, or `--reuse artifact` for local reuse
across invocations. Check `work.status` and `work.reason`. Run tests separately.

## Development

On Linux (x86-64-v3 or Arm64 with dot product support), install Nix with
flakes enabled and Git. The development shell provides
[Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30), Clang and the project
tools and adds `build/` to `PATH`. The directory backend needs no KVM access.

```sh
nix develop
just build
sangulum-engine --help
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the source layout and the checks and
[CHANGELOG.md](CHANGELOG.md) for user-visible changes. Report security problems as
described in [SECURITY.md](SECURITY.md).

## License

Sangulum Engine is licensed under the [Apache License, Version 2.0](LICENSE).

The [Blood skill](.agents/skills/blood/SKILL.md), examples, and references are
vendored from [anomalyco/blood v0.0.30](https://github.com/anomalyco/blood/tree/c28f09053cb2fdabfd3bd6ee6aa8222ad3614309/skills/blood)
under the [upstream MIT license](.agents/skills/BLOOD-LICENSE.txt).
