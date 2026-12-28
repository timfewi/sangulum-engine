# Sanguis Engine

Forkable local execution environments for coding agents. The project targets
Linux and uses [Blood](https://github.com/anomalyco/blood).

**Status:** Initial repository setup. The execution engine is in design.

## First milestone

Prepare a project once and let several agents try different changes from the
same starting point. Each attempt gets its own writable workspace. A run record
captures the command, inputs, outcome, and resource usage so another agent can
repeat the experiment.

The first backend will use local directories for trusted workloads. Later
milestones include shared build artifacts, microVM snapshots, and a KVM-based
virtual machine monitor. The engine will expose a CLI and versioned JSON
results independently of any model provider or hosted service.

[Sanguis Build Tuner](https://github.com/timfewi/sanguis-build-tuner) is the
first planned client.

## Development

Enter `devenv shell` with [devenv](https://devenv.sh/), run `just hooks`
once per clone, and use `just doctor` to check the setup. The pre-commit
hook runs the fast checks; use `just check` when not committing. See the
[project guide](.tabula/ENTRY.md) for tooling and verification.

The development shell does not install the Blood compiler.

The [Blood skill](.agents/skills/blood/SKILL.md), examples, and references are
vendored from [anomalyco/blood at 2b99255](https://github.com/anomalyco/blood/tree/2b99255f1be4559374d97afedc34193628bab921/skills/blood)
under the [upstream MIT license](.agents/skills/BLOOD-LICENSE.txt).
