# Changelog

User-visible changes appear here, newest first. For older entries, see
`git log -p -- CHANGELOG.md`. The [size limit](CONTRIBUTING.md#changelog) is 8 KiB.

## Unreleased

## [0.1.1] - 2026-12-31

### Added

- `COMMAND --help` explains one command with its options and an example, and `--help` lists the commands
  in groups. Colors only appear on a terminal and respect `NO_COLOR`.
- An unknown command that belongs to Sangulum Build names the program that has it.

### Changed

- **Breaking:** The program is called `sangulum-engine`, also in the release archives. Before, it was
  `sangulum`, like the program of Sangulum Build. Replace the name in scripts and delete an old
  `build/sangulum`. JSON v1, options, exit codes and the state in `SANGULUM_HOME` stay as they are.
