# Contributing to Sangulum Engine

Read README.md for setup and [CLI v1](docs/cli-v1.md) for the public contract. Check
`git status --short`, `git diff` and `git diff --cached` before editing.
Preserve existing work and stage only the files you reviewed.

## Layout

One Blood package holds the program `sangulum-engine`. The
[source layout](CONTRIBUTING.md#source-layout) says what each directory owns.
Unit tests lie beside their module, tests of the compiled CLI in `tests/`.

## Development

- Write the engine and its unit tests in Blood. Before editing Blood files, read the
  bundled [Blood skill](.agents/skills/blood/SKILL.md) or run `blood guide` and `blood guide std`.
  Blood has no formatter yet, so indent with four spaces.
- `.agents/skills/blood/` is vendored. Do not edit it. Replace it together with its license.
- Keep the engine local and independent of model providers. Policy about what to run and
  hosted integrations belong in clients.
- JSON v1 is public. Change `src/contract.blood`, `docs/cli-v1.md` and the tests together.
  Preserve field names, error codes and exit statuses.
- Keep three things distinct in code, output and docs. A directory copy isolates nothing,
  `--sandbox` restricts one command with Linux namespaces, and only the VM backends run
  commands in a guest.
- Child processes share the locks from `inherited_lock` and `inherit_fd`. End such a lock by
  closing its descriptor, never by an explicit unlock, so that the last holder releases it.
- Publish by atomic rename. Only the manifest in `names/` commits a base or a branch.
- Use the compiler version in `package.blood`. A new version touches [several files](CONTRIBUTING.md#blood-version).
  Shared tools live in `flake.nix`.
- Keep credentials, personal paths, local plans and generated state out of commits. Set
  `SANGULUM_HOME` outside the checkout and use temporary directories for tests.

## Verification

Work in `nix develop` on Linux. `just check` runs the formatting checks, linters and unit
tests. Run the client tests after changes to CLI behavior and the
[VM tests](CONTRIBUTING.md#virtual-machines) after changes in `src/vm/`, `native/` or `guest/`.
`just verify` runs all checks of CI.

```sh
just check
just build
just test-clients
```

Find the cause of a failure before you retry. Never bypass the pre-commit hook.
Report which checks passed, failed or could not run. Include the missing
prerequisite when a check is blocked.
