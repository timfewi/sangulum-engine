# Sangulum Engine CLI v1

The program is `sangulum-engine`. From version 0.0.11 of Sangulum Build, `sangulum engine` passes all
arguments to it, so both forms have the same options, JSON and exit status.

Local Linux directories by default, trusted workloads only. The opt-in
VM backends are [Firecracker](firecracker.md) and
[experimental direct KVM](#experimental-kvm-backend).
The state lies in one [private directory](#state-directory) outside the source checkout.
Use the same one for all clients. Use a fresh name for each preparation.
Run inside `nix develop` or supply Git, GNU tar, GNU coreutils (`cp` and
`chmod`) and GNU findutils (`find`) on `PATH`, plus `bwrap` for
[`--sandbox`](#sandbox). The runner
needs Linux `/proc` and a filesystem with advisory
locking and atomic renames. Source paths and arguments must be UTF-8.

Before `prepare`, `fork`, `exec`, `retain`, `replay`, `checkpoint`, `export` and `drop`
change anything, they look for the programs they need. If some are missing,
they fail with `missing_tool`, which names all of them. Only `prepare` and
`export` need Git, and only `prepare --rev` needs tar. With `--recipe`,
`prepare` also needs `blood`, `clang`, `env`, `sh`, `uname` and `cp`. `list`,
`inspect`, `diff`, `limits` and `gc` need `find` and `chmod` only to remove
something with a write-protected directory in it, such as a base. They do not
look for them first, and `missing_tool` then names the first one that was missing.

```sh
sangulum-engine prepare --source . --rev HEAD --name dev --json -- blood build --dev
sangulum-engine fork dev --name trial-a --json
sangulum-engine fork dev --name trial-b --json
sangulum-engine exec trial-a --json -- env BLOOD_JOBS=2 blood build --dev
sangulum-engine exec trial-b --json -- env BLOOD_JOBS=4 blood build --dev
sangulum-engine inspect trial-a --json
sangulum-engine drop trial-b --json
```

`--json` may also precede the operation. Only tokens **before** the first
`--` are engine options. After it, supply a literal argv, including the
executable. No shell is implied. `prepare` may omit `--` and setup entirely.
Names match `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`. Use names for CLI operands
and opaque IDs for comparisons. Unknown options and invalid names fail.

- `capabilities [--backend directory|firecracker|kvm] --json` needs no state home.
  The response has `schema_version: 1`, `operation: "capabilities"`, `ok`,
  `backend`, `available`, `reason` and `capabilities`. A successful query
  can report `available: false`. Check it before selecting a backend.
- `kvm-selftest [--hold-ms N] --json` is a separate [experimental diagnostic](#experimental-direct-kvm-self-test).
- `kvm-boot --json` checks [direct Linux boot and shutdown](#experimental-direct-linux-boot).
- `kvm-disk --json` runs a fixed [private disk witness](#experimental-direct-disk-witness).
- `kvm-restore --json` checks [full Linux checkpoint and fork continuation](#experimental-direct-linux-restore).
- `prepare` and `capabilities` default to `directory`. `fork`, `checkpoint`,
  `exec`, `inspect` and `drop` inherit the named object's backend. On these
  operations `--backend` asserts a match (`backend_mismatch` otherwise).
  There is no VM-to-directory fallback. The host path, environment, replay
  and evidence rules below describe directories. For either VM backend,
  treat `workspace_path` and paths in `env` as opaque guest paths. Only
  `run.stdout_path` and `run.stderr_path` locate host logs.
- `prepare` requires `--source`, `--name` and exactly one of `--rev` or
  `--working-tree`. `--rev` imports a local Git commit with `git archive` from
  the source directory, excluding uncommitted changes and `.git`. A
  subdirectory becomes the workspace root. If its prefix is absent at that
  commit, Git exports an empty tree. Archive attributes apply; submodule
  contents are not fetched. `--working-tree` imports the current files instead
  (see [source identity](#source-identity)). Executable
  files and internal relative symlinks are supported. Absolute or escaping
  links, special files and hard-linked setup outputs are rejected. Successful
  setup publishes a read-only base. Retry an unpublished name after any
  surviving setup command has stopped.
- `fork BASE --name BRANCH` copies the base's workspace and captured roots
  into independent writable storage. `--copy auto` (default) tries reflinks
  then falls back to a full copy. `--copy full` forces a full copy.
- `exec BRANCH -- ARGV...` runs in `workspace_path` with null stdin. Clients can edit that
  directory directly between runs. Coordinate direct edits with other users
  of that branch. Different branches can execute concurrently.
- `inspect NAME` returns the base or branch and recorded runs. A failed
  command does not invalidate a branch.
- `drop BRANCH` removes only an inactive branch. Bases cannot be dropped.
  Concurrent operations on a busy name may fail with `busy`; retry later.

## Restricting a command

`exec` and a `prepare` setup command inherit the caller's environment, see the
whole host and run without a time limit. All three can be restricted, on the
directory backend only:

```sh
sangulum-engine exec trial-a --json --clean-env --pass-env BLOOD_CC --timeout 600 -- blood build
```

- `--clean-env` starts the command with the caller's `PATH`, a private `HOME`
  below the branch data, the runner's private roots and `PWD`. Nothing else of
  the caller's environment reaches it. The private `HOME` is copied with the
  workspace. The source checkout, the real home and the network stay reachable:
  this removes variables, it does not isolate. Use `--sandbox` for that.
- `--pass-env NAME` adds one variable of the caller and requires `--clean-env`
  or `--sandbox`.
  Repeat it for more. An unset name fails with `missing_env` before anything
  runs. `PATH` and `HOME` may be passed to replace the defaults. Variables that
  the runner sets or removes, including `GIT_*` and `SANGULUM_HOME`, are
  refused.
- `--timeout SECONDS` accepts whole seconds from 1 to 604800. At the limit the
  engine kills the command's process group. The run is `failed` with
  `exit_code: 124` and `timed_out: true`. A process that left the group can
  outlive it and yields `runner_lost`. With `prepare`, a timed-out setup
  publishes nothing.

Each run records `policy` (`clean_env`, `pass_env`, `timeout_s`, and for
sandboxed runs `sandbox` and `allow_read`) and `timed_out`. Variable names are
recorded, values are not. `replay` applies the recorded policy and reads the
passed variables from its own caller.

### Sandbox

```sh
sangulum-engine exec trial-a --json --sandbox --pass-env BLOOD_CC --timeout 600 -- blood build
```

`--sandbox` runs the command through
[bubblewrap](https://github.com/containers/bubblewrap) in its own user, mount,
PID, IPC, UTS and network namespaces. It implies `--clean-env`.

- Writable and visible: the branch's `data` directory, which holds the
  workspace, the private roots and `HOME`.
- Visible read-only, if present: `/usr`, `/bin`, `/sbin`, `/lib`, `/lib64`,
  `/etc`, `/nix/store` and `/run/current-system`, and with `--allow-net` also
  `/run/systemd/resolve` for name resolution.
- `/tmp`, `/proc` and `/dev` are private. Everything else is absent: the real
  home, the source checkout, other branches and host sockets outside those
  paths.
- The system paths are shown completely. A state root or real home reachable
  below one, in whole or in part, also through a bind mount, fails with
  `sandbox_layout`, as does a `prepare --source` there. Keep checkouts outside
  them: a later `exec` does not know where the source was. A file system
  mounted anywhere inside the state root, or a `HOME` inside it, fails the same
  way. The checks read the mounts present at launch; do not change mounts while
  sandboxed commands run. They err on the side of rejecting: a layout where a
  later mount only partly hides such a path can fail although nothing leaks.
- `bwrap` is resolved once, from an absolute `PATH` entry outside the state
  root.
- The network is off, including the host's loopback. `--allow-net` shares the
  host network, including its abstract sockets, and records `sandbox:
  "network"` instead of `"offline"`.
- `--allow-read PATH` adds one absolute path read-only, for a toolchain outside
  the paths above. It exposes everything below that path. A path through
  symbolic links is bound at its resolved location. A missing path fails with
  `missing_path`. A path that contains or lies inside the state root, `/proc`
  or `/dev`, including through a bind mount, fails with `sandbox_layout`. The
  same applies to a real home inside the state root. All of this is checked before the operation takes a lock or
  recovers anything.
- The command gets stdin, stdout and stderr. It inherits none of the engine's
  locks or other open files.
- `--pass-env` refuses `LD_*` names: they would also load into bubblewrap,
  which runs outside the sandbox.
- No process survives the command.

A missing `bwrap` fails with `missing_tool`, a host that forbids unprivileged
user namespaces with `sandbox_unavailable`. A command that cannot be started
inside the sandbox exits 1 and explains itself on stderr, not 127. On Ubuntu
24.04 and later, AppArmor blocks these namespaces until
`kernel.apparmor_restrict_unprivileged_userns` is `0` or a profile allows
`bwrap`.

The sandbox keeps a mistaken command away from your files and network. It
shares the host kernel, applies no seccomp filter or resource limit and is not
a boundary against hostile code. Use a VM backend with trusted workloads as
documented; neither mode is certified for untrusted ones.

## State directory

The first of these variables that applies chooses the directory:

1. `SANGULUM_HOME`, if it is set. It must be an absolute path without symlinks or `..` and may be neither `/`
   nor the value of `HOME`. Any other value, even an empty one, fails with the error code `home`, and one that
   cannot be resolved, such as a loop of links, with `io`.
2. `XDG_STATE_HOME`, if it is an absolute path: `sangulum-engine` in it.
3. `HOME`, if it is an absolute path: `.local/state/sangulum-engine` in it.

The Engine creates a missing directory with mode `0700`. It follows symlinks in the last two, so a link can move
the state to another disk, but not to `/` or to the home directory itself. The state and the source must not
contain each other, however the directory was chosen. Otherwise, or if no variable applies or an absolute path
in them is not valid UTF-8, the operation fails with `home` and creates nothing. Up to 0.1.10, `SANGULUM_HOME`
was required.

Everything that uses the same directory shares names, limits, the build cache and `gc`. With the default that is
every project of the user. Choose names that tell projects apart, or set `SANGULUM_HOME` per project.
Copies, logs and saved inputs stay there until `drop` and `gc` remove them. A command with a private `HOME`, as
with `--clean-env`, does not get the variable. If it starts the Engine itself, that one keeps its state in the
private home.

## Project admission

One state directory is one project. Limits are **off by default**.
Use the same admission-aware binary for every client. Budgets do not span
different roots. Example configuration for two single-CPU slots:

```sh
sangulum-engine limits --json
sangulum-engine limits --set --workers 2 --cpu 2 --memory-mib 1024 --disk-mib 2048 \
  --job-memory-mib 384 --job-disk-mib 256 --json
sangulum-engine limits --clear --json
```

`--set` replaces the whole policy. All six values are required; optional
`--job-cpu` defaults to 1. Use positive decimal integers without signs,
leading zeros or repeated options. Maximums are 256 workers, 65,536 CPU
units and 1,073,741,824 MiB each of memory and disk. Each job estimate must
fit its respective project budget. One MiB is 1,048,576 bytes. A project
already over its disk budget can still set a policy with zero available width.

All three operations report `schema_version: 1`, `operation: "limits"`,
`ok: true` and:

- `enabled` is a boolean. `policy` is `null` when disabled; otherwise it has
  integer `workers`, `cpu`, `memory_mib`, `disk_mib`, `job_cpu`,
  `job_memory_mib` and `job_disk_mib`.
- `active_slots` counts live reservations. `reserved_cpu`,
  `reserved_memory_mib` and `reserved_disk_mib` sum their charges, including
  enlarged reservations. All four counters are zero when disabled.
- `observed_bytes` measures retained and in-progress data under `v1`.
  Successful `--clear` can return `null` here if measurement failed.
- `available_width` estimates how many more ordinary jobs fit now, or is
  `null` when disabled.

Width is the minimum of remaining workers and the whole jobs that fit
remaining CPU, memory and disk, clamped to zero. Subtract live reservations
and, for disk, also subtract `observed_bytes` rounded up to MiB. Active writes
can therefore count twice. The snapshot is advisory: another client can
start, or a particular job can need more than the ordinary estimate.

`prepare`, `fork`, `exec`, `checkpoint`, `retain` and `replay` each take one slot
before substantive work. A declared Blood build reserves at least `--jobs`
CPU units. Each subscriber takes a full reservation, even on a join or cache
hit. Foreground commands, copy helpers, detached build workers, compilers
and VM controllers inherit the initiating slot. Killing a CLI does not free
capacity held by surviving work. Linux releases each reservation on last
close; idle slot contents are ignored. There is no queue or daemon.

Among admission locks, only the table lock retries on contention, with short
sleeps and a 500 ms monotonic budget per acquisition. No operation, command
or compiler is restarted. The engine does not wait for capacity to become
available. Policy changes require an idle project and immediately return
`busy` on catalog contention, including when enabling limits.
Replacement by rename and removal are atomic against client interruption,
without a power-loss durability guarantee. Invalid flags return `usage`;
damaged policy or live slot metadata returns `invalid_state`. Replace or
clear a damaged policy while idle. `busy` means contention or a changing
tree; retry later. `resource_limit` means insufficient capacity or unknown
allocation. These are v1 engine errors. Admission can be rechecked before a
later stage, including delivery after compilation. A refusal does not publish
a new name. `list`, `inspect`, `drop` and GC keep their normal consistency
locks even over budget. Limits do not collect data or change replay retention.
Comparisons, explicit exports and standalone diagnostics are outside admission.

### Sizing and disk accounting

The local filesystem must support Linux `statx`, `flock` and open-file-description
range locks. Measurement walks the state tree without following symlinks,
including replay inputs, logs, jobs, cache, staged copies and VM generations.
Each entry costs the larger of allocated blocks in bytes and logical size
rounded up to 4 KiB. Sparse files and reflinked copies are charged at least
their full logical size each. Missing metadata, overflow and unmeasurable
names fail closed. Scans cost time proportional to the number of entries.

If a path disappears during measurement, the engine discards the partial
count and scans the whole tree again. Only missing paths trigger retries,
with delays of 2, 6, 12 and 16 ms (36 ms of requested sleep per measurement,
excluding scan time). A fifth disappearance returns `busy`. Admission
always requires a complete scan.

`--job-disk-mib` estimates **one command's writes**. It is also the minimum
initial reservation for operations without a command. It is not a forecast
of total project growth across a batch. For each admission or planning
check, `--disk-mib` must cover all three at once:

1. Gross project allocation (`observed_bytes` rounded up to MiB).
2. Outstanding disk reservations of **other** live clients, even if some of
   those bytes are already visible in the tree.
3. This operation's planned demand, including engine copies. For example,
   with 1,000 MiB observed, another slot promising 356 MiB, and a 256 MiB
   command needing a 100 MiB capture, the check requires 1,712 MiB.

Directory copies use the measured source data tree, allowing full fallback
even for reflinks. Add 64 KiB for metadata before rounding up to MiB:

- `fork`, `checkpoint` and `retain` reserve the larger of that copy and the job minimum.
- `exec` adds the input copy **plus the existing name manifest length** to
  the command estimate, rounding the copy and manifest together. `replay`
  adds two input trees (writable copy and capture) with one metadata allowance.
- Git import estimates archive and extraction together from the resolved
  revision under `--source`. A nested source excludes sibling trees but
  still counts tracked entries omitted by `export-ignore`. If the actual
  archive is larger than estimated, admission rechecks it before extraction.
  Declared builds add package staging to command writes.
  Reservations retain the largest charge so far. Delivery checks the
  remaining program, log and potential cache copies against gross storage
  and other slots, without adding the completed command's writes again.
- For the current 96 MiB guests and 32 MiB disk, each VM operation reserves
  at least 256 MiB memory and 130 MiB disk, including offline forks. An
  `exec` must fit a fresh generation alongside the retained one. After
  client loss, [idle GC](firecracker.md#recovery) can reclaim an abandoned
  generation before admission, without starting a guest or changing limits.

Historical standalone batch forecasts can be too low as project limits.
They may omit overlapping reservations, prepared seeds and retained captures.
Clients should measure their own workload with admission enabled, size the
project for peak overlap and leave headroom for the host and file cache.

These are trusted-job estimates, not kernel enforcement. The engine cannot
predict arbitrary command parallelism, allocator or page-cache use, log growth,
Git substitutions, concurrent direct edits, open unlinked files or writes
outside the project. Commands must preserve inherited descriptors and avoid
unmanaged background work. Budget for those costs and other filesystem
users; use external cgroups and filesystem quotas for hard ceilings.

## JSON and exit status

With `--json`, read **one JSON object on stdout**, even for command failures.
Read it before checking the process exit code. Ignore additional keys; reject
unknown schema versions. Engine errors return nonzero with `schema_version: 1`,
`operation`, `ok: false` and `error: {code, message}`. A completed command
returns its exit code (signal: 128 + signal, `--timeout`: 124). A nonzero result sets `ok: false`
and includes `run` (or `work.exit_code` for a joined failure).
Successful operations return 0 and `ok: true`.
`drop` returns `schema_version`, `operation`, `ok`, `name`, `id` and
`state: "dropped"`.

For `prepare`, `fork`, `checkpoint`, `exec`, `retain`, `replay` and `inspect`, use these top-level fields:

| Field                               | Type and meaning                                                                                |
| ----------------------------------- | ----------------------------------------------------------------------------------------------- |
| `schema_version`, `operation`, `ok` | Number `1`, operation string, boolean                                                           |
| `name`, `id`, `kind`, `state`       | Strings; `base` or `branch`, normally `ready`                                                   |
| `parent_id`, `revision`             | Preceding base ID (empty for a preparation), full Git commit ID (empty without commits)         |
| `workspace_path`                    | Absolute working directory; never edit a base                                                   |
| `copy_mode`                         | `import`, `full` or `reflink`                                                                   |
| `env`                               | Absolute private paths for the variables below                                                  |
| `run_ids`, `runs`                   | Ordered arrays of run IDs and run objects for this object only                                  |
| `run`                               | Latest run object or `null` if none                                                             |
| `work`                              | Optional observation or [shared build decision](#optional-shared-builds); otherwise `null`      |
| `backend`, `vm`                     | `directory` with `null`, or `firecracker` / `kvm` with format-specific snapshot metadata        |
| `duration_ns`                       | Integer monotonic elapsed time of this operation                                                |
| `capabilities`                      | Boolean flags: `filesystem_snapshot`, `memory_snapshot`, `process_resume`, `hardware_isolation` |

With `--brief` next to `--json`, these seven commands leave out `env`, `run_ids`
and `runs`. This set is fixed in JSON v1. All other fields and the exit status
stay the same, and `run` still holds the latest run. The other fields do not
grow with the number of runs, so use it for a branch with many of them. Call
`inspect` without `--brief` to get the rest. Without `--json`, `--brief` is
refused with `usage`, not ignored. The other commands refuse it as well, and so
do versions before 0.1.9.

Each run has `run_id`, `argv` (array of strings), `result` (`success`,
`failed` or `interrupted`), `exit_code` (integer, or `null` when unknown),
`started_at_ns` and `finished_at_ns` (Unix time), `duration_ns` (monotonic),
`stdout_path` and `stderr_path` (absolute log paths). Timings are integer
nanoseconds. `env` applies to ordinary commands on that object. Named builds
use a separate private job described below. An executed setup is a base
run. Read logs before dropping the branch. Command output never enters JSON stdout.

A failed preparation has no usable workspace, and its logs are removed. The
engine keeps the end of each log, at most 4,096 bytes and from the start of a
line if possible, and writes it to its own stderr after the cleanup, below the line
`sangulum-engine: preparation failed, its logs are removed`. If both logs are
empty, it writes nothing. This also happens with `--json`, so read stdout alone
when you parse the response. Every client of a failed shared build gets this
output, also those without a `run`. Tabs and line breaks stay, a carriage return
becomes a line break and every other control character `?`. The format is meant
for people and agents to read and can change.

When the CLI is killed, there may be no response. If the directory supervisor
dies before confirming completion, a surviving CLI returns `runner_lost`
(exit 1). The branch retains an `interrupted` run with `exit_code: null`,
`finished_at_ns: 0` and `duration_ns: 0`. Its logs may be incomplete; no
digests or replay record are published for that loss. A command that exits
137 under a healthy supervisor is an ordinary `failed` run and can be replayed.

The command can outlive both the CLI and supervisor. While it holds its
leases, operations on the affected name (including `inspect`, `checkpoint`,
`diff`, `export` and `drop`) and both GC modes can return `busy`. Other names
remain usable. Wait for `inspect` to succeed before reading logs or editing
the branch. Interrupted setup and replay leave no published name; recovery
skips the pending object until its writers stop.

The runner sets `BLOOD_DB`, `BLOOD_CACHE_DIR`, `BLOOD_PKG_CACHE`,
`XDG_CACHE_HOME`, `TMPDIR` and `SANGULUM_OUTPUT_DIR` under the object's data
directory. [Restrictions](#restricting-a-command) narrow the rest. These roots are copied with the workspace, unlike the run logs.
`PWD` is the workspace. Inherited `GIT_*`, `TAR_OPTIONS`, `TEMP` and `TMP`
are removed. Use `env KEY=value ...` after `--` for explicit overrides.

With `backend: "directory"` only `filesystem_snapshot` is true.
Without [`--sandbox`](#sandbox) there is no process or VM isolation. `unmanaged_paths` names potentially
shared locations, not a trace of accesses. Host tools, `HOME`, other
environment and undeclared paths can be shared. Use trusted foreground
commands only. A live supervisor terminates the command's process group
on client loss. Recovery relies on inherited Linux file locks, independent
of stdout and stderr. Keep the inherited descriptors open and locked until
all writers finish. A wrapper that closes descriptors in its children must
stay alive and wait for them. Detached writers, processes escaping the group
and tools that discard the last lock descriptor while still writing are
unsupported. A stuck holder can keep the name and GC busy indefinitely.
Do not pass secrets in argv. Use relative build outputs or
`SANGULUM_OUTPUT_DIR`. Copied caches can be path-sensitive; check actual tool
behavior rather than assuming a warm hit.

## Experimental KVM backend

`--backend kvm` selects the engine's own single-vCPU Linux x86-64 monitor.
It uses the same pinned kernel, initramfs and host `mkfs` as Firecracker.
See [setup](../README.md#local-vm-forks). Neither `firecracker` nor `setpriv`
is needed. No NIC, host share or persistent VM process is configured.
Use only trusted local state, guest code, Git inputs and foreground commands.
Both VM backends require `O_TMPFILE` and `linkat` through `/proc/self/fd`
on the local state filesystem for branch execution. The device and bundle
probe does not test that filesystem.

```sh
sangulum-engine capabilities --backend kvm --json
sangulum-engine prepare --backend kvm --source . --rev HEAD --name boot --json \
  -- sh -ec 'echo inherited >/tmp/token'
sangulum-engine fork boot --name a --json
sangulum-engine exec a --backend kvm --json -- cat /tmp/token
sangulum-engine checkpoint a --name saved --json
sangulum-engine inspect saved --json
sangulum-engine drop a --json
sangulum-engine gc --collect --expire saved --json
sangulum-engine gc --collect --expire boot --json
```

The capability response adds `experimental: true` and
`format: "kvm-x86_64-linux-full-v1"`. All four support flags describe
the backend even when `available` is false. The probe checks the platform,
headers, device, private pinned files, formatter launch and the host boot
ID. It creates a temporary VM and vCPU and reads their KVM profile and
initial state without running guest instructions. Availability does not
guarantee a successful boot, restore or command. `just test-kvm-backend`
runs the shared [VM conformance tests](../tests/firecracker.py), including
real concurrent restores, plus direct state and watchdog checks.

`vm` has the [shared fields](firecracker.md#snapshot-and-execution-contract)
with `format: "kvm-x86_64-linux-full-v1"` and `host_boot_sha256` (SHA-256
of the host's canonical boot UUID without newline). Check `backend` **and**
`vm.format` before using a snapshot. These generations are incompatible
with Firecracker. `prepare` cold boots and completes sequence 1, even
without setup. Offline `fork` and `checkpoint` retain the guest boot ID,
RAM, disk and sequence, assigning fresh object and generation UUIDs.
`exec` resumes the stopped SG1 worker with the branch ID as hostname and
`SANGULUM_INSTANCE_ID`; `SANGULUM_SEQUENCE` advances once per completed
command in that lineage. Guest entropy is duplicated; do not fork secrets.

The [full image contract](#full-image-contract) applies. `inspect`, `fork`,
`checkpoint` and `exec` check types, sizes, digests, host boot, canonical
state, sequence, negotiated block features and queue progress. A checkpoint
without the negotiated segment limit fails with `unsupported_snapshot`;
prepare a new base from the trusted revision. Execution additionally matches the
live CPU profile and verifies restored vCPU and device state before running.
RAM is streamed into private anonymous memory; the disk is a staged
independent copy. The worker drains the final serial operation and closes
the VM before writing the new full generation. The CLI checks the result
against the request and disk, RAM and state hashes before switching the
name manifest. There is no snapshot import or cold boot fallback.

The literal SG1 argv, guest-only environment, host logs, failure exit
status and [recovery rules](firecracker.md#recovery) match Firecracker.
An encoded request over 3,400 bytes or either stream over 8,192 bytes
fails with `guest_limit` instead of publishing clipped output. A completed
nonzero command commits on a branch; failed setup publishes nothing.
`run.duration_ns` measures the SG1 exchange. The run loop checks six seconds
at guest exits and allows 200,000 runs including the drain. The monitor
has a ten-second watchdog and a twelve-second parent timeout; `kvm_timeout`
and other engine errors leave the last committed generation authoritative.
After losing a client, inspect the last run ID and sequence before retrying.
If storage is tight, preview and collect abandoned generations while idle.
An admitted `exec` can also clean up its own branch; `drop` removes the branch.
Directory-only recipes, reuse policies, diff and export are unsupported.
No replay input or guest tree digest is produced.

The disk is 32 MiB including ext4 metadata and the Git archive contents.
The [block device](#experimental-direct-disk-witness) lets Linux split large
files into requests of at most 1 MiB. The 256 MiB transfer budget counts
reads and writes together, including filesystem traffic, per named command.
Exceeding it is a `kvm_block` engine failure and discards the stage. In
contrast, if a guest program reports `No space left on device` and exits
nonzero, a completed exchange commits its partial writes on a branch.

## Experimental direct KVM self-test

`sangulum-engine kvm-selftest --json` runs a fixed real-mode guest directly on
Linux x86-64. It accepts no commands, images, checkpoint files or backend
options. It needs no state home, external monitor or boot bundle. Build
with x86 KVM headers and run with read/write access to `/dev/kvm`, API 12,
user memory, TSS address and immediate-exit support. On Arm64 or without
the headers the CLI builds with the diagnostic disabled. An unavailable
host, device or required extension returns `kvm_unavailable` (exit 1).
There is no fallback. `capabilities` still describes only execution backends.

The success object has `schema_version: 1`, `operation: "kvm-selftest"`,
`ok: true`, `experimental: true`, `architecture: "x86_64"`, `api_version: 12`,
`vcpus: 1` and `ram_bytes: 4096`. Check the following observations:

1. The guest starts at `0x100`, emits `serial: "KVM"` on COM1, and stops
   immediately after the third `OUT`. As required by the
   [KVM run interface](https://docs.kernel.org/virt/kvm/api.html#the-kvm-run-structure),
   the monitor re-enters `KVM_RUN` with `immediate_exit` to complete pending
   I/O before reading registers or RAM. It requires `drain: "immediate_exit/EINTR"`,
   `checkpoint_rip: 276` (`0x114`), `checkpoint_rbx: 58` (`:`) and
   `checkpoint_ram_byte: 82` (`R` at `0x800`).
2. The in-memory `checkpoint_version: 1` encoding contains general and
   special registers, RAM and the serial prefix. `checkpoint_sha256` covers
   that encoding; `checkpoint_ram_sha256` covers the raw page. The monitor
   tears down the first VM and decodes the checkpoint independently for
   two sequential restores into fresh VMs. It checks register readback
   before continuing at the saved instruction.
3. Each entry in `forks` reports `input`, `serial`, `ram_byte`, `ram_sha256`,
   `rip` and `exit`. The guest reads the saved `R` and `:`, then reads one
   input byte and changes its case. Inputs `a` and `b` yield exactly `R:A`
   and `R:B`, storing 65 and 66 respectively at `0x801`. Both end with
   `exit: "hlt"` at `rip: 294`. The monitor checks each entire RAM page.

Only single-byte COM1 transfers in the x86 port I/O page are accepted.
Unexpected exits, including MMIO, fail the test. The vCPU mapping must be
page-aligned in size, between 8 KiB and 1 MiB. `--hold-ms N` pauses the
stopped original with its descriptors live for inspection (decimal 0–1000,
default 0). A four-second `SIGALRM` watchdog covers device access through
teardown. Signal termination, including the watchdog, can end the process
without JSON. The kernel then reclaims its mappings and descriptors.

This checkpoint is private to one invocation on one host. It covers only
the state used by this guest, with no interrupts, floating point, timers
or disk. It does not support Linux boot, migration or workload isolation.
`just test-kvm` requires real KVM and `/proc` access to the child CLI.

## Experimental direct Linux boot

Run `sangulum-engine kvm-boot --json` with `SANGULUM_VM_DIR` set to the canonical
absolute path of a private [boot bundle](firecracker.md#local-setup).
The monitor reads only `kernel` and `initrd`, checks the length and SHA-256
of the bytes it loads and accepts only the pinned Linux 5.10.271-no-acpi
ELF and initramfs. No `SANGULUM_HOME`, external VMM or disk image is needed.
The [self-test prerequisites](#experimental-direct-kvm-self-test) apply,
plus `/proc`, an in-kernel interrupt controller, PIT2 and extended CPUID.
`just test-kvm-boot` runs the real launch, invalid-image and interruption
tests against the compiled CLI.

The monitor loads four `PT_LOAD` ranges by physical address, zeroes their
memory tails and places the initramfs above the kernel in 96 MiB of RAM.
It enters the ELF's `startup_64` at `0x1000000` directly. The extra `0x200`
offset in the [64-bit boot protocol](https://docs.kernel.org/arch/x86/boot.html#the-64-bit-boot-protocol)
applies to a boot image, not this ELF entry. The monitor supplies a flat
GDT, identity paging, a zero page with an E820 map in RSI, and the same
command line as the reference guest:

```text
console=ttyS0 reboot=k panic=1 pci=off quiet rdinit=/init initcall_blacklist=i8042_init
```

The pinned 5.10.271-no-acpi kernel has a built-in `i8042_init` and supports
skipping named initcalls through kernel symbol lookup. This serial-only guest
has no keyboard or mouse, so both cold-boot paths skip that controller probe.
The x86 `reboot=k` reset path is independent of the input driver. Recheck
the initcall name and behavior before changing the kernel pin.

Only a complete `SG1 READY` line from the [guest](../guest/init.sh) enables
the five bytes `STOP\n` on COM1. The worker must see them consumed, then
observe the kernel restart message and the i8042 reset request. It tears
down the VM at that request instead of rebooting it. A premature reset,
triple fault or unexpected KVM exit fails the diagnostic. The guest never
mounts a workspace. There are no block or network devices, user commands,
Linux checkpoints or backend capabilities here.

Success returns `schema_version: 1`, `operation: "kvm-boot"`, `ok: true`,
`experimental: true`, `architecture: "x86_64"`, `api_version: 12`,
`vcpus: 1`, `memory_mib: 96`, the physical `entry`, `command_line`,
`kernel_sha256` and `initrd_sha256`. `serial: "SG1 READY"`, `serial_bytes`,
`stop_bytes: 5` and `exit: "i8042_reset"` describe the exchange. `ready_ns`
measures first run to readiness, `shutdown_ns` readiness to reset, and
`duration_ns` the supervised operation including loading and teardown.
`runs` counts `KVM_RUN` calls. Kernel warnings are not control frames.

The CLI supervises a short-lived copy of itself. The worker exits on client
loss. It checks a six-second and 200,000-exit budget between runs; a
ten-second alarm and twelve-second parent timeout also bound blocked runs.
Expect exit 1 with `kvm_timeout` on timeout, `kvm_unavailable` for unsupported
hosts, `vm_unavailable` for an unset bundle, `invalid_image` for a digest
mismatch or `io` for unreadable files. There is no fallback. Operands and
image overrides are usage errors (exit 2).

## Experimental direct disk witness

`sangulum-engine kvm-disk --json` uses the [direct Linux boot](#experimental-direct-linux-boot)
prerequisites and the pinned `mkfs` executable in `SANGULUM_VM_DIR`. It needs
Linux `memfd_create` and permission to execute the verified formatter and
access anonymous files through `/proc/PID/fd`. It takes no operands, disk
paths, images or user commands. It uses no state home, external VMM or
network device. `just test-kvm-disk` exercises this diagnostic on real KVM.

The host runs `mkfs` through the same file descriptor used to verify its
digest. The host must provide that executable's dynamic loader and runtime
libraries, including the Nix runtime paths used by the pinned build. A
missing loader can yield “No such file or directory” even when the file
exists. Failure to launch returns `kvm_unavailable`; a nonzero formatter
status returns `tool` with the status and any stderr. The three-second
formatter timeout returns `kvm_timeout`. The engine never substitutes a
system formatter.

The engine builds a 32 MiB ext4 fixture from an in-memory archive. Its
workspace contains a marker with value 41 and the C source from the
[TinyCC fixture](../fixtures/tiny/build.sh). The original bytes stay outside
the VM. Two independent anonymous files start with those bytes. The engine
boots one vCPU with 96 MiB of fresh RAM each time, using the shared arguments
plus `virtio_mmio.device=4K@0xc0001000:5`.

1. On each copy, require `SG1 READY` and an active block queue. Verify the
   guest command line, initial marker and source digest. Compile the program
   with value 42 on the left or 43 on the right, and update the marker.
2. Send a second command in the same VM to read the marker and execute the
   binary. Check the reply checksum, request, instance, sequence, status and
   exact output before sending `STOP`. Require the restart and reset sequence.
3. Read the marker directly from the backing file at the original offset.
   Cold boot again on that file and repeat the probe without rebuilding.
   Check the untouched sibling before use, the left disk after running the
   right and the original image by SHA-256. No CPU or RAM state is restored.

The monitor implements a restricted [virtio 1.2](https://docs.oasis-open.org/virtio/virtio/v1.2/virtio-v1.2.html)
device (sections 2, 4.2 and 5.2): modern MMIO, ID 2 and one split queue
of up to 128 descriptors. It requires `VERSION_1`, `VIRTIO_BLK_F_FLUSH`
and `VIRTIO_BLK_F_SIZE_MAX`. The 32-bit `size_max` at configuration offset
8 (MMIO `0x108`) is 1,048,576 bytes. Without `VIRTIO_BLK_F_SEG_MAX` the
[pinned Linux driver](https://raw.githubusercontent.com/torvalds/linux/v5.10/drivers/block/virtio_blk.c)
uses one data segment. Check `max_segment_size` and `max_segments` under
`/sys/block/vda/queue`; `max_sectors_kb` alone can be higher.

Direct chains use a 16-byte header, direction-checked data and a one-byte
status. Reads and writes use 512-byte sectors. The monitor independently
limits the sum of all data descriptors to 1 MiB per request and transfers
to 256 MiB per diagnostic boot. It validates each batch before transfer
and completes flushes only after `fsync`. The single vCPU stays stopped
through completion. Read-only data may reuse the same starting address
with different lengths; each occurrence counts. Ring, header, status,
shifted and writable overlaps fail.
These files survive guest restarts within the operation,
not worker exit or host power loss. This is a fixed diagnostic, not general
virtio conformance or a selectable backend.

JSON v1 reports `operation: "kvm-disk"`, `experimental: true`, guest sizing,
image hashes, `command_line`, `original_sha256`, `original_after_sha256`,
`left_sha256`, `right_sha256` and total `duration_ns`. Each of the four
`boots` records identifies the `branch` and whether it is the second cold
boot (`reboot`). It includes `serial`, ordered command outputs in `replies`,
the independently read `host_value`, `stop_bytes`, `exit`, `runs` and `io`
(MMIO exits, queue kicks, interrupts, acknowledgements, reads, writes,
flushes and byte counts). `ready_ns` measures first run to READY,
`shutdown_ns` last reply to reset, and `duration_ns` includes setup,
teardown and marker verification for that boot.

Each boot retains the direct run limits. The worker has a 30-second alarm
and the client a 32-second timeout. Invalid MMIO, queue and block requests
abort with `kvm_mmio`, `kvm_queue` or `kvm_block`. Missing disk evidence,
unexpected command results and failed I/O return `kvm_disk`, `guest_command`
or `kvm_io` (exit 1). The client never retries through another backend.

## Experimental direct Linux restore

`sangulum-engine kvm-restore --json` uses the [disk witness](#experimental-direct-disk-witness)
bundle, host prerequisites, boot arguments and single-vCPU configuration.
It accepts no operands, commands, snapshot paths or image overrides.
It runs locally without `SANGULUM_HOME`. This diagnostic does not register
a backend. Run `just test-kvm-restore` on a KVM host with permission to
inspect the worker's `/proc` descriptors.

The worker boots once, compiles and runs the fixture with value 41, and
writes an instance marker to `/tmp` in the initramfs. The pinned guest
checks for background children, syncs and unmounts the disk before replying.
After a complete, validated SG1 reply, the monitor leaves COM1 input empty.
It completes the last port operation with [KVM_RUN and immediate_exit](https://docs.kernel.org/virt/kvm/api.html#the-kvm-run-structure),
requires `EINTR`, and saves the stopped state. It requires a drained block
queue, balanced block interrupts and a successful backing-file flush.
It destroys the vCPU and VM before running another command.

Each continuation gets fresh private RAM, a new anonymous disk containing
the entire saved image, and a new VM. The two forks independently verify
the original `/tmp` marker, boot ID, executable hash, result and disk
marker before writing 42 and 43 respectively. Both updated images and
the original resume again without recompiling. One boot ID spans all
six commands, with a fresh host-generated instance and nonce per command.
The sequence is local to the lineage: 1, 2, 2, 3, 3, 2. A new READY or
an unexpected reset fails the operation. There is no cold boot retry.

### Full image contract

`kvm-x86_64-linux-full-v1` is an internal same-host format for the trusted
guest only. It binds a canonical JSON state record (at most 512 KiB) to
exactly 96 MiB of RAM and 32 MiB of disk via SHA-256. A separate digest
covers the state record. The monitor verifies lengths and digests before
restoring. The image contains bytes, not process pointers, mapped addresses
on the host or open file descriptors. The diagnostic retains no image
after exit; named `kvm` objects keep full generations in private storage.

- Require the same host boot ID, kernel and initrd pins, command line,
  single-vCPU CPUID configuration, ordered KVM MSR list, guest TSC
  frequency and VM-reported XSAVE2 length. The guest APIC ID is zero
  regardless of which host core runs the monitor. Limits are 256 CPUID
  entries, 1,024 MSR indices and 4,096 to 65,536 bytes of extended state.
- Capture general registers, SREGS2, debug registers, MP state, XCRs and
  XSAVE2 (including FP state), vCPU events with valid interrupt shadow,
  LAPIC, both PICs, IOAPIC, PIT2, KVM clock and all enumerated MSRs.
  Require full transfer counts and fresh readback before guest execution.
  Restore the saved virtual clock without adding the paused wall interval.
  Check clock, TSC, [virtual processor runtime and reference time](https://github.com/torvalds/linux/blob/master/arch/x86/kvm/hyperv.c)
  against the restore interval with a 10 ms margin. Other MSRs must match
  exactly. [KVM reloads PIT channels 1 and 2](https://github.com/torvalds/linux/blob/master/arch/x86/kvm/i8254.c);
  their load timestamps must fall inside the restore interval.
- Preserve UART registers and interrupt state, negotiated block features,
  queue geometry and the wrapping 16-bit index. Check both rings against
  RAM. Discard completed request data and reset per-command counters.
  The SG1 sequence cannot exceed 2,147,483,647. Each run retains the
  six-second, 200,000-run and 256 MiB transfer budgets. SG1 uses the
  shared 3,400-byte request payload and 8,192-byte per-stream limits.
  The six-step diagnostic's worker and client timeouts are 30 and 32 seconds.

**Trust boundary:** hashes detect corruption, not malicious replacements.
There is no snapshot import interface. RAM and disk can contain secrets.
Forking duplicates guest random-generator state, cached randomness,
credentials and other in-memory identities. Different host request IDs
do not reseed the guest. Keep these images private and do not rely on
independently generated guest secrets across restored siblings.

Success JSON includes the format, image sizing, boot inputs, discovered
`cpuid_count`, `msr_count`, `tsc_khz`, `xsave_bytes`, `drain`, `steps`
and supervised `duration_ns`. Each step reports the source and new state
hashes, RAM and disk hashes, state size, instance, boot ID, RAM marker,
sequence, executable digest and verified value. `runs` includes the drain.
`io` counts only that command's block activity. `prepare_ns` includes
input validation and copying; `machine_ns` includes VM setup, execution,
state capture and teardown; `save_ns` includes copying and encoding the
output image. `guest_ns` measures restored KVM clock progress; it is zero
on cold boot. `ready_ns` is zero on restores. Total time also includes
formatting and independent output checks.

Exit 1 includes `kvm_unavailable` for missing capabilities, `invalid_image`
for a digest failure, `unsupported_snapshot` for incompatible inputs and
`kvm_checkpoint` for rejected state, partial transfers or readback failures.
The disk witness errors also apply. Invalid arguments return exit 2.

## Checkpoints and replay (additive v1 operations)

```sh
sangulum-engine checkpoint trial-a --name tuned --json
sangulum-engine fork tuned --name another --json
sangulum-engine list --json
sangulum-engine diff dev another --json
sangulum-engine export dev another --output change.patch --json
sangulum-engine retain RUN_ID --name evidence --brief --json
sangulum-engine replay RUN_ID --name investigation --json
sangulum-engine gc --dry-run --json
sangulum-engine gc --collect --json
```

These commands use the same `SANGULUM_HOME`, `--json`, numeric schema version
and error envelope. All paths in file changes are workspace-relative.

- `checkpoint BRANCH --name BASE` seals the branch's **current** workspace
  and private roots in a new base. `source_id` records the originating branch,
  `parent_id` the preceding base. The branch stays editable and droppable.
  `source_run_id` is the latest run at checkpoint time, if any. `fork`
  accepts any named base. `list` returns `objects` with names, IDs, backends, kinds,
  lineage, workspace paths and run IDs. An in-progress replay is unpublished.
- `diff LEFT RIGHT` compares current workspaces, including direct edits.
  `diff BRANCH` compares with its parent. `changes` contains `{status,path}`
  pairs (Git status letters); `left` and `right` identify the endpoints.
  `export` takes the same operands plus **required** `--output FILE`. It
  writes a Git binary-capable patch to a new file outside engine state and
  reports `patch_path`. Review it with `git apply --check` at the left tree.
  Nothing is applied automatically. Neither operation exports private roots.
  Both compare file bytes, symlinks and executable bits, not empty directories
  or general filesystem metadata. An empty comparison writes an empty file.
  `diff` and `export` take no admission slot. `diff` compares inside the CLI.
  The helpers of `export` inherit shared leases on the catalog and both
  endpoints. If the CLI dies, both GC modes and conflicting operations such as
  `drop` return `busy` until the last helper releases its leases. Then
  `gc --dry-run` can list an abandoned export stage and `gc --collect` can
  remove it. GC leaves the external
  patch untouched. File existence alone does not confirm export success.
- `exec` captures a private copy **before** launching the command, including
  direct edits and all declared roots. `run.changes` describes changes made
  by the command, relative to its input, not to the base. Check `changes_error`
  before treating an empty array as no changes. To list the changes, the
  comparison does not read a file again when its metadata, including the
  status-change time, matches what it was before the command, and the file and
  every directory above it stayed unchanged while the input was copied. They
  only qualify if they are on the file system of the input directory and their
  status-change time is older than that of this directory, which was created just
  before. A later change must then give them another one. The shortcut also
  needs a reflinked input. Cloning writes pending data back first, so that a
  later write through an existing memory mapping is noticed too. After a full
  copy, the comparison reads every file. One kind of change can still be missing
  from the list: when another process has the kernel write into a shared mapping
  of a workspace file, for example with direct I/O or `process_vm_writev`, and
  this write starts before the input is cloned but ends later. The evidence digests always read every workspace and output file.
  `run.input_id` is the run UUID for a captured execution. The recipe is argv,
  workspace cwd, null stdin and the private-root policy. There is no inherited
  environment dump. Do not store credentials in captured files, arguments or
  output.
- `retain RUN_ID --name BASE` copies the input of a completed directory run
  into a read-only base without executing the command. Use it before dropping
  the source branch. This works for earlier runs as well as the latest.
  The new base keeps the original input and its parent base reachable through
  `gc`. Give each independent consumer its own name. Once the consumer is
  finished, review `gc --dry-run --expire BASE` before using `--collect`.
  Keeping the input costs one extra snapshot and retains private roots.
  Share references only with trusted clients using the same state directory.
  The result identifies the original branch as `source_id` and the input as
  `source_run_id`. The optional `retained` object records the original
  `result`, `exit_code`, `timed_out`, `clean_env`, `pass_env` variable names,
  `timeout_s` and `sandboxed`. Retention makes no claim about reproducibility.
  `run` is null. Use the original run ID for a separately authorized replay.
- `replay RUN_ID --name BRANCH` creates a fresh editable branch from that
  input and reruns the command. It returns the normal branch and new run,
  `replay_of` and `replay_status`: `reproduced_failure`, `reproduced_success`,
  `changed_outcome`, `insufficient_evidence` or `missing_environment`. A reproduced failure still
  exits with the command's nonzero status. Read the JSON before deciding.
  Commands use the current host environment. Setup, old runs without an input
  snapshot and interrupted runs cannot be replayed (`input_unavailable`).
  For directory `exec` and `replay`, the atomic name manifest containing
  the completed run commits the input. A captured recipe alone cannot
  authorize execution. If observation or publication fails before that
  point, an existing branch still shows `interrupted` and a new replay
  branch stays unpublished. Replay can return `busy` while checking a
  source branch with an active writer.
- `gc --dry-run` previews reclaimable data; `gc --collect` removes it.
  Drop an expired trial branch to release its inputs. Committed inputs
  remain replayable until collection. Named objects are retained by default.
  Add `--expire BASE` to either mode to request retirement of one unreferenced
  base. Descendant references and active operations prevent retirement.
  `candidates` lists reclaimable IDs and `collected` lists removed IDs.
  Both can include the UUID of an abandoned Firecracker or KVM generation
  on a retained branch. The current generation stays with its branch.

### Replay evidence

The original `run.argv` is retained. Replay treats a whole argv element as
a path if it equals the original absolute data directory or starts with
that directory followed by `/`. Only this leading prefix is relocated.
This includes the executable and paths with spaces. Embedded paths in
script text, `--option=PATH` and `KEY=PATH` are not rewritten. Use separate
path arguments, relative paths or the supplied environment variables; a
literal starting with the same directory prefix is treated as a path.
File contents are copied verbatim. Each replay has its own input, run ID
and logs. Inspect `run.summary` and `exit_code` for the actual command result.

`missing_environment` means the supervisor could not start the executable
(`launch_failed: true`). A process that actually returns 127 is a command
failure. A missing dependency inside a shell or a changed inherited variable
is visible only through the command's outcome. Otherwise:

- `insufficient_evidence`: either run lacks complete evidence. This includes
  older captures without tree digests, failed change enumeration and unreadable
  or unsupported entries. See `run.evidence_error` and `run.changes_error`.
  Inspecting an older replay also downgrades an unverified match.
- `changed_outcome`: complete evidence differs. The comparison covers exit
  status, `stdout_sha256`, `stderr_sha256`, workspace change paths/statuses
  and both tree digests below. Even a timestamp printed in a log can differ.
- `reproduced_success` or `reproduced_failure`: all evidence matches. This
  describes the initial replay even after later edits or executions.

Each completed `exec` and `replay` hashes two full post-command trees:
`run.workspace_sha256` for the workspace and `run.output_sha256` for
`SANGULUM_OUTPUT_DIR`. The lowercase SHA-256 digests cover relative paths,
file types, POSIX modes, empty directories, exact binary file bytes and
symlink target text without following links. Entry order, timestamps,
ownership, inode numbers and extended attributes are excluded. The private
Blood database, package and compiler caches, XDG cache and temporary root
are copied for replay but excluded from outcome hashing. Files written
inside either compared tree count regardless of their purpose.

The tree format starts with `sangulum-tree-v1` and a NUL byte. Visit the root
(empty relative path) then descendants in depth-first order, sorting each
directory by UTF-8 name bytes. Each record is
`<path_length>:<path><mode>:<size>:<payload>`, where lengths are byte
counts and all numbers are unsigned decimal. The
exact path bytes immediately precede the raw Linux `st_mode` number. Payload
is the file bytes, link text, or empty for a directory. Hashing is streamed
after `run.duration_ns` stops and is included in the operation's `duration_ns`.

### Retention

Named branches retain their run inputs; replays also retain the original
run, and checkpoints retain `source_run_id`. Retention alone does not
establish completion. Before removing a directory branch's name, `drop`
preserves a completion key with each committed input. It binds the source
and parent IDs, revision, archive, data path, run ID, argv, result and exit
code. If writing the keys fails, the name stays available; retry `drop`
after resolving the error. This also covers runs made by `replay`.

Older captures can use a matching completed run in a still-named source
branch. Dropping that branch with this version preserves the same proof.
An older capture whose source was already dropped without proof cannot be
distinguished from an interrupted publication and returns `input_unavailable`.
Reusing a branch name does not authorize runs from its previous owner.

A dropped branch loses its workspace and logs immediately.
Collection reclaims unreferenced inputs (including their completion keys),
abandoned patch staging directories and [verified VM stages](firecracker.md#recovery).
For example, preview retirement with
`gc --dry-run --expire tuned`, then use `gc --collect --expire tuned` to
retire it and collect other unreferenced data. Both require an idle catalog.
Dry-run skips pending cleanup. Collection and ordinary commands first recover
idle pending publications and deletions. Coordinate direct edits externally.

### Source identity

With `--rev`, `revision` names the resolved commit. `source_mode: "git_archive"` means `export-ignore`
can omit tracked files (including binaries), `export-subst` can rewrite
contents, and gitlinks do not include submodule contents. Local archive
attributes can change the export of the same revision. `source_limits` lists
these qualifications. `archive_sha256` identifies the actual tar stream
before setup and follows the lineage; it is empty for pre-M2 archives.

With `--working-tree` the report has `source_mode: "git_working_tree"`, and
`revision` is the commit the files are based on, not their content, and empty
for a repository without commits. The import
holds every tracked file as it is on disk, including staged and unstaged edits,
and every untracked file that Git does not ignore, including the caller's
global excludes. A listed path with a `.git` component or a file with more than
one hard link fails with `unsafe_path`. Deleted files, absent sparse-checkout files, files that are
now behind a symlinked directory and empty directories are left out. Submodules and untracked nested repositories stay
empty. A directory with files the outer repository tracks stays part of it,
even after a later `git init` there. Archive attributes such as `export-ignore`
do not apply. Modes are
reduced to executable or not. `archive_sha256` is a digest of the imported
paths, contents, executable bits and link targets. Replay checks the source
mode against the completed run and preserves it in the new branch.

Each file is opened without following links, and its real location is verified
before it is read. After copying, the files are listed and examined again, and
the import fails with `source_changed` when the paths to import or their
metadata differ from the first pass. Changes that leave the result alone, such
as staging, are accepted. This catches edits made while files are copied, but
it is not a file system snapshot. Each pass lists the files with several Git calls and then examines
them; a change that lands between those steps of one pass can go unnoticed,
and the result then matches the files after that change. Leave the checkout
alone while it is imported. Untracked files that are not ignored are copied into the
state directory, so check that no secrets are among them.

## Optional shared builds

```sh
sangulum-engine prepare --source . --rev HEAD --name first --recipe blood-v1 --package fixtures/hello --reuse observe --json
sangulum-engine prepare --source . --rev HEAD --name second --recipe blood-v1 --package fixtures/hello --reuse coalesce --json
sangulum-engine prepare --source . --rev HEAD --name warm --recipe blood-v1 --package fixtures/hello --reuse artifact --json
sangulum-engine fork warm --name trial --json
sangulum-engine exec trial --reuse observe --json -- blood --version
```

Ordinary `prepare`, `exec` and `replay` always execute their
commands. Add `--reuse observe` before `--` to count potential duplicates
without skipping a command. Command observations are estimates, never keys
for authorizing reuse. Only `prepare --recipe blood-v1` can share work.
It replaces the setup argv; do not combine it with `-- COMMAND`. It builds
one self-contained Blood package (`--package DIR`, default `.`, relative
to the imported workspace), with `--profile dev|release` (default `dev`)
and `--jobs N` (1–256, default `1`). Use the pinned development shell.

- `--reuse observe` (recipe default) always builds.
- `--reuse coalesce` shares only concurrent identical builds. Use a distinct
  base name per subscriber. Each gets an independent base and can `fork` it
  into a writable branch. Killing a subscriber releases its subscription.
- `--reuse artifact` also allows verified local immutable artifact hits.
- `--reuse verify` forces a fresh comparison with the stored artifact.

Read `work` in the JSON report. `work.status` is `observed`, `fresh`,
`built`, `joined`, `hit`, `verified` or `mismatch`. `reason` explains the
decision. `key` identifies the inputs; concurrent subscribers share `job_id`.
`executed` identifies the subscriber charged with a real execution.
`command_ns` is zero on hits and joins; their `run` is null and `runs`
is empty. `artifact_sha256` and `artifact_bytes` describe
the delivered `env.SANGULUM_OUTPUT_DIR/program`. Use the **fork's** output
directory when running it. `inspect` includes the base's original decision.
`work.tests_run` is always false for the recipe: run tests separately.

### Reusable inputs

`blood-v1` runs `blood --frozen build --dev -o ../program` (or `--release`)
with null stdin in a private copy of the selected package. Only the executable
is delivered. A successful build leaves the imported workspace unchanged.
For reuse, the manifest must match [the example](../fixtures/hello/package.blood)
after whitespace normalization, with its own package name and corresponding
`NAME.main`. One optional `version: "0.1.0"` field is allowed immediately
after `name` and before `toolchain`. Use three dot-separated ASCII decimal
integers in double quotes, with no leading zeros except `0`, signs, suffixes
or build metadata. The complete manifest is hashed: changing only the version
changes `inputs_sha256` and the reuse key.

No dependencies beyond bundled std, no workspace or enclosing
job package, no symlinks, no `@` or `extern` in Blood sources; `package.lock`
must be absent or `Lock { deps: [] }`. This conservative check can exclude
otherwise safe packages. Use ordinary commands for builds needing siblings,
extra flags, host configuration or arbitrary setup side effects.

The key is SHA-256 of a versioned, ordered JSON build description:

- `recipe`, Git revision and actual archive digest; `inputs_sha256` covers
  the entire imported tree including generated files, using the replay tree
  format. Uncommitted files are not imported.
- `package_dir`, `cwd` (`isolated-package-root`), ordered `argv`, platform
  (kernel, release and machine), immutable resolved tool identities and
  `dependencies_sha256` (bundled std identity plus lock digest or absence).
  `toolchain_sha256` fingerprints resolved Blood, Clang, env and sh paths.
  Their immutable Nix store identities include the toolchain closure.
  `SANGULUM_BLOOD_V1_PATH`, which the engine's pinned shell sets, must list
  the directory of each of the four tools. The order and further directories
  do not matter: the build gets only the directories of the tools as `PATH`.
- `environment_sha256` fingerprints the closed environment and private
  directory roles. `BLOOD_CC` and `PATH` select the tools above;
  `BLOOD_CPU=generic`, `BLOOD_TOOLCHAIN_AUTO=0`, `BLOOD_OFFLINE=1`,
  `BLOOD_JOBS`, `LC_ALL=C` and `SOURCE_DATE_EPOCH=1` are explicit.
  `HOME`, `BLOOD_DB`, `BLOOD_CACHE_DIR`, `BLOOD_PKG_CACHE`, `TMPDIR` and
  `XDG_CACHE_HOME` are fresh per job. Their random physical prefixes are
  deliberately not inputs. No other environment variables are forwarded.

`fresh` means no sharing or storage: `undeclared_inputs`, `mutable_toolchain`,
`unverified_toolchain`, `inputs_unavailable` or `recipe_disabled`. Missing
tools, unsafe paths and unreadable recipe inputs may instead fail preparation.
Other commands always run, even with a reuse policy. Observation fingerprints
for those commands include operation, revision, archive, workspace and argv;
they omit host state and private roots and cannot authorize a hit.

### Sharing, verification and retention

Every subscriber imports its own archive. Identical eligible builds overlap
at a shared job, with `no_active_job` or `key_absent` on a cold start.
The first subscriber to collect a result records the run. Others report
`concurrent_build` or `shared_build_failed`. A failed build returns nonzero
and publishes no base or artifact. Killing a subscriber drops only its lease;
the live worker cancels the command group when the last lease disappears.

If the worker dies without a result, subscribers receive `worker_lost`
(exit 1). A surviving compiler can finish writing its private job but cannot
publish a result, base or cached artifact. Its inherited locks protect the
job from GC and keep the key reserved for `coalesce`, `artifact` and `verify`.
An immediate replacement build may return `busy`; retry with an unpublished
name after the compiler stops. Explicit `verify` builds need the key to
themselves and cannot join or be joined. `observe` and ineligible builds
remain independent. With an idle catalog, `gc --dry-run` includes abandoned
job IDs and `gc --collect` removes those jobs and stale subscriptions.

Before a hit or eviction, the engine checks the metadata, mode, size and
digest of every published entry, including other keys. An absent key is a
miss. Valid entries can be evicted to meet the budget. Leftover `incoming`
and `discard` paths are unfinished publication or eviction work and are
cleaned separately. A `verified_artifact` hit also verifies the delivered
copy without rebuilding it.

Every eighth lookup and `verify` on a warm key require a fresh comparison
with `expected_sha256`. Interrupted comparisons remain pending. A match
reports `verified` / `sample_matched`; a differing or failed rebuild reports
`mismatch` / `sample_mismatch` or `sample_failed`. A missing, empty or
nonregular published program reports `mismatch` / `corrupt_artifact`.
A missing, nonregular or malformed record reports `mismatch` / `invalid_metadata`.

On a mismatch the engine disables `blood-v1` reuse for the whole state
root before clearing cached artifacts. The detecting request can still
deliver a successful fresh build. Later eligible requests retry interrupted
cleanup and report `fresh` / `recipe_disabled` without sharing or caching.
Previously delivered copies remain separate. Investigate before starting
with a new state root.

The cache is private to the state directory. `SANGULUM_CACHE_BYTES` sets the
executable payload budget (default 64 MiB; use one value across clients).
The limit applies during eligible `artifact` and `verify` operations.
Oversized builds report `byte_limit`. `cache_bytes` and `evicted_bytes`
count payload bytes. At most 256 entries are retained, evicting oldest
payloads first. An exclusive lock covers verification, copy, publication
and eviction. Scan time scales with cached bytes; compilation runs outside
the lock. Budgets exclude metadata, job scratch, imported objects, run
logs and replay inputs.

### Measurement

`duplicate_count` counts earlier matching executions or import-only
observations; `potential_saved_ns` estimates one duplicate using the first
command time (import time without a command). The 4,096 observation slots
compare full keys; collisions reset the estimate. Hits and joins add no
execution. `import_ns`, `hash_ns`, `copy_ns` and `storage_ns` cover import,
key and delivery checks, job/delivery copies and cache operations respectively.
`wait_ns` includes waiting for the worker and overlaps `command_ns`.
Use top-level `duration_ns` or wall time, not a sum of these fields.

After `just build`, `just measure` emits JSON comparing two serial and two
parallel observed builds against cold-then-warm artifacts and coalescing.
Each pair includes imports, hashing, storage, copies, two forks and two real
program checks. `net_saved_ns` is the matched baseline wall time minus the
measured wall time; it can be negative. This is a local sample, not a
prediction for other projects or machines.
