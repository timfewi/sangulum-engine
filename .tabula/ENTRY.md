# Sanguis Engine

The [README](../README.md) covers setup, directory forks, replay and opt-in
KVM guests. Both backends require trusted workloads. The default directory
backend has no VM or process isolation.
The vendored [Blood guidance](../.agents/skills/blood/SKILL.md)
and examples are upstream references, not project sources or tests.

## CLI and toolchain

The [manifest](../package.blood) restricts Blood sources to `src` and enables local
filesystem, environment, standard I/O, clock, random and process services.
The runner uses `std.os.Libc` for polling its parent pipe. The
[entry point](../src/main.blood) splits options from literal argv and renders
one response. The [contract](../src/contract.blood) defines name validation,
requests and [JSON v1](../docs/cli-v1.md). [CLI tests](../src/main_tests.blood)
exercise help, version and usage errors with captured output.

[devenv](../devenv.nix) selects a SHA-256-pinned Linux release and keeps its
`std-store` beside the compiler. Patch the executables only, leaving the
precompiled runtime intact. `BLOOD_CC` selects Clang from the
[locked inputs](../devenv.lock). For upgrades, change both archive hashes,
the compiler version and the manifest's `toolchain` together. Refresh the
[package lock](../package.lock) with `blood pkg lock` after dependency changes.

## Directory backend

[Storage](../src/storage.blood) uses one writer lock per name and shared
locks for snapshot and comparison sources. Private data
starts at its final absolute path so ordinary setup never sees a temporary path that
will be renamed. Only an atomic name manifest makes an object visible.
Pending markers cover creation and drop. Recovery skips live locks, preserves
published names and removes unpublished objects. This handles interrupted
processes, not hardware failures.

[Snapshots](../src/snapshot.blood) record a resolved Git commit and the
SHA-256 of its Git archive, validate links and seal the resulting data
read-only. Export attributes apply and gitlinks omit contents. GNU cp
tries `--reflink=always` or copies with `--reflink=never` into fresh storage.
Only the fork becomes writable. The [runner](../src/runner.blood) copies
branch inputs before launch, redirects declared paths and records logs and
results. A short-lived supervisor holds a second lease and watches a pipe
from the CLI so even an abrupt client exit cancels the command group.

## Firecracker backend

The [client contract](../docs/firecracker.md) covers the optional local
bundle and limits. [VM storage](../src/vm.blood) checks pinned inputs,
reports capabilities and validates stopped generations. Named operations
inherit the backend and can assert it explicitly. [Snapshots](../src/snapshot.blood)
copy state, RAM and disk offline; [publication](../src/storage.blood)
switches the manifest after the new generation is complete. A failed
restore never dispatches the command to the directory runner.
Both Linux cold boots use `linux_arguments()` in VM storage to skip the
absent keyboard probe. Full restores retain the original guest command line.

The [VMM adapter](../src/firecracker.blood) uses a private Unix socket,
relative drive path, serial pipes and a full paused snapshot per command.
It retries transient initial connects before sending the first request,
and keeps Firecracker logs separate from the guest serial stream.
The [offline packer](../guest/setup.py) includes the [worker](../guest/init.sh)
in a deterministic initramfs. The worker syncs and unmounts before replying.
[Transport](../src/guest.blood) and [native tests](../src/guest_tests.blood)
bind replies to instance, request and resumed sequence. `just test-firecracker`
runs [real KVM clients](../tests/firecracker.py) including parallel cold
starts, overlapping restores, interruption and [TinyCC builds](../fixtures/tiny/build.sh)
against both backends. These checks are opt-in.

## Experimental direct KVM diagnostics

[Blood](../src/kvm_abi.blood) binds [ioctls and memory](../native/kvm.c).
The [self-test](../src/kvm.blood) drains I/O before two restores.
[Bounds](../src/kvm_tests.blood) and [hardware](../tests/kvm.py) tests cover it.

The [worker](../src/linux_boot.blood) owns watchdogs and teardown;
the [loader](../src/linux_loader.blood) checks [pins](../src/vm.blood).
[CPU setup](../src/linux_cpu.blood) enters long mode. [COM1](../src/linux_serial.blood)
gates commands on READY. [Live checks](../tests/kvm_boot.py) cover shutdown.

The [disk witness](../src/linux_disk.blood) runs pinned `mkfs` on the host.
[MMIO](../src/virtio_mmio.blood) handles IRQs; the [queue](../src/virtio_queue.blood)
checks DMA. Tests cover [bounds](../src/virtio_tests.blood) and [writes](../tests/kvm_disk.py).

## Direct Linux restore

