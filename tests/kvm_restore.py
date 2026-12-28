"""Opt-in direct Linux checkpoint, writable forks and leaf continuation."""

import hashlib
import json
import os
import time
import unittest
import uuid

from kvm_boot import LinuxClient


class LinuxRestore(LinuxClient):
    operation = "kvm-restore"
    timeout = 35

    def observe_disks(self, parent, worker, count):
        images = {}
        deadline = time.monotonic() + self.timeout
        while parent.poll() is None and time.monotonic() < deadline:
            try:
                for fd in (worker / "fd").iterdir():
                    if "memfd:sangulum-disk" not in os.readlink(fd):
                        continue
                    info = fd.stat()
                    if info.st_ino in images or info.st_size != 32 << 20:
                        continue
                    if "kvm-vcpu" not in (worker / "maps").read_text():
                        continue
                    image = self.enterContext(fd.open("rb"))
                    self.assertEqual(os.fstat(image.fileno()).st_ino, info.st_ino)
                    self.assertEqual(info.st_nlink, 0)
                    images[info.st_ino] = image
                    if len(images) == count:
                        return list(images.values())
            except FileNotFoundError:
                continue
            time.sleep(0.002)
        self.fail(f"observed {len(images)} of {count} private disks")

    def test_continuations_and_backing_bytes(self):
        parent, worker = self.live_machine()
        images = self.observe_disks(parent, worker, 6)
        data = self.result(parent)
        self.assertFalse(worker.exists())
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(data["experimental"])
        self.assertEqual(data["format"], "kvm-x86_64-linux-full-v1")
        self.assertEqual(data["drain"], "immediate_exit/EINTR")
        self.assertEqual((data["vcpus"], data["memory_mib"], data["disk_bytes"]), (1, 96, 32 << 20))
        for key in ("msr_count", "cpuid_count", "tsc_khz"):
            self.assertGreater(data[key], 0)
        self.assertGreaterEqual(data["xsave_bytes"], 4096)
        for name in ("kernel", "initrd"):
            with (self.bundle / name).open("rb") as stream:
                self.assertEqual(data[f"{name}_sha256"], hashlib.file_digest(stream, "sha256").hexdigest())
        steps = data["steps"]
        self.assertEqual([s["name"] for s in steps], [
            "parent", "left", "right", "left-probe", "right-probe", "parent-probe",
        ])
        self.assertEqual([s["value"] for s in steps], [41, 42, 43, 42, 43, 41])
        self.assertEqual([s["sequence"] for s in steps], [1, 2, 2, 3, 3, 2])
        self.assertEqual(len({uuid.UUID(s["boot_id"]) for s in steps}), 1)
        self.assertEqual(len({uuid.UUID(s["instance"]) for s in steps}), 6)
        for key in ("state_sha256", "ram_sha256", "disk_sha256"):
            self.assertEqual(len({s[key] for s in steps[:3]}), 3)
        self.assertEqual(len({s["program_sha256"] for s in steps[:3]}), 3)
        for i, source in enumerate((None, 0, 0, 1, 2, 0)):
            step = steps[i]
            base = steps[source] if source is not None else None
            self.assertEqual(step["source_sha256"], base["state_sha256"] if base else "")
            self.assertEqual(step["ready_ns"] > 0, base is None)
            self.assertEqual(step["guest_ns"] > 0, base is not None)
            self.assertLessEqual(step["state_bytes"], 524288)
            self.assertGreater(step["runs"], step["io"]["mmio"])
            self.assertEqual(step["io"]["interrupts"], step["io"]["acknowledgements"])
            requests = sum(step["io"][k] for k in ("reads", "writes", "flushes"))
            self.assertGreater(step["io"]["flushes"], 0)
            self.assertEqual(step["queue_index"], ((base["queue_index"] if base else 0) + requests) % 65536)
            self.assertEqual(step["ram_value"], step["instance"] if i < 3 else base["ram_value"])
            if i >= 3:
                self.assertEqual(step["program_sha256"], base["program_sha256"])
            raw = images[i].read()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), step["disk_sha256"])
            for value in (41, 42, 43):
                self.assertEqual(f"sangulum-disk-value={value}\n".encode() in raw, value == step["value"])
        print(json.dumps(data), flush=True)

    def test_cancel_during_restored_vm(self):
        parent, worker = self.live_machine()
        self.observe_disks(parent, worker, 2)
        self.cancel(parent, worker)

    def test_no_import_or_arbitrary_command(self):
        for args in (("image",), ("--snapshot", "image"), ("--", "id"), ("--backend", "kvm")):
            self.assertEqual(self.result(self.start(*args), 2)["error"]["code"], "usage")
        self.assertEqual(self.result(self.start(), 1)["error"]["code"], "vm_unavailable")
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
