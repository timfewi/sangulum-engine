"""Assemble the offline x86-64 reference boot bundle without mounting an image."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile


PINS = {
    "firecracker": "2f356bb4eeb6b2a2d7985825f68d88025a15d61b3018143c641c692de9da7c7a",
    "kernel": "c16e66f1faa4f248c99073298b8e80eecedaf2d6269729a74fb503f2f5c0f37a",
    "busybox": "55bc6c2b9b2b65fa55c622cf143f7e513729e87ef376ae532129795d324beb42",
    "tcc": "9d49c20e1a050937b4d2aa85312f58990c6f658fde623dcb8fc9dcc29677e901",
    "mkfs": "7135b885ffaa1d898776cd9dc37bb1a1cdbe07533b6330b994d8ee76beb2cc64",
    "setpriv": "062b978bd9a862ed487842719d5b9ad3f4e7879ad0d0d6716ab78a9b12a9829c",
}


def initramfs(busybox, tcc):
    image = bytearray()
    entries = [(name, stat.S_IFDIR | 0o755, b"") for name in ("bin", "dev", "proc", "sys", "data", "tmp")]
    entries.extend([
        ("bin/busybox", stat.S_IFREG | 0o755, busybox),
        ("bin/sh", stat.S_IFLNK | 0o777, b"busybox"),
        ("bin/tcc", stat.S_IFREG | 0o755, tcc),
        ("init", stat.S_IFREG | 0o755, Path(__file__).with_name("init.sh").read_bytes()),
        ("TRAILER!!!", 0, b""),
    ])
    for ino, (name, mode, payload) in enumerate(entries, 1):
        fields = (ino, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0, len(payload),
                  0, 0, 0, 0, len(name) + 1, 0)
        image.extend(("070701" + "".join(f"{n:08x}" for n in fields) + name + "\0").encode("ascii"))
        image.extend(bytes(-len(image) % 4))
        image.extend(payload)
        image.extend(bytes(-len(image) % 4))
    image.extend(bytes(-len(image) % 512))
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend", choices=("firecracker", "kvm"), default="firecracker")
    reference = {"firecracker", "setpriv"}
    for name in PINS:
        parser.add_argument("--" + name, type=Path, required=name not in reference)
    args = parser.parse_args()
    for name in sorted(reference):
        if args.backend == "firecracker" and getattr(args, name) is None:
            parser.error(f"--{name} is required for the Firecracker bundle")
        if args.backend == "kvm" and getattr(args, name) is not None:
            parser.error(f"--{name} does not apply to the direct KVM bundle")
    out = args.out
    if not out.is_absolute() or out.resolve() != out or out.exists() or out.is_symlink():
        parser.error("use an absent canonical absolute output directory")
    if out.is_relative_to(Path(__file__).resolve().parents[1]):
        parser.error("keep boot files outside the checkout")
    files = {}
    for name, pin in PINS.items():
        if args.backend == "kvm" and name in reference:
            continue
        source = getattr(args, name)
        if not source.is_file():
            parser.error(f"not a regular file: {name}")
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != pin:
            parser.error(f"unexpected SHA-256: {name}")
        files[name] = data
    files["initrd"] = initramfs(files.pop("busybox"), files["tcc"])
    if args.backend == "kvm":
        del files["tcc"]
    stage = Path(tempfile.mkdtemp(dir=out.parent))
    try:
        for name, data in files.items():
            path = stage / name
            path.write_bytes(data)
            path.chmod(0o400 if name in ("kernel", "initrd") else 0o500)
        os.rename(stage, out)
    except BaseException:
        shutil.rmtree(stage)
        raise
    print("initrd SHA-256:", hashlib.sha256(files["initrd"]).hexdigest())


if __name__ == "__main__":
    main()
