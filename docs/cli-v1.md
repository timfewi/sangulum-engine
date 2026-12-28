# Sanguis CLI v1

Local Linux directories, trusted workloads only. Set `SANGUIS_HOME` to an
absolute, canonical, dedicated private directory outside the source checkout.
Use the same root for all clients. Use a fresh name for each preparation.
Run inside `devenv shell` or supply Git, GNU tar, GNU coreutils (`cp`,
`chmod`, `sha256sum`) and GNU findutils (`find`) on `PATH`. The runner
needs Linux `/proc` and a filesystem with advisory
locking and atomic renames. Source paths and arguments must be UTF-8.

```sh
sanguis prepare --source . --rev HEAD --name dev --json -- blood build --dev
sanguis fork dev --name trial-a --json
sanguis fork dev --name trial-b --json
sanguis exec trial-a --json -- env BLOOD_JOBS=2 blood build --dev
sanguis exec trial-b --json -- env BLOOD_JOBS=4 blood build --dev
sanguis inspect trial-a --json
sanguis drop trial-b --json
```

`--json` may also precede the operation. Only tokens **before** the first
`--` are engine options. After it, supply a literal argv, including the
executable. No shell is implied. `prepare` may omit `--` and setup entirely.
Names match `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`. Use names for CLI operands
and opaque IDs for comparisons. Unknown options and invalid names fail.