[Full images](../src/linux_image.blood) bind drained SG1 devices, RAM,
disk and [KVM state](../src/linux_state.blood) to one host boot.
[Restores](../src/linux_restore.blood) check RAM and disk forks.
[Linux tests](../src/linux_tests.blood) cover framing and corruption;
`just test-kvm-restore` checks [live forks](../tests/kvm_restore.py).

## Checkpoints and replay

Checkpoint bases record the preceding base and the source branch's ID and
latest run. [Replay](../src/replay.blood) copies captured data into a fresh
branch and relocates only leading data-directory prefixes of path operands.
[Evidence](../src/evidence.blood) streams deterministic SHA-256 digests of
the workspace and declared output tree after the command timer stops.
Replay requires matching tree hashes, exit status, log hashes and changed
paths. Missing evidence, including older captures without tree digests,
cannot establish reproduction. The original host environment is not stored.
The [catalog](../src/catalog.blood) lists named objects and computes GC
retention under an exclusive catalog lease. Only explicit collection can
expire an unreferenced base. Ordinary operations hold shared catalog leases.

[Workspace comparisons](../src/diff.blood) use NUL-delimited Git name status.
Explicit export stages workspace copies with short prefixes, then publishes
a binary-capable patch outside state without replacing an existing file.

[External clients](../tests/clients.py) clone the local HEAD into temporary
storage and use the public [fixture](../fixtures/hello/package.blood) and its
[entry point](../fixtures/hello/src/main.blood) as explicit setup inputs.
Two concurrent edits must produce different binaries without changing the
base or source. The tests also exercise cancellation, busy names, failed
commands, symlinks, traversal, nested lineage, archive attributes, patch
application to a disposable copy, replayed Blood builds, GC retention,
artifact bytes, permissions, symlink targets and literal argument handling.

## Shared builds

[Recipes](../src/recipe.blood) maintain bounded duplicate observations and
key the standalone Blood recipe over the archive, imported tree, dependency
and tool identities, package cwd, argv, platform and closed environment.
Only the pinned tool directories declared by [devenv](../devenv.nix) and
the restricted package shape permit sharing. An optional numeric package
version between `name` and `toolchain` stays in the hashed manifest.
[Manifest tests](../src/recipe_tests.blood) check version syntax, field order
and restrictions on other fields. Arbitrary commands always run.

[Jobs](../src/jobs.blood) use a detached worker, a shared catalog lock and
one reader lease per client. Compilation uses an independent package copy.
Only the first collector records an execution. Unpublished names recover
normally and idle GC reclaims orphan jobs, even when their UUIDs also name
successful base runs. No cache hit or join counts as a test.

[Artifacts](../src/artifacts.blood) serialize delivery and eviction under a
local lock. Publication renames a verified copy; no branch links to cache
storage. Failed or divergent comparisons disable reuse across the state
root. [Client tests](../tests/clients.py) cover cancellation, invalidation,
quarantine and recovery. [Measurements](../tests/measure.py) compare equal
workloads including forks and program checks; run `just measure` after building.

## Source entrypoints

- [Agent instructions](../AGENTS.md): working rules.
- [Doctor](../.project-doctor.py): setup and prerequisite checks.
- [Pre-commit](../.husky/pre-commit) runs the fast [checks](../.project-checks.json): formatting, Nix analysis, Blood check, lint and tests.
- [Formatter](../.project-format.py): excludes the vendored skill and runs [Biome](../biome.json) on supported text formats.
- [EditorConfig](../.editorconfig): four-space indentation for `.blood` files via `editorconfig-checker` because Blood 0.0.25 lacks `blood fmt`.
- [Recipes](../Justfile): start, test and build pass arguments to Blood with `--frozen`. Builds publish by rename so concurrent clients see complete binaries. `just verify` adds the release build, client tests and flake check.
- [Flake](../flake.nix): evaluate both Linux formatters, suppressing only the dirty-tree notice during local verification. Blood builds target the current host.
- [Build output](../.gitignore): the shell adds the ignored `build/` directory to `PATH` for the compiled `sanguis` binary.

## Local table

Review all cards before the first `tabula update .` in a new clone.
Use `just tabula-check` for freshness and `just tabula-context PATH` for one file.
Run `just tabula-view` with a Tabula version that supports `view` to regenerate
and open `.tabula/index.html` in a browser. The self-contained HTML shows the
current section freshness, review assertions and caller-supplied test evidence.
It is a snapshot: run the command again after source changes. Opening the table
does not acknowledge reviews or certify test success. `tabula update .` records
new source hashes and refreshes the table; do that only when updating the
freshness baseline is intended. Generated HTML and receipts stay outside Git.
