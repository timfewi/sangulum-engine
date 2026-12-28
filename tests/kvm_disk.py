"""Opt-in direct virtio block witness on the pinned Linux guest."""

import hashlib
import json
import os
import shutil
import unittest

from clients import ROOT
from kvm_boot import LinuxClient


class DiskWitness(LinuxClient):
    operation = "kvm-disk"
    timeout = 35

    def disks(self, worker):
        paths = [fd for fd in (worker / "fd").iterdir() if "memfd:sangulum-disk" in os.readlink(fd)]
        self.assertEqual(len(paths), 2)
        self.assertEqual(len({fd.stat().st_ino for fd in paths}), 2)
        for path in paths:
            self.assertEqual(path.stat().st_size, 32 << 20)
            self.assertEqual(path.stat().st_nlink, 0)
        return paths

    def test_commands_reboots_and_private_writes(self):
        parent, worker = self.live_machine()
        images = [self.enterContext(path.open("rb")) for path in self.disks(worker)]
        data = self.result(parent)
        self.assertFalse(worker.exists())
        self.assertTrue(data["experimental"])
        self.assertNotIn("capabilities", data)
        self.assertEqual((data["vcpus"], data["memory_mib"], data["disk_bytes"]), (1, 96, 32 << 20))
        self.assertEqual(data["command_line"].split(), [
            "console=ttyS0", "reboot=k", "panic=1", "pci=off", "quiet", "rdinit=/init",
            "initcall_blacklist=i8042_init", "virtio_mmio.device=4K@0xc0001000:5",
        ])
        for name in ("kernel", "initrd"):
            with (self.bundle / name).open("rb") as stream:
                self.assertEqual(data[f"{name}_sha256"], hashlib.file_digest(stream, "sha256").hexdigest())
        self.assertEqual(data["original_after_sha256"], data["original_sha256"])
        self.assertEqual(len({data[f"{key}_sha256"] for key in ("original", "left", "right")}), 3)
        observed = {}
        for image in images:
            raw = image.read()
            self.assertEqual(len(raw), data["disk_bytes"])
            self.assertEqual(raw[1080:1082], b"\x53\xef")
            observed[hashlib.sha256(raw).hexdigest()] = raw
        script = (ROOT / "fixtures/tiny/build.sh").read_bytes()
        source = script.split(b"<<'EOF'\n", 1)[1].split(b"\nEOF\n", 1)[0] + b"\n"
        initial = f"{data['command_line']}\nsangulum-disk-value=41\n{hashlib.sha256(source).hexdigest()}  tiny.c\n"
        self.assertEqual(len(data["boots"]), 4)
        for i, boot in enumerate(data["boots"]):
            name, value, sibling = ("left", 42, 43) if i < 2 else ("right", 43, 42)
            marker = f"sangulum-disk-value={value}\n"
            raw = observed[data[f"{name}_sha256"]]
            self.assertIn(marker.encode(), raw)
            self.assertNotIn(f"sangulum-disk-value={sibling}\n".encode(), raw)
            self.assertEqual(boot["host_value"], marker)
            self.assertEqual((boot["branch"], boot["reboot"]), (name, bool(i % 2)))
            self.assertEqual(boot["replies"], ([] if i % 2 else [initial]) + [f"{marker}result={value}\n"])
            self.assertEqual((boot["serial"], boot["stop_bytes"], boot["exit"]), ("SG1 READY", 5, "i8042_reset"))
            io = boot["io"]
            for key in ("mmio", "reads", "writes", "flushes", "kicks", "interrupts", "read_bytes", "written_bytes"):
                self.assertGreater(io[key], 0)
            self.assertEqual(io["interrupts"], io["acknowledgements"])
            self.assertGreater(boot["runs"], io["mmio"])
            self.assertGreater(boot["duration_ns"], boot["ready_ns"] + boot["shutdown_ns"])
        self.assertGreaterEqual(data["duration_ns"], sum(boot["duration_ns"] for boot in data["boots"]))
        self.assertEqual(list(self.root.iterdir()), [])
        print(json.dumps(data), flush=True)

    def test_cancel_with_both_private_disks(self):
        parent, worker = self.live_machine()
        self.disks(worker)
        self.cancel(parent, worker)

    def test_verified_formatter_busy_for_writing_cannot_launch(self):
        tool = self.root / "mkfs"
        shutil.copyfile(self.bundle / "mkfs", tool)
        tool.chmod(0o700)
        with tool.open("r+b"):
            error = self.result(self.start(bundle=self.root), 1)["error"]
        self.assertEqual(error["code"], "kvm_unavailable")
        for hint in ("mkfs", "host", "dynamic loader", "runtime dependencies"):
            self.assertIn(hint, error["message"])
        self.assertNotIn("/proc/", error["message"])

    def test_reject_overrides_and_untrusted_inputs(self):
        for args in (("--disk", "image"), ("--", "id"), ("--backend", "directory")):
            self.assertEqual(self.result(self.start(*args), 2)["error"]["code"], "usage")
        self.assertEqual(self.result(self.start(), 1)["error"]["code"], "vm_unavailable")
        tool = self.root / "mkfs"
        tool.write_bytes(b"#!/bin/sh\n: >executed\n")
        tool.chmod(0o700)
        self.assertEqual(self.result(self.start(bundle=self.root), 1)["error"]["code"], "invalid_image")
        self.assertFalse((self.root / "executed").exists())
        shutil.copyfile(self.bundle / "mkfs", tool)
        for name in ("kernel", "initrd"):
            path = self.root / name
            with path.open("wb") as stream:
                stream.truncate((self.bundle / name).stat().st_size)
            failure = self.result(self.start(bundle=self.root), 1)
            self.assertEqual(failure["error"]["code"], "invalid_image")
            self.assertIn(name, failure["error"]["message"])
            if name == "kernel":
                shutil.copyfile(self.bundle / name, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