- `prepare` requires `--source`, `--rev`, `--name`. It imports a local Git
  commit with `git archive`, excluding uncommitted changes and `.git`.
  Archive attributes apply; submodule contents are not fetched (see
  [source identity](#source-identity)). Executable
  files and internal relative symlinks are supported. Absolute or escaping
  links, special files and hard-linked setup outputs are rejected. Successful
  setup publishes a read-only base. Failure before publication leaves the name
  available for retry.
- `fork BASE --name BRANCH` copies the base's workspace and captured roots
  into independent writable storage. `--copy auto` (default) tries reflinks
  then falls back to a full copy. `--copy full` forces a full copy.
- `exec BRANCH -- ARGV...` runs in `workspace_path` with null stdin. Clients can edit that
  directory directly between runs. Coordinate direct edits with other users
  of that branch. Different branches can execute concurrently.
- `inspect NAME` returns the base or branch and recorded runs. A failed
  command does not invalidate a branch.
- `drop BRANCH` removes only an inactive branch. Bases cannot be dropped.
  Concurrent operations on a busy name may fail with `busy`; retry later.

## JSON and exit status

With `--json`, read **one JSON object on stdout**, even for command failures.
Read it before checking the process exit code. Ignore additional keys; reject
unknown schema versions. Engine errors return nonzero with `schema_version: 1`,
`operation`, `ok: false` and `error: {code, message}`. A completed command
returns its exit code (signal: 128 + signal). A nonzero result sets `ok: false`
and includes `run`. Successful operations return 0 and `ok: true`.
`drop` returns `schema_version`, `operation`, `ok`, `name`, `id` and
`state: "dropped"`.

For `prepare`, `fork`, `checkpoint`, `exec`, `replay` and `inspect`, use these top-level fields:

| Field                               | Type and meaning                                                                                |
| ----------------------------------- | ----------------------------------------------------------------------------------------------- |
| `schema_version`, `operation`, `ok` | Number `1`, operation string, boolean                                                           |
| `name`, `id`, `kind`, `state`       | Strings; `base` or `branch`, normally `ready`                                                   |
| `parent_id`, `revision`             | Preceding base ID (empty for a preparation), full Git commit ID                                 |
| `workspace_path`                    | Absolute working directory; never edit a base                                                   |
| `copy_mode`                         | `import`, `full` or `reflink`                                                                   |
| `env`                               | Absolute private paths for the variables below                                                  |
| `run_ids`, `runs`                   | Ordered arrays of run IDs and run objects for this object only                                  |
| `run`                               | Latest run object or `null` if none                                                             |
| `duration_ns`                       | Integer monotonic elapsed time of this operation                                                |
| `capabilities`                      | Boolean flags: `filesystem_snapshot`, `memory_snapshot`, `process_resume`, `hardware_isolation` |

Each run has `run_id`, `argv` (array of strings), `result` (`success`,
`failed` or `interrupted`), `exit_code` (integer, or `null` when unknown),
`started_at_ns` and `finished_at_ns` (Unix time), `duration_ns` (monotonic),
`stdout_path` and `stderr_path` (absolute log paths). Timings are integer
nanoseconds. `env` applies to every run on that object. The initial setup
is a base run. Failed preparation has no usable workspace or retained logs.
Read logs before dropping the branch. Command output never enters JSON stdout.
When the CLI is killed, there may be no response. Inspect the branch after
the runner releases its lease. An interrupted run has `exit_code: null`,
`finished_at_ns: 0` and `duration_ns: 0`; its logs may be incomplete.

The runner sets `BLOOD_DB`, `BLOOD_CACHE_DIR`, `BLOOD_PKG_CACHE`,
`XDG_CACHE_HOME`, `TMPDIR` and `SANGUIS_OUTPUT_DIR` under the object's data
directory. These roots are copied with the workspace, unlike the run logs.
`PWD` is the workspace. Inherited `GIT_*`, `TAR_OPTIONS`, `TEMP` and `TMP`
are removed. Use `env KEY=value ...` after `--` for explicit overrides.

`backend` is `directory`. Only the directory snapshot capability is true.
There is no process or VM isolation. `unmanaged_paths` names potentially
shared locations, not a trace of accesses. Host tools, `HOME`, other
environment and undeclared paths can be shared. Keep commands in the
foreground: the supervisor terminates the
command's process group on client loss, not processes in separate sessions.
Do not pass secrets in argv. Use relative build outputs or
`SANGUIS_OUTPUT_DIR`. Copied caches can be path-sensitive; check actual tool
behavior rather than assuming a warm hit.

## Checkpoints and replay (additive v1 operations)

```sh
sanguis checkpoint trial-a --name tuned --json
sanguis fork tuned --name another --json
sanguis list --json
sanguis diff dev another --json
sanguis export dev another --output change.patch --json
sanguis replay RUN_ID --name investigation --json
sanguis gc --dry-run --json
sanguis gc --collect --json
```

These commands use the same `SANGUIS_HOME`, `--json`, numeric schema version
and error envelope. All paths in file changes are workspace-relative.

- `checkpoint BRANCH --name BASE` seals the branch's **current** workspace
  and private roots in a new base. `source_id` records the originating branch,
  `parent_id` the preceding base. The branch stays editable and droppable.
  `source_run_id` is the latest run at checkpoint time, if any. `fork`
  accepts any named base. `list` returns `objects` with names, IDs, kinds,
  lineage, workspace paths and run IDs. An in-progress replay is unpublished.
- `diff LEFT RIGHT` compares current workspaces, including direct edits.
  `diff BRANCH` compares with its parent. `changes` contains `{status,path}`
  pairs (Git status letters); `left` and `right` identify the endpoints.
  `export` takes the same operands plus **required** `--output FILE`. It
  writes a Git binary-capable patch to a new file outside engine state and
  reports `patch_path`. Review it with `git apply --check` at the left tree.
  Nothing is applied automatically. Neither operation exports private roots.
  Git compares file bytes, symlinks and executable bits, not empty directories
  or general filesystem metadata. An empty comparison writes an empty file.
- `exec` captures a private copy **before** launching the command, including
  direct edits and all declared roots. `run.changes` describes changes made
  by the command, relative to its input, not to the base. Check `changes_error`
  before treating an empty array as no changes. `run.input_id` is the run
  UUID for a captured execution. The recipe is argv, workspace cwd, null
  stdin and the private-root policy. There is no inherited environment dump.
  Do not store credentials in captured files, arguments or output.
- `replay RUN_ID --name BRANCH` creates a fresh editable branch from that
  input and reruns the command. It returns the normal branch and new run,
  `replay_of` and `replay_status`: `reproduced_failure`, `reproduced_success`,
  `changed_outcome`, `insufficient_evidence` or `missing_environment`. A reproduced failure still
  exits with the command's nonzero status. Read the JSON before deciding.
  Commands use the current host environment. Setup, old runs without an input
  snapshot and interrupted runs cannot be replayed (`input_unavailable`).
- `gc --dry-run` previews unreferenced inputs; `gc --collect` explicitly
  removes them. Drop an expired trial branch first. Its recorded inputs
  remain replayable until collection. Named objects are retained by default.
  Add `--expire BASE` to either mode to request retirement of one unreferenced
  base. Descendant references and active operations prevent retirement.
  `candidates` lists reclaimable IDs and `collected` lists removed IDs.

### Replay evidence

The original `run.argv` is retained. Replay treats a whole argv element as
a path if it equals the original absolute data directory or starts with
that directory followed by `/`. Only this leading prefix is relocated.
This includes the executable and paths with spaces. Embedded paths in
script text, `--option=PATH` and `KEY=PATH` are not rewritten. Use separate
path arguments, relative paths or the supplied environment variables; a
literal starting with the same directory prefix is treated as a path.
File contents are copied verbatim. Each replay has its own input, run ID
and logs. Inspect `run.summary` and `exit_code` for the actual command result.

`missing_environment` means the supervisor could not start the executable
(`launch_failed: true`). A process that actually returns 127 is a command
failure. A missing dependency inside a shell or a changed inherited variable
is visible only through the command's outcome. Otherwise:

- `insufficient_evidence`: either run lacks complete evidence. This includes
  older captures without tree digests, failed change enumeration and unreadable
  or unsupported entries. See `run.evidence_error` and `run.changes_error`.
  Inspecting an older replay also downgrades an unverified match.
- `changed_outcome`: complete evidence differs. The comparison covers exit
  status, `stdout_sha256`, `stderr_sha256`, workspace change paths/statuses
  and both tree digests below. Even a timestamp printed in a log can differ.
- `reproduced_success` or `reproduced_failure`: all evidence matches. This
  describes the initial replay even after later edits or executions.

Each completed `exec` and `replay` hashes two full post-command trees:
`run.workspace_sha256` for the workspace and `run.output_sha256` for
`SANGUIS_OUTPUT_DIR`. The lowercase SHA-256 digests cover relative paths,
file types, POSIX modes, empty directories, exact binary file bytes and
symlink target text without following links. Entry order, timestamps,
ownership, inode numbers and extended attributes are excluded. The private
Blood database, package and compiler caches, XDG cache and temporary root
are copied for replay but excluded from outcome hashing. Files written
inside either compared tree count regardless of their purpose.

The tree format starts with `sanguis-tree-v1` and a NUL byte. Visit the root
(empty relative path) then descendants in depth-first order, sorting each
directory by UTF-8 name bytes. Each record is
`<path_length>:<path><mode>:<size>:<payload>`, where lengths are byte
counts and all numbers are unsigned decimal. The
exact path bytes immediately precede the raw Linux `st_mode` number. Payload
is the file bytes, link text, or empty for a directory. Hashing is streamed
after `run.duration_ns` stops and is included in the operation's `duration_ns`.

### Retention

Named branches retain their run inputs; replays also retain the original
run, and checkpoints retain `source_run_id`. A dropped branch loses its
workspace and logs immediately. Collection reclaims unreferenced inputs and
abandoned patch staging directories. For example, preview retirement with
`gc --dry-run --expire tuned`, then use `gc --collect --expire tuned` to
retire it and collect other unreferenced data. Both require an idle catalog.
Dry-run skips pending cleanup. Collection and ordinary commands first recover
interrupted publication and deletion. Coordinate direct edits externally.

### Source identity

Git source identity is **archive semantics**, not a raw checkout. `revision`
names the resolved commit. `source_mode: "git_archive"` means `export-ignore`
can omit tracked files (including binaries), `export-subst` can rewrite
contents, and gitlinks do not include submodule contents. Local archive
attributes can change the export of the same revision. `source_limits` lists
these qualifications. `archive_sha256` identifies the actual tar stream
before setup and follows the lineage; it is empty for pre-M2 archives.
