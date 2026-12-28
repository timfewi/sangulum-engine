"""Inspect local prerequisites without installing tools or running project checks."""

import os
import shutil
import subprocess
from pathlib import Path


def report(label: str, ready: bool, *, optional: bool = False) -> bool:
    status = "ready" if ready else "optional" if optional else "missing"
    print(f"{status}: {label}", flush=True)
    return ready or optional


def main() -> int:
    ok = True
    for tool in ("git", "just", "husky", "project-check", "blood", "clang"):
        ok &= report(tool, shutil.which(tool) is not None)
    for name in (
        ".project-scaffold",
        ".project-checks.json",
        "devenv.nix",
        "package.blood",
        "secretspec.toml",
    ):
        ok &= report(name, Path(name).is_file())

    marker = Path(".project-scaffold")
    template = marker.read_text().strip() if marker.is_file() else ""
    if template == "rust":
        ok &= report("Cargo.toml", Path("Cargo.toml").is_file())
    elif template == "web":
        ok &= report(
            "Web dependencies (just setup)",
            Path("node_modules/@biomejs/biome").is_dir(),
        )

    if shutil.which("git") and Path(".git").exists():
        hooks = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            check=False,
        )
        dispatcher = Path(".husky/_/pre-commit")
        installed = (
            hooks.returncode == 0
            and hooks.stdout.strip() == ".husky/_"
            and Path(".husky/pre-commit").is_file()
            and Path(".husky/_/h").is_file()
            and dispatcher.is_file()
            and os.access(dispatcher, os.X_OK)
            and os.environ.get("HUSKY") != "0"
        )
        ok &= report("Husky pre-commit (check HUSKY and just hooks)", installed)
    else:
        print("info: no local Git hook detected")

    report("Tabula", shutil.which("tabula") is not None, optional=True)
    report("Tabula baseline", Path(".tabula/state.json").is_file(), optional=True)
    report("Ichnora CLI", shutil.which("ichnora") is not None, optional=True)

    if shutil.which("project-check") and Path(".project-checks.json").is_file():
        plan = subprocess.run(["project-check", "full", "--plan"], check=False)
        ok &= plan.returncode == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
