set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments

[private]
default:
    @printf '%s  ·  just <recipe>\n' "${PWD##*/}"
    @just --list --unsorted --list-heading ''

# ── Development ───────────────────────────────────────────────────────────────

# Run the CLI from source with arguments.
[group('Development')]
start *args:
    @blood --frozen run -- "$@"

# Compile the CLI to build/sangulum-engine.
[group('Development')]
build *args:
    @tools/build.sh "$@"

# Run Blood tests; accepts files and filters such as -k TEXT.
[group('Development')]
test *args:
    @blood --frozen test "$@"

# Format supported files with the pinned tools.
[group('Development')]
format:
    @tools/format.sh

# ── Checks ────────────────────────────────────────────────────────────────────

# Check formatting and the changelog, lint and run the unit tests.
[group('Checks')]
check:
    @tools/check.sh

# Exercise the compiled CLI with separate clients; run `just build` first.
[group('Checks')]
test-clients *args:
    @python3 -B tests/clients.py "$@"

# Run the checks, build the CLI, exercise it and evaluate the flake, as CI does.
[group('Checks')]
verify: check build test-clients
    @nix flake check --all-systems --no-write-lock-file .

# Compare observed, concurrent and cached builds with the compiled CLI.
[group('Checks')]
measure:
    @python3 -B tests/measure.py

# ── Virtual machines (x86-64 with KVM; run `just build` first) ────────────────

# Exercise the Firecracker backend with the boot bundle in SANGULUM_VM_DIR.
[group('Virtual machines')]
test-firecracker *args:
    @python3 -B tests/firecracker.py "$@"

# Run the same tests on the direct KVM backend; accepts --shared or --specific.
[group('Virtual machines')]
test-kvm-backend *args:
    @python3 -B tests/firecracker.py --kvm "$@"

# Check the serial self-test, which needs no boot bundle.
[group('Virtual machines')]
test-kvm *args:
    @python3 -B tests/kvm.py "$@"

# Boot the pinned Linux kernel and check its shutdown.
[group('Virtual machines')]
test-kvm-boot *args:
    @python3 -B tests/kvm_boot.py "$@"

# Check private disks and fixed guest commands across cold boots.
[group('Virtual machines')]
test-kvm-disk *args:
    @python3 -B tests/kvm_disk.py "$@"

# Check full Linux checkpoints and their independent continuations.
[group('Virtual machines')]
test-kvm-restore *args:
    @python3 -B tests/kvm_restore.py "$@"
