set shell := ["bash", ".githooks/just-shell"]
set positional-arguments

[private]
default:
    @printf '%s  ·  just <recipe>\n' "${PWD##*/}"
    @just --list --unsorted --list-heading ''

# ── Setup ─────────────────────────────────────────────────────────────────────

# Install Git hooks after reviewing existing configuration.
[group('Setup')]
hooks:
    @python3 .githooks/setup.py

# Inspect setup and check prerequisites without running checks.
[group('Setup')]
doctor:
    @python3 .githooks/checks/doctor.py

# Check the freshness of the project guide.
[group('Setup')]
tabula-check:
    @tabula check .

# Find guide sections for a repository-relative file.
[group('Setup')]
tabula-context path:
    @tabula context . --files "./$1" --max-bytes 4000

# Refresh the local Tabula table and open it in a browser.
[group('Setup')]
tabula-view:
    @tabula view . --open

# ── Development ───────────────────────────────────────────────────────────────

# Run the local CLI with arguments.
[group('Development')]
start *args:
    @blood --frozen run -- "$@"

# Run Blood tests, optionally passing filters or --list.
[group('Development')]
test *args:
    @blood --frozen test "$@"

# Compile the native CLI to build/sangulum-engine.
[group('Development')]
build *args:
    @mkdir -p build
    @stage=$(mktemp -d build/.sangulum.XXXXXXXX); trap 'rm -rf -- "$stage"' EXIT; blood --frozen build -o "$stage/sangulum-engine" "$@"; mv -Tf -- "$stage/sangulum-engine" build/sangulum-engine

# Exercise the compiled CLI with separate clients after just build.
[group('Development')]
test-clients *args:
    @python3 tests/clients.py "$@"

# Exercise the Firecracker reference backend with a local boot bundle.
[group('Development')]
test-firecracker *args:
    @python3 -B tests/firecracker.py "$@"

# Exercise the experimental direct Linux backend with the same VM fixtures.
[group('Development')]
test-kvm-backend *args:
    @python3 -B tests/firecracker.py --kvm "$@"

# Exercise the experimental direct serial diagnostic on real x86-64 KVM.
[group('Development')]
test-kvm *args:
    @python3 -B tests/kvm.py "$@"

# Boot the pinned Linux kernel directly on x86-64 KVM and check serial shutdown.
[group('Development')]
test-kvm-boot *args:
    @python3 -B tests/kvm_boot.py "$@"

# Verify private virtio block writes and fixed guest commands across cold boots.
[group('Development')]
test-kvm-disk *args:
    @python3 -B tests/kvm_disk.py "$@"

# Verify full same-host Linux checkpoints and independent KVM continuations.
[group('Development')]
test-kvm-restore *args:
    @python3 -B tests/kvm_restore.py "$@"

# Compare observed, concurrent and cached builds using the compiled CLI.
[group('Development')]
measure:
    @python3 tests/measure.py

# ── Checks ────────────────────────────────────────────────────────────────────

# Run fast checks. Local checkflow installations can also pass --json.
[group('Checks')]
check *args:
    @just _checks fast "$@"

# Run the full project checks.
[group('Checks')]
verify *args:
    @just _checks full "$@"

[private]
_checks profile *args:
    @if [[ -f .githooks/checks/config.json ]] && command -v checkflow >/dev/null; then exec checkflow "$@"; fi; \
      if (( $# > 1 )); then echo "Check options require a local checkflow setup." >&2; exit 2; fi; \
      just "_$1"

[private]
_fast: fmt-check
    statix check .
    deadnix --fail .
    blood --frozen check
    blood --frozen lint
    just test

[private]
_full: _fast
    just build
    just test-clients
    nix flake check --all-systems --no-write-lock-file .

# ── Formatting ────────────────────────────────────────────────────────────────

# Format supported repository files using pinned tools.
[group('Formatting')]
fmt:
    @python3 .githooks/checks/format.py write default

# Check formatting without changing files.
[group('Formatting')]
fmt-check:
    @python3 .githooks/checks/format.py check default
