# Security policy

## Reporting a vulnerability

Use **Security → Report a vulnerability** on the project's GitHub page.
If that option is missing, open an issue asking for a private reporting
channel. Keep the details private until a maintainer provides one.

Include the revision, operating system, tool versions, impact and the
smallest example that reproduces the problem. Remove credentials, private
paths and proprietary sources. Please avoid public reproduction steps or
pull requests while a report is under review.

## Scope

During pre-release development, fixes target the latest commit on `main`.

Only run workloads you trust. No backend is a boundary against hostile code.

- By default, a command runs with your user privileges. It inherits your environment,
  including any tokens in it, and can reach your files and the network. A fork is a copy of a
  directory and isolates nothing.
- With [`--sandbox`](docs/cli-v1.md#sandbox), a command only sees its own fork, a private `/tmp`, `/proc`
  and `/dev`, read-only system directories such as `/usr`, `/etc` and `/nix/store`, and what you add with
  options such as `--allow-read`, `--allow-net` and `--pass-env`. Keep checkouts and secrets out of the
  system directories. The command shares the host kernel, without a seccomp filter or resource limit.
- The [VM backends](docs/firecracker.md) run commands as root in a guest without network or host shares.
  They have no jailer. Restored guests share identities and random-generator state.

Please report a command that reaches something its mode is documented to hide.

Keep the [state directory](docs/cli-v1.md#state-directory) private and outside all checkouts. It holds copies of
workspaces, logs and guest memory. Do not pass secrets in arguments, because
the engine records them.
