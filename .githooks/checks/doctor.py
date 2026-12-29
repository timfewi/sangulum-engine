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
    for tool in ("git", "just", "checkflow", "blood", "clang"):
        ok &= report(tool, shutil.which(tool) is not None)
    for name in (
        ".githooks/checks/template",
        ".githooks/checks/config.json",
        "devenv.nix",
        "package.blood",
        "secretspec.toml",
    ):
        ok &= report(name, Path(name).is_file())

    marker = Path(".githooks/checks/template")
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
        hook = Path(".githooks/pre-commit")
        installed = (
            hooks.returncode == 0
            and hooks.stdout.strip() == ".githooks"
            and hook.is_file()
            and not hook.is_symlink()
            and os.access(hook, os.X_OK)
        )
        ok &= report("Git pre-commit (run just hooks)", installed)
    else:
        print("info: no local Git hook detected")

    report("Tabula", shutil.which("tabula") is not None, optional=True)
    report("Tabula baseline", Path(".tabula/state.json").is_file(), optional=True)
    report("Ichnora CLI", shutil.which("ichnora") is not None, optional=True)

    if shutil.which("checkflow") and Path(".githooks/checks/config.json").is_file():
        plan = subprocess.run(["checkflow", "full", "--plan"], check=False)
        ok &= plan.returncode == 0
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
