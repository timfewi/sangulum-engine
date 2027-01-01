# Changelog

User-visible changes appear here, newest first. For older entries, see
`git log -p -- CHANGELOG.md`. The [size limit](CONTRIBUTING.md#changelog) is 8 KiB.

## Unreleased

## [0.1.13] - 2027-01-01

### Added

- `retain RUN_ID --name BASE` keeps a specific replay input and its parent alive for another client.
  The new base contains the pre-command files. Retaining it never runs the command.

## [0.1.12] - 2027-01-01

### Changed

- The package and the supported build cache recipe now use Blood 0.0.30.

## [0.1.11] - 2026-12-31

### Changed

- `SANGULUM_HOME` is optional. Without it, the state goes to `sangulum-engine` in `XDG_STATE_HOME`, else in
  `~/.local/state`. All projects that use this default share names, limits and `gc`. A value that is set but
  empty or wrong still fails with `home`.

## [0.1.10] - 2026-12-31

### Changed

- Errors after typical mistakes name the next step: `exec`, `drop` and `fork` on the wrong kind of object, an
  unknown or taken name, and a wrong run ID for `replay`. `prepare --rev` names a revision that does not exist.
  Error codes and exit statuses are unchanged.

## [0.1.9] - 2026-12-31

### Added

- `--brief` with `--json` leaves `env`, `run_ids` and `runs` out of the response of `prepare`, `fork`, `exec`,
  `checkpoint`, `replay` and `inspect`. Without it, each response repeats all runs of the branch: after 30 short
  runs that was 41 KB for one `exec`, and with it 2 KB. Responses without the option are unchanged.

## [0.1.8] - 2026-12-31

### Changed

- `drop` of a workspace is faster, because the Engine starts `find` and `chmod` only if a write-protected
  directory keeps it from removing something. In a project with 20 files it took half as long, with 104 files
  38 % less and with 1,533 files 11 % less time. Other cleanup works the same way.

## [0.1.7] - 2026-12-31

### Changed

- The first `exec` in a new fork or replay is faster: the Engine asks the kernel to load the files while it
  copies the input, instead of reading them one after the other at the end. With a short command, `fork` and
  the first `exec` together took 10 to 17 % less time in projects with 20 and 104 files and 34 to 42 % less in
  one with 1,533 files. A command that reads most files itself, such as a search, gains nothing. Later runs are the same.

## [0.1.6] - 2026-12-31

### Changed

- The recipe `blood-v1` also shares builds if `SANGULUM_BLOOD_V1_PATH` lists the directories of its tools in
  another order or with further ones. Before, clients with their own list always got `unverified_toolchain`.

## [0.1.5] - 2026-12-31

### Added

- If a setup command or recipe fails, `prepare` writes the end of each log, at most 4,096 bytes, to stderr.
  The logs themselves are removed with the unpublished workspace, so before, nobody could read why it failed.

## [0.1.4] - 2026-12-31

### Changed

- `prepare`, `fork`, `exec`, `replay`, `checkpoint`, `export` and `drop` look for the programs they need
  before they change anything. The error `missing_tool` names all missing ones at once. Before, some were
  only noticed halfway, with errors such as `find: No such file or directory`.
- If `list` or `gc` has something to remove and cannot find `find` or `chmod`, the error is `missing_tool` too.
- `exec` and `replay` no longer need Git.

## [0.1.3] - 2026-12-31

### Changed

- The Engine hashes logs and Git archives itself and no longer needs `sha256sum` on `PATH`. In a small
  project `exec` takes about 9 % less time. After a command with 256 MB of output, the work that
  follows takes about a fifth of the time.

## [0.1.2] - 2026-12-31

### Changed

- `exec` is faster directly after `fork`: it no longer reads files again only because they are younger
  than a second. On two projects, `fork` with the first `exec` took 14 to 27 % less time and a second
  `exec` 26 to 50 % less. After a full copy without reflinks it now compares every file and can take longer.

### Fixed

- `exec` reports a file that another process changed through an existing memory mapping during the run
  also on file systems without reflinks.

## [0.1.1] - 2026-12-31

### Added

- `COMMAND --help` explains one command with its options and an example, and `--help` lists the commands
  in groups. Colors only appear on a terminal and respect `NO_COLOR`.
- An unknown command that belongs to Sangulum Build names the program that has it.

### Changed

- **Breaking:** The program is called `sangulum-engine`, also in the release archives. Before, it was
  `sangulum`, like the program of Sangulum Build. Replace the name in scripts and delete an old
  `build/sangulum`. JSON v1, options, exit codes and the state in `SANGULUM_HOME` stay as they are.
