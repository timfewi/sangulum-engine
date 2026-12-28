# Sangulum Engine

The [README](../README.md) covers setup, directory forks, replay and opt-in
KVM guests. All backends require trusted workloads. The default directory
backend has no VM or process isolation.
The [repository instructions](../AGENTS.md) locate the vendored Blood
guidance and examples. These are upstream references, not project sources or tests.

## CLI and toolchain

The [manifest](../package.blood) includes `src/` recursively in one `sangulum`
package with filesystem, environment, standard I/O, clock, random and process
services. The runner uses `std.os.Libc` for parent pipe polling and lock
inheritance. [Main](../src/main.blood) separates options from literal argv
and renders one response. The [contract](../src/contract.blood) defines names,
requests and [JSON v1](../docs/cli-v1.md). [CLI tests](../src/main_tests.blood)
check help, version and usage errors.

[devenv](../devenv.nix) selects a SHA-256-pinned Linux release and keeps its
`std-store` beside the compiler. Patch the executables only, leaving the
precompiled runtime intact. `BLOOD_CC` selects Clang from the
[locked inputs](../devenv.lock). For upgrades, change both archive hashes,
the compiler version and the manifest's `toolchain` together. Refresh the
[package lock](../package.lock) with `blood pkg lock` after dependency changes.

## Project admission

[Limits](../src/execution/admission.blood) are optional per private state root.
Policy updates take the exclusive catalog without waiting. The fixed table
holds a checked header and live CPU, memory and disk charges. Inherited OFD
range locks track liveness; close slots without unlocking. Only the table
flock backs off on contention. Revalidate its descriptor before reading
charges. Never wait for name or build locks or launch work under it.
If a path disappears, discard the count and rescan after 2, 6, 12 and 16 ms.
[Admission tests](../src/execution/admission_tests.blood) force renames between listing
and `statx`, check bytes against `lstat` and bound the wait with a test clock.

