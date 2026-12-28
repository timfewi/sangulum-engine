# Linux guests

The [CLI contract](../docs/cli-v1.md) describes `--backend firecracker`
and experimental `--backend kvm`. Named operations inherit the backend
and can assert it explicitly. A failed restore never dispatches a host command.

## Shared generations

[VM storage](../src/vm/backend.blood) checks pins and stopped generations, reports
capabilities and stages a fresh private disk. [Snapshots](../src/storage/snapshot.blood)
copy state, RAM and disk offline. [Publication](../src/storage/objects.blood)
switches the name after generation and log checks. A completed command on
a branch commits even on nonzero exit. Only log paths are host paths.
Neither monitor accepts external snapshot inputs.
With [project admission](../src/execution/admission.blood), charge the new generation
alongside the old one before copying or running. Controllers inherit the
slot; offline forks also reserve a full image.

The branch-local `vm-transition` record binds both generation UUIDs,
manifest hashes and component identities to one object. Record an anonymous
file's identity before linking it into the stage. While a link is pending,
accept only the original inventory or that exact addition. Record sizes,
identities and modification times before changing state and RAM to read-only;
seal the inventory before publication. The name manifest decides which
generation survives a lost client. Rollback,
admitted execution and [idle GC](../src/storage/catalog.blood) use the same checks.
GC holds the exclusive catalog and probes both branch leases. Revalidate the
published image, record removal intent and unlink only verified components
through a pinned directory. Resume interrupted removal from the remaining
subset. Unknown UUID paths are never evidence of ownership. See the
[recovery workflow](../docs/firecracker.md#recovery) for both monitors.

## Guest protocol

The [offline packer](../guest/setup.py) includes the [worker](../guest/init.sh)
in a deterministic initramfs. Both cold boots use `linux_arguments()` in
[VM storage](../src/vm/backend.blood) to skip the keyboard probe. The worker syncs
and unmounts before replying. [SG1](../src/vm/guest.blood) binds literal
argv and binary output to instance, request and sequence and records runs.
[Protocol tests](../src/vm/guest_tests.blood) reject malformed responses.
Restores retain the kernel, RAM and entropy. Use trusted inputs only.

## Firecracker

The [reference setup](../docs/firecracker.md) includes Firecracker and
`setpriv`. On cold boot and restore the [launcher](../src/main.blood)
arms the parent-death signal and checks the expected CLI PID before
replacing itself with pinned `setpriv` and Firecracker. Disk preparation
and Firecracker inherit runner leases even without admission limits.
The [adapter](../src/vm/firecracker.blood) uses a relative drive path, serial
pipes and a full paused snapshot per command. It retries transient connects
before the first request. The API socket and VMM log live under per-attempt
private logs. Only the live client cleans these up after shutdown; interrupted
attempts can leave diagnostics until branch removal.

## Direct KVM

[Blood](../src/vm/kvm/abi.blood) binds [ioctls and memory](../native/kvm.c).
The [supervised worker](../src/vm/kvm/linux/boot.blood) owns the profile probe,
parent-death signal, watchdog and teardown. It checks the writer, staging
directory and published generation before resuming. The [loader](../src/vm/kvm/linux/loader.blood)
checks pins. [CPU setup](../src/vm/kvm/linux/cpu.blood) enters long mode on cold
boot. [COM1](../src/vm/kvm/linux/serial.blood) gates cold commands on READY.

[Full images](../src/vm/kvm/linux/image.blood) bind drained SG1 devices, RAM,
disk and [KVM state](../src/vm/kvm/linux/state.blood) to one host boot. Named
execution streams RAM into anonymous memory and writes a new full image
after the VM closes. Link the complete state only after binding both RAM
and disk digests. The [MMIO device](../src/vm/kvm/virtio/mmio.blood) requires
`VERSION_1`, `SIZE_MAX` and `FLUSH` at negotiation and restore. It exposes
the [queue](../src/vm/kvm/virtio/queue.blood) request bound as the 1 MiB segment
limit; the pinned guest uses one data segment. The stopped vCPU cannot
change data while the monitor handles a batch. Repeated read-only prefixes
count separately; writable aliases fail. [Device tests](../src/vm/kvm/virtio/virtio_tests.blood)
cover DMA bounds. [Linux tests](../src/vm/kvm/linux/linux_tests.blood) cover framing,
time checks, register counts and corruption.

## Opt-in verification

`just test-firecracker` and `just test-kvm-backend` run [shared clients](../tests/firecracker.py)
for parallel cold starts, concurrent restores, checkpoint lineage, rollback,
client loss, live capacity and image limits, and [TinyCC builds](../fixtures/tiny/build.sh).
The [dependent edits example](../docs/firecracker.md#dependent-edits)
uses one publication per `exec`. The tests check guest sequences, partial
effects on nonzero exit and the restored executable, RAM and disk after
checkpointing and dropping the source branch.
Both suites interrupt publication on each side of the name switch and
exercise idle collection, damaged images, substituted paths, retry at the
original disk limit and expiry. Inotify, pidfds and child subreaping cover
controller launch, snapshot creation, permission changes and client loss.
The direct gates also exercise a three-file bundle, stalled workers,
guest queue limits, large writes and restored reads, 16-bit ring wrap,
transfer-budget rollback and committed guest disk-full errors.

For shorter runs, use `just test-kvm-backend --shared` and
`just test-kvm-backend --specific` as in the [quickstart](../README.md#local-vm-forks).
The test runner partitions unittest discovery on `Kvm` into inherited
methods and methods declared on `Kvm`. Each flag stands alone. With neither
flag, the full suite and named unittest selections still work.

The [self-test](../src/vm/kvm/machine.blood) drains I/O before two restores; see
[bounds](../src/vm/kvm/machine_tests.blood) and [hardware tests](../tests/kvm.py).
[Linux boot checks](../tests/kvm_boot.py) cover shutdown. The
[disk witness](../src/vm/kvm/linux/disk.blood) uses pinned host `mkfs` for
[private writes](../tests/kvm_disk.py). The [six-step witness](../src/vm/kvm/linux/restore.blood)
checks RAM and disk forks; `just test-kvm-restore` verifies
[independent backing files](../tests/kvm_restore.py).
