"""Opt-in direct Linux boot on real KVM with the pinned local bundle."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

from clients import CLI


class LinuxClient(unittest.TestCase):
    operation = "kvm-boot"
    timeout = 15

    def setUp(self):
        self.bundle = Path(os.environ["SANGULUM_VM_DIR"])
        tmp = tempfile.TemporaryDirectory(prefix="sangulum-boot-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def start(self, *args, bundle=None):
        env = {} if bundle is None else {"SANGULUM_VM_DIR": str(bundle)}
        proc = subprocess.Popen(
            [CLI, "--json", self.operation, *args], env=env, cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.stop, proc)
        return proc

    @staticmethod
    def stop(proc):
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=3)

    def result(self, proc, code=0):
        out, err = proc.communicate(timeout=self.timeout)
        self.assertEqual(proc.returncode, code, (out, err))
        self.assertEqual(err, b"")
        data = json.loads(out)
        self.assertIs(type(data["schema_version"]), int)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["operation"], self.operation)
        self.assertIs(data["ok"], code == 0)
        return data

    def live_machine(self):
        parent = self.start(bundle=self.bundle)
        children = Path(f"/proc/{parent.pid}/task/{parent.pid}/children")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and parent.poll() is None:
            ids = children.read_text().split()
            if ids:
                self.assertEqual(len(ids), 1)
                worker = Path("/proc") / ids[0]
                if "kvm-vcpu" in (worker / "maps").read_text():
                    self.assertTrue((worker / "exe").samefile(CLI))
                    targets = [os.readlink(fd) for fd in (worker / "fd").iterdir()]
                    self.assertIn("/dev/kvm", targets)
                    self.assertEqual(sum("kvm-vcpu" in fd for fd in targets), 1)
                    self.assertEqual(sum("kvm-vm" in fd for fd in targets), 1)
                    self.assertFalse((worker / f"task/{worker.name}/children").read_text().strip())
                    return parent, worker
            time.sleep(0.005)
        self.fail("no direct KVM worker observed")

    def cancel(self, parent, worker):
        parent.kill()
        self.assertEqual(parent.communicate(timeout=2), (b"", b""))
        deadline = time.monotonic() + 2
        while worker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(worker.exists())
        self.assertEqual(list(self.root.iterdir()), [])


class LinuxBoot(LinuxClient):
    def test_guest_readiness_and_shutdown(self):
        start = time.monotonic_ns()
        data = self.result(self.start(bundle=self.bundle))
        elapsed = time.monotonic_ns() - start
        self.assertIs(data["experimental"], True)
        self.assertNotIn("capabilities", data)
        self.assertEqual((data["architecture"], data["api_version"]), ("x86_64", 12))
        self.assertEqual((data["memory_mib"], data["vcpus"], data["entry"]), (96, 1, 0x1000000))
        self.assertEqual(data["command_line"].split(), [
            "console=ttyS0", "reboot=k", "panic=1", "pci=off", "quiet", "rdinit=/init",
            "initcall_blacklist=i8042_init",
        ])
        for name in ("kernel", "initrd"):
            with (self.bundle / name).open("rb") as stream:
                self.assertEqual(data[f"{name}_sha256"], hashlib.file_digest(stream, "sha256").hexdigest())
        self.assertEqual((data["serial"], data["stop_bytes"], data["exit"]), ("SG1 READY", 5, "i8042_reset"))
        self.assertGreaterEqual(data["serial_bytes"], len(b"SG1 READY\n"))
        self.assertGreater(data["runs"], data["serial_bytes"])
        self.assertGreater(data["ready_ns"], 0)
        self.assertGreater(data["shutdown_ns"], 0)
        self.assertLessEqual(data["ready_ns"] + data["shutdown_ns"], data["duration_ns"])
        self.assertLessEqual(data["duration_ns"], elapsed)
        self.assertEqual(list(self.root.iterdir()), [])
        print(json.dumps(data), flush=True)

    def test_missing_and_modified_inputs(self):
        self.assertEqual(self.result(self.start(), 1)["error"]["code"], "vm_unavailable")
        self.assertEqual(self.result(self.start("--", "id"), 2)["error"]["code"], "usage")
        bundle = self.root / "images"
        bundle.mkdir(mode=0o700)
        with (bundle / "kernel").open("wb") as stream:
            stream.truncate((self.bundle / "kernel").stat().st_size)
        self.assertEqual(self.result(self.start(bundle=bundle), 1)["error"]["code"], "invalid_image")
        shutil.copyfile(self.bundle / "kernel", bundle / "kernel")
        with (bundle / "initrd").open("wb") as stream:
            stream.truncate((self.bundle / "initrd").stat().st_size)
        failure = self.result(self.start(bundle=bundle), 1)
        self.assertEqual(failure["error"]["code"], "invalid_image")
        self.assertIn("initrd", failure["error"]["message"])

    def test_client_loss_stops_worker(self):
        self.cancel(*self.live_machine())

    def test_stalled_worker_is_reaped(self):
        parent, worker = self.live_machine()
        os.kill(int(worker.name), signal.SIGSTOP)
        self.assertEqual(self.result(parent, 1)["error"]["code"], "kvm_timeout")
        self.assertFalse(worker.exists())
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
