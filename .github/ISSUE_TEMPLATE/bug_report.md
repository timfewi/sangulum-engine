---

name: Bug report
about: Reproduce an unexpected result or failure
---

For suspected vulnerabilities, follow SECURITY.md and keep details private.

## Reproduction

Include the exact commands, starting with `prepare`, and a minimal project.
Remove private paths, credentials and proprietary code.

## Expected and actual results

Include the exit code and the JSON response. For a failed command, add
the relevant part of its logs.

## Environment

Include the output of `sangulum-engine --version`, the Git revision, OS, CPU architecture and backend.
For problems with copies or locks, include the file system of `SANGULUM_HOME`. For VM
problems, include the response of `sangulum-engine capabilities --backend TYPE --json`.