[Dispatch](../src/main.blood) admits preparation, fork, execution, replay
and checkpoint. [Storage](../src/storage/objects.blood) protects named writes.
Recheck retained allocation and outstanding charges before planned copies,
commands and delivery. The [CLI](../docs/cli-v1.md#project-admission) defines
width and sizing. Idle GC can reclaim VM stages before admission, without
reserving another image. [Independent clients](../tests/clients.py) use one-shot
barriers to check both usable width and the cap, shared delivery, corruption,
retained inputs, cancellation and ownership after client loss.

## Directory backend

[Storage](../src/storage/objects.blood) uses one writer lock per name and shared
locks for snapshot and comparison sources. Private data
starts at its final absolute path so ordinary setup never sees a temporary path that
will be renamed. Only an atomic name manifest makes an object visible.
Pending markers cover creation and drop. Readers and writers check the
runner lease under the name lock. Recovery probes both without waiting,
preserves published names and removes idle unpublished objects. This handles
interrupted processes, not hardware failures.

[Snapshots](../src/storage/snapshot.blood) record a resolved Git commit and the
SHA-256 of its Git archive, validate links and seal the resulting data
read-only. `ls-tree` and `archive` run from the same source directory.
Planning counts the selected prefix before export attributes and rechecks
larger archives before extraction. Gitlinks omit contents. GNU cp
tries `--reflink=always` or copies with `--reflink=never` into fresh storage.
Only the fork becomes writable. The [runner](../src/execution/runner.blood) copies
branch inputs before launch, redirects declared paths and records logs and
results. A supervisor watches the CLI pipe to cancel the command group on
client loss. Trusted foreground writers inherit the runner and shared catalog
locks across exec, independently of redirected streams. Close these descriptors
without unlocking: the last inherited copy releases the lock. Only a clean
supervisor exit, a command receipt and an idle runner permit hashing and
publication. Supervisor loss leaves the branch run interrupted.

## VM backends

See [Linux guests](virtualization.md) for Firecracker, experimental direct
KVM, shared storage, SG1, diagnostics and the live conformance gates.
The [CLI contract](../docs/cli-v1.md) treats VM workspace paths as guest-only.

## Checkpoints and replay

Checkpoint bases record the preceding base and the source branch's ID and
latest run. [Replay](../src/execution/replay.blood) copies captured data into a fresh
branch and relocates only leading data-directory prefixes of path operands.
[Evidence](../src/execution/evidence.blood) streams deterministic SHA-256 digests of
the workspace and declared output tree after the command timer stops.
Replay requires matching tree hashes, exit status, log hashes and changed
paths. Missing evidence, including older captures without tree digests,
cannot establish reproduction. The original host environment is not stored.
The [catalog](../src/storage/catalog.blood) lists named objects and computes GC
retention under an exclusive catalog lease. Only explicit collection can
expire an unreferenced base. On VM branches, preview and collection take
name and runner leases and check the recorded transition before reporting a
stale generation. Ordinary operations hold shared catalog leases.

[Workspace comparisons](../src/storage/diff.blood) use NUL-delimited Git name status.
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
Linux pidfds target owned processes in loss tests, including a redirected
descendant, simultaneous owner loss and a surviving compiler. A real command
exit of 137 must still reproduce as a failure.

## Shared builds

[Recipes](../src/builds/recipe.blood) maintain bounded duplicate observations and
key the standalone Blood recipe over the archive, imported tree, dependency
and tool identities, package cwd, argv, platform and closed environment.
Only the pinned tool directories declared by [devenv](../devenv.nix) and
the restricted package shape permit sharing. An optional numeric package
version between `name` and `toolchain` stays in the hashed manifest.
[Manifest tests](../src/builds/recipe_tests.blood) check version syntax, field order
and restrictions on other fields. Arbitrary commands always run.

[Jobs](../src/builds/jobs.blood) reserve eligible build keys before launching a
detached worker. Subscribers hold reader leases. The worker alone owns
`running`; the compiler inherits the catalog and `writers` locks for its
private copy. Losing the worker without a result fails subscribers. The
work gate probes idle readers, worker and writers before replacing a job;
explicit verification reserves the key without sharing. Only the first
collector records an execution. Idle GC reclaims orphan jobs, even when
their UUIDs also name successful base runs. No cache hit or join counts as
a test.

[Artifacts](../src/builds/artifacts.blood) serialize delivery and eviction under a
local lock. Publication renames a verified copy; no branch links to cache
storage. Failed or divergent comparisons disable reuse across the state
root. [Client tests](../tests/clients.py) cover cancellation, invalidation,
quarantine and recovery. [Measurements](../tests/measure.py) compare equal
workloads including forks and program checks; run `just measure` after building.

## Source entrypoints

Under `src/`, the CLI sits at the root. `execution/` runs commands,
`storage/` owns objects, `builds/` shares builds and `vm/` hosts both
monitors. Direct Linux and virtio support live under `vm/kvm/`.

- [Agent instructions](../AGENTS.md): working rules.
- [Doctor](../.project-doctor.py) checks prerequisites.
- [Pre-commit](../.husky/pre-commit) runs fast [checks](../.project-checks.json): formatting, Nix analysis, Blood check, lint and tests.
- The [formatter](../.project-format.py) skips the vendored skill, runs [Biome](../biome.json) on supported formats and checks four-space Blood indentation via [EditorConfig](../.editorconfig). Blood 0.0.25 lacks `blood fmt`.
- [Recipes](../Justfile) pass `--frozen` to Blood. Builds publish by rename. `just verify` adds the release build, client tests and [flake](../flake.nix) check for both Linux formatters. Blood targets the host.
- The [shell](../devenv.nix) adds the ignored `build/` directory to `PATH`.

## Local table

Review all cards before the first `tabula update .` in a new clone.
Use `just tabula-check` for freshness and `just tabula-context PATH` for one file.
`just tabula-view` regenerates and opens `.tabula/index.html` with section
freshness, review assertions and caller-supplied test evidence. Viewing does
not acknowledge reviews or certify tests. After review, `tabula update .`
refreshes the baseline and table. Keep generated HTML and receipts out of Git.
