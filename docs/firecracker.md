# Firecracker reference backend (CLI v1)

Opt in on Linux x86-64 with local read/write KVM access. Use only trusted
archives, commands, guest tools and local state. There is no guest network,
host filesystem share or host command fallback. The directory backend remains
the default. No daemon is needed.

## Local setup

Use the development shell for `just build`. In the engine checkout, set
`FC` and `KERNEL` to local files:

- The extracted `firecracker-v1.19.0-x86_64` from the
  [upstream release](https://github.com/firecracker-microvm/firecracker/releases/tag/v1.19.0).
  The x86-64 archive SHA-256 is
  `400ed33374acad0ab938d0462bfcc4b86a972ea0ae36c8caaab2cf9dc9df5d4a`.
- The [5.10.271 no-ACPI x86-64 ELF](https://s3.amazonaws.com/spec.ccfc.min/firecracker-ci/20261223-b7cee793f541-0/x86_64/vmlinux-5.10.271-no-acpi),
  SHA-256 `c16e66f1faa4f248c99073298b8e80eecedaf2d6269729a74fb503f2f5c0f37a`.

If the locked tools are missing, you can build them first from cached
inputs. Omit `--offline` only if you want Nix to fetch missing inputs.

```sh
nix build --offline --no-link --inputs-from . \
  'nixpkgs#pkgsStatic.busybox' 'nixpkgs#pkgsStatic.tinycc.out' \
  'nixpkgs#e2fsprogs.bin' 'nixpkgs#util-linux.bin' --print-out-paths
```

The following offline example resolves **already present** outputs from
the project's locked nixpkgs. Keep the corresponding store closures available
on this host: `mkfs.ext4` and `setpriv` are host tools, not guest binaries.
The [packer](../guest/setup.py) checks the individual hashes, builds a
deterministic `newc` initramfs with [the worker](../guest/init.sh), static
BusyBox and static TinyCC, and copies a host `tcc` for comparison. No image
mounting, network setup or privileged helper is needed. Use a new canonical
absolute destination outside the checkout and separate from engine state.

```sh
work=$(mktemp -d)
export SANGULUM_HOME="$work/state" SANGULUM_VM_DIR="$work/boot"
pin() { nix eval --offline --inputs-from . --raw "nixpkgs#$1.outPath"; }
BUSYBOX=$(pin pkgsStatic.busybox)/bin/busybox
TCC=$(pin pkgsStatic.tinycc.out)/bin/tcc
MKFS=$(pin e2fsprogs.bin)/bin/mkfs.ext4
SETPRIV=$(pin util-linux.bin)/bin/setpriv
python3 guest/setup.py --out "$SANGULUM_VM_DIR" --firecracker "$FC" \
  --kernel "$KERNEL" --busybox "$BUSYBOX" --tcc "$TCC" \
  --mkfs "$MKFS" --setpriv "$SETPRIV"
sangulum-engine capabilities --backend firecracker --json
just test-firecracker
```

`capabilities` reports `backend`, `available`, `reason`, and four support
flags. The Firecracker probe checks platform, private bundle path, file
types, executable bits, pinned hashes and read/write access to `/dev/kvm`.
It does not launch a VMM or check CPU compatibility. Directory reports only
`filesystem_snapshot`; Firecracker also reports `memory_snapshot`,
`process_resume` and `hardware_isolation`. These describe the backend even
when `available` is false. The probe does not test the state filesystem.
For branch execution on either VM backend, use a local filesystem supporting
Linux `O_TMPFILE` and `linkat` through `/proc/self/fd`. Use the opt-in suite
for a real boot and restore test.

## Client example

```sh
build_script=$(cat fixtures/tiny/build.sh)
sangulum-engine prepare --backend firecracker --source . --rev HEAD --name boot --json \
  -- sh -ec "$build_script" build 41
sangulum-engine fork boot --name trial --json
sangulum-engine exec trial --backend firecracker --json -- sh -ec "$build_script" build 42
sangulum-engine checkpoint trial --name saved --json
sangulum-engine inspect saved --json
sangulum-engine drop trial --json
```

Use the same literal argv on a directory branch with `PATH="$SANGULUM_VM_DIR:$PATH"`
on the CLI invocation. The [fixture](../fixtures/tiny/build.sh) generates
freestanding C, compiles a static x86-64 `_start` and checks its exit value.
Check exit 0 and `result=42` in the host `run.stdout_path`. For a cold
measurement use the setup command on `prepare`. For a resumed measurement
fork a prepared base and run `exec`. Include fork time when comparing end
to end. `--backend` on named operations is an optional assertion; use it on
`exec` to reject a branch of the wrong kind. Without it, the name determines
the backend. VM `workspace_path` and `env` paths are **guest-only**.

Each successful preparation and each completed VM command leaves a stopped,
quiescent full checkpoint (device and CPU state, RAM and private ext4 disk).
`fork` and `checkpoint` copy that checkpoint offline. The next `exec`
resumes it, sets the guest hostname and `SANGULUM_INSTANCE_ID` to the new
object ID, then runs the requested literal argv with null stdin. Use unique
names. `--copy full` forces a full fork; `copy_mode` reports the actual copy.
`copy_mode` on `exec` describes the new private working disk, independently
of the fork mode. `run.duration_ns` measures the serial exchange, including
mount, command, sync and unmount. Top-level `duration_ns` includes engine
validation, snapshotting and teardown.

The [conformance suite](../tests/firecracker.py) prints JSON measurements
for one checked build on each backend via `prepare` and via `fork` + `exec`.
`first_correct_ns` is client elapsed time through reading and verifying the
logs. Fork measurements exclude creating the reusable base. The tests use a
fresh clone of local HEAD and pass the same script text as argv in all cases.
These are samples, not a speed guarantee.

## Dependent edits

Choose the point you need to recover from on either VM backend:

- **Fresh start:** `prepare` for a new revision, changed boot inputs or a
  clean one-off build. A single command can run during preparation.
- **Independent alternatives:** `fork` the same base for each trial. To
  reuse a checked branch result, `checkpoint` it first, then fork that base.
- **Dependent steps:** use separate `exec` calls if you need to see a
  result, decide the next edit or recover between steps. Each completed
  call replaces the branch checkpoint. Use `checkpoint` to keep an older
  version by name before continuing.
- **Fixed sequence:** if the steps are known up front and safe to repeat
  together, one bounded `exec` avoids restoring and snapshotting between
  edits. The first result is only available to the client at the end.

From the engine checkout, use fresh names and the matching `firecracker`
or `kvm` bundle. Stop on any failure. This fixed script checks the previous
executable, RAM and disk before each [build and run](../fixtures/tiny/build.sh).
Pass only the expected values, never arbitrary or model-generated commands.

```sh
backend=firecracker
sangulum-engine prepare --backend "$backend" --source . --rev HEAD --name seed --json \
  -- sh -ec 'sh fixtures/tiny/build.sh 41; echo 41 >/tmp/ram; echo 41 >disk'
sangulum-engine fork seed --name edits --json
sangulum-engine exec edits --backend "$backend" --json -- sh -ec '
  for expected in "$@"; do
    previous=0
    ./tiny || previous=$?
    test "$previous" = "$expected"
    test "$(cat /tmp/ram)" = "$previous"
    test "$(cat disk)" = "$previous"
    next=$((previous + 1))
    sh fixtures/tiny/build.sh "$next"
    echo "$next" >/tmp/ram
    echo "$next" >disk
  done' edit 41 42
```

Check exit 0, `vm.sequence: 2` and both lines (`result=42`, `result=43`)
in `run.stdout_path` before dropping `edits`. To publish 42 before starting
43, use two `exec` calls on a fresh fork, first ending in `edit 41`, then
`edit 42`. Check each response; the final sequence is 3.

The group shares one command's time, I/O and output limits. It has one
publication point, **no per-edit recovery** and no running VM between calls.
Cancellation before publication leaves the previous checkpoint. A normal
nonzero guest exit **commits partial effects**, even with `sh -e`. Inspect
the branch after a lost response before [retrying](#recovery).

## Snapshot and execution contract

- New preparations use the [shared Linux command line](cli-v1.md#experimental-direct-linux-boot)
  to skip the absent keyboard controller's `i8042_init` probe. Firecracker
  appends device arguments. Restoring a full snapshot resumes its running
  kernel with its original command line, including on snapshots made before
  this change. Forks and checkpoints retain that boot state. Prepare a new
  base to use the updated arguments.
- One vCPU, 96 MiB RAM, 32 MiB raw ext4 disk **including** filesystem
  overhead. Keep the Git archive and build small. The host imports the
  archive and populates the image with `mkfs.ext4 -d`. No host mount,
  share, NIC, vsock, host environment forwarding or guest package manager.
  The guest runs as root. Use trusted Git configuration (including archive
  filters), host tools and foreground commands only. There is no jailer,
  resource accounting service or protection from a malicious local owner.
- The VMM has a private working directory and serial pipes. Each attempt
  has its own Unix API socket and diagnostic file under the object's private
  logs, outside the snapshot. Firecracker logs and stderr share that file
  and stay separate from the UART.
  Cold boot and restore allow up to three seconds for the initial connection,
  retrying only transient socket errors while the VMM is alive. The first
  request uses that connection. Sent requests are never replayed. A failed
  connection reports the API endpoint and errno.
  The worker reads a checksummed line with a fresh request ID, instance ID
  and individually base64-encoded argv elements. It executes in
  `/data/workspace` with `PATH=/bin`, `HOME=/tmp` and private roots in
  `/data`. Shell syntax requires an explicit `sh -c`. Output is captured
  separately from control messages. A reply must match the request, instance,
  next sequence and checksum. These are framing checks, not authentication.
- Each exchange allows 3,400 bytes before the request checksum, 8,192
  bytes per output stream, and 15 seconds for a reply. This is a small
  serial reference worker, not a general build environment. Commands
  leaving child processes or a busy filesystem cannot be checkpointed.
  Nonzero command exits are recorded and checkpointed on branches. A failed
  preparation publishes nothing. `run.stdout_path` and `run.stderr_path`
  refer to host files; read them before `drop`.
- The worker syncs and unmounts the disk before replying. The engine pauses
  the VM, creates a **Full** snapshot, resumes only to request `reboot -f`,
  and waits for Firecracker to exit before publication. The drive is named
  `disk` relative to the VMM working directory, so each restore opens its
  own copy. Full copies and filesystem reflinks have independent inodes.
  No VM stays running between operations.
- `vm` contains `format: "fc-1.19.0-v13-full-x86_64"`, `generation` (UUID),
  `stopped: true`, `memory_mib`, `sequence`, `kernel_sha256`, `initrd_sha256`,
  `state_sha256`, `ram_sha256` and `disk_sha256`. The sequence starts at 1
  even without setup. `SANGULUM_SEQUENCE` advances inside the resumed worker.
  Process resume covers that worker and guest OS, not arbitrary services.
  IDs and hostnames change per branch; kernel boot ID, disk UUID, entropy
  state and other RAM contents can be duplicated. Do not fork secrets.
- Use only engine-created local snapshots on the same compatible host.
  `inspect`, `checkpoint`, `fork` and `exec` validate the declared format,
  generation, file types, sizes and digests. Execution also checks the
  pinned bundle and Firecracker's reported snapshot version `v13.0.0`.
  The hashes detect corruption, not a forged manifest. No snapshot import,
  migration or portability guarantee. VM runs have log hashes but no
  directory tree evidence, captured replay input, diff, export or build reuse.

## Recovery

Each `exec` writes a new generation and atomically replaces the named
manifest after a successful snapshot and shutdown. Engine errors and
interrupted writes before publication leave the previous generation
authoritative. On cold boot and restore, the launcher arms a parent-death
signal and checks the original CLI is still its parent before executing the
pinned `setpriv` and VMM with new privileges disabled. This also applies
when project limits are off. Publication can succeed even if the client
loses the response. Check `vm.sequence`, `vm.generation` and the last run
before deciding whether to repeat a command. Nonzero guest exits commit.

For either Firecracker or direct KVM, let controllers exit and stop other
clients. Keep the same `SANGULUM_HOME` and limits. For a branch named `trial`:

```sh
sangulum-engine inspect trial --json
sangulum-engine limits --json
sangulum-engine gc --dry-run --json
# Review all candidate IDs before collecting project-wide garbage.
sangulum-engine gc --collect --json
sangulum-engine limits --json
sangulum-engine inspect trial --json
```

Both GC modes require an idle catalog and can return `busy` while writers
still hold leases. The preview lists the abandoned generation UUID in
`candidates`; collection rechecks ownership and reports removed IDs in
`collected`. No `--expire` is needed. Verify the current generation is
unchanged and `observed_bytes` has fallen. Retry only if the intended
command did not commit. An already admitted `exec` can perform the same
branch cleanup, but a leftover image can itself prevent admission.

The branch's private transition record identifies the old and staged
generations. It records each anonymous output's identity before linking it
into the stage and records the intended read-only transition before changing
permissions. GC validates the published image, then removes only the other
recorded generation. It never infers ownership from a UUID or filename alone.
Unrecorded directories, including leftovers from older engines, are
retained. A damaged record, unexpected component, replaced file or failed
image check stops recovery. Keep the state private: in-place writes to a
still-writable disk cannot be distinguished from guest writes by identity.
Do not edit generation files or the transition record.

An interruption before the initial record can leave an empty directory.
An interrupted controller can leave a small log and an inactive socket.
These still count toward storage. GC leaves them alone; `drop` removes the
entire branch including leftover diagnostics. Normal CLI recovery reclaims
pending unpublished objects. This covers process interruption, not power
failure.

For bad images or an incompatible host, stop using that checkpoint and
prepare a new base from the trusted revision and pinned bundle. Do not edit
hashes or redirect disk paths. Retire branches with `drop`; use
`gc --dry-run --expire BASE`, then `gc --collect --expire BASE` for an
unreferenced base, starting with the newest descendants. If metadata is
unreadable, preserve the old state separately and start with a fresh
`SANGULUM_HOME`.
