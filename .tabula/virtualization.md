# Linux guests

The [CLI contract](../docs/cli-v1.md) describes `--backend firecracker`
and experimental `--backend kvm`. Named operations inherit the backend
and can assert it explicitly. A failed restore never dispatches a host command.

## Shared generations

[VM storage](../src/vm.blood) checks pins and stopped generations, reports
capabilities and stages a fresh private disk. [Snapshots](../src/snapshot.blood)
copy state, RAM and disk offline. [Publication](../src/storage.blood)
switches the name after generation and log checks. An engine error discards
the stage; a completed command on a branch commits even on nonzero exit.
The next execution prunes abandoned generations. Only log paths are host
paths. Neither monitor accepts external snapshot inputs.

## Guest protocol

The [offline packer](../guest/setup.py) includes the [worker](../guest/init.sh)
in a deterministic initramfs. Both cold boots use `linux_arguments()` in
[VM storage](../src/vm.blood) to skip the keyboard probe. The worker syncs
and unmounts before replying. [SG1](../src/guest.blood) binds literal
argv and binary output to instance, request and sequence and records runs.
[Protocol tests](../src/guest_tests.blood) reject malformed responses.
Restores retain the kernel, RAM and entropy. Use trusted inputs only.

## Firecracker

The [reference setup](../docs/firecracker.md) includes Firecracker and
`setpriv`. The [adapter](../src/firecracker.blood) uses a private Unix
socket, relative drive path, serial pipes and a full paused snapshot per
command. It retries transient initial connects before sending the first
request and separates Firecracker logs from the guest serial stream.

## Direct KVM

[Blood](../src/kvm_abi.blood) binds [ioctls and memory](../native/kvm.c).
The [supervised worker](../src/linux_boot.blood) owns the profile probe,
parent-death signal, watchdog and teardown. It checks the writer, staging
directory and published generation before resuming. The [loader](../src/linux_loader.blood)
checks pins. [CPU setup](../src/linux_cpu.blood) enters long mode on cold
boot. [COM1](../src/linux_serial.blood) gates cold commands on READY.

[Full images](../src/linux_image.blood) bind drained SG1 devices, RAM,
disk and [KVM state](../src/linux_state.blood) to one host boot. Named
execution streams RAM into anonymous memory and writes a new full image
after the VM closes. The [MMIO device](../src/virtio_mmio.blood) requires
`VERSION_1`, `SIZE_MAX` and `FLUSH` at negotiation and restore. It exposes
the [queue](../src/virtio_queue.blood) request bound as the 1 MiB segment
limit; the pinned guest uses one data segment. The stopped vCPU cannot
change data while the monitor handles a batch. Repeated read-only prefixes
count separately; writable aliases fail. [Device tests](../src/virtio_tests.blood)
cover DMA bounds. [Linux tests](../src/linux_tests.blood) cover framing,
time checks, register counts and corruption.

## Opt-in verification

`just test-firecracker` and `just test-kvm-backend` run [shared clients](../tests/firecracker.py)
for parallel cold starts, concurrent restores, checkpoint lineage, rollback,
client loss and [TinyCC builds](../fixtures/tiny/build.sh).
The direct gates also exercise a three-file bundle, stalled workers,
guest queue limits, large writes and restored reads, 16-bit ring wrap,
transfer-budget rollback and committed guest disk-full errors.

The [self-test](../src/kvm.blood) drains I/O before two restores; see
[bounds](../src/kvm_tests.blood) and [hardware tests](../tests/kvm.py).
[Linux boot checks](../tests/kvm_boot.py) cover shutdown. The
[disk witness](../src/linux_disk.blood) uses pinned host `mkfs` for
[private writes](../tests/kvm_disk.py). The [six-step witness](../src/linux_restore.blood)
checks RAM and disk forks; `just test-kvm-restore` verifies
[independent backing files](../tests/kvm_restore.py).
