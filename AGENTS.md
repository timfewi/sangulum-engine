# Sangulum Engine

Keep the engine local and independent of model providers. Put tuning policy
and hosted integrations in clients. Treat workspace copies and VM isolation
as distinct capabilities.

## Blood

Load the `blood` skill before working on Blood code, manifests, or diagnostics.
If skill discovery is unavailable, read [.agents/skills/blood/SKILL.md](.agents/skills/blood/SKILL.md).
Its `examples/` and `references/` are upstream resources, not project sources
or tests. Keep the vendored directory intact and update its source revision
and license together when refreshing it.

## Repository

Read the README, `.tabula/ENTRY.md` and `.githooks/checks/config.json` before editing.
Inspect staged and unstaged changes. Preserve other contributors' work and
coordinate shared checks when several agents work in the same checkout.
Keep credentials, personal data and generated runtime files out of Git.

## Project knowledge

Use the Markdown guide directly when Tabula is unavailable. With Tabula,
run `just tabula-check` and use `just tabula-context PATH` for relevant
sections. Run `tabula doctor .` to diagnose missing files and broken links.

Keep setup in the README and document architecture decisions, behavior and
ownership in the guide with links to their sources. Review affected sections
after edits. A new clone has no local baseline. Review all cards before the
first `tabula update .`. After review, update the baseline and confirm with
`just tabula-check`. Never refresh hashes just to clear a warning.

If Ichnora is configured, verify the project and worktree with `ichnora status`
or `memory_status` before recalling or recording decisions. Check recalled
claims against source. Skip memory when unavailable or scoped elsewhere.

## Verification

Run targeted checks while editing. Use `just doctor` for setup diagnostics
and `just fmt-check` for formatting alone. Choose one final fast check.

- When committing with the active pre-commit hook, let the hook run
  `checkflow fast`. Skip the separate `just check` and never bypass the hook.
- Without a commit or an active hook, run `just check` once before handoff.

`just verify` includes the fast checks. Use it when the full build workload
is authorized. Investigate failures before retrying. Avoid repeating a
successful manual check unless relevant inputs change. Report passed, failed,
blocked and skipped checks with reasons.

## Development

Declare development tools in `devenv.nix` and enter the Linux toolchain
with `devenv shell`. In Git, stage only reviewed source files.
Run `nix flake lock` and review the lock before running the Git-backed Nix
checks. Keep runtime data outside the source tree because `path:.` also copies
ignored files.

Run `just hooks` once per clone. Wire the start, test and build recipes to
real commands and verify test discovery.

For dependency upgrades, verify the supported stable or LTS release and keep
exact pins and lockfiles together. Keep formatter ownership in
`.githooks/checks/format.py`, with project-specific tools for unsupported file types.
