"""Opt-in direct KVM tests. Require the device and fail on an unsupported host."""

import errno
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import tempfile
import time
import unittest

from clients import CLI


def block_alarm():
    signal.signal(signal.SIGALRM, signal.SIG_IGN)
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})


class KvmDiagnostic(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sangulum-kvm-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def tearDown(self):
        self.assertEqual(list(self.root.iterdir()), [])

    def invoke(self, *args, code=0, setup=None):
        result = subprocess.run(
            [CLI, "--json", "kvm-selftest", *args], env={}, cwd=self.root,
            capture_output=True, timeout=6, preexec_fn=setup,
        )
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, b"")
        data = json.loads(result.stdout)
        self.assertIs(type(data["schema_version"]), int)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["operation"], "kvm-selftest")
        self.assertIs(data["ok"], code == 0)
        return data

    def test_stopped_serial_forks(self):
        report = self.invoke()
        self.assertIs(report["experimental"], True)
        self.assertNotIn("capabilities", report)
        self.assertEqual(report["architecture"], "x86_64")
        self.assertEqual(report["api_version"], 12)
        self.assertEqual(report["vcpus"], 1)
        self.assertEqual(report["ram_bytes"], 4096)
        self.assertEqual(report["serial"], "KVM")
        self.assertEqual(report["drain"], "immediate_exit/EINTR")
        self.assertEqual(report["checkpoint_version"], 1)
        self.assertEqual(report["checkpoint_rip"], 0x114)
        self.assertEqual(report["checkpoint_rbx"], ord(":"))
        self.assertEqual(report["checkpoint_ram_byte"], ord("R"))
        self.assertRegex(report["checkpoint_sha256"], r"^[0-9a-f]{64}$")
        pages = {report["checkpoint_ram_sha256"]}
        self.assertEqual(len(report["forks"]), 2)
        for fork, letter in zip(report["forks"], "ab"):
            self.assertEqual(fork["input"], letter)
            self.assertEqual(fork["serial"], "R:" + letter.upper())
            self.assertEqual(fork["ram_byte"], ord(letter.upper()))
            self.assertEqual((fork["exit"], fork["rip"]), ("hlt", 0x126))
            pages.add(fork["ram_sha256"])
        self.assertEqual(len(pages), 3)
        for digest in pages:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_no_command_or_unbounded_hold(self):
        for args in [("--", "false"), ("--hold-ms", "1001"), ("--backend", "directory")]:
            self.assertEqual(self.invoke(*args, code=2)["error"]["code"], "usage")

    def test_vcpu_creation_failure(self):
        def limit_fds():
            resource.setrlimit(resource.RLIMIT_NOFILE, (5, 5))

        error = self.invoke(code=1, setup=limit_fds)["error"]
        self.assertEqual(error["code"], "kvm_io")
        self.assertIn(f"errno {errno.EMFILE}", error["message"])
        self.invoke()

    def interrupt(self, sig):
        process = subprocess.Popen(
            [CLI, "kvm-selftest", "--hold-ms", "1000", "--json"], env={}, cwd=self.root,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=block_alarm,
        )
        proc = Path("/proc") / str(process.pid)
        try:
            deadline = time.monotonic() + 2
            while "kvm-vcpu" not in (proc / "maps").read_text():
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.005)
            targets = [os.readlink(fd) for fd in (proc / "fd").iterdir()]
            self.assertIn("/dev/kvm", targets)
            self.assertEqual(sum("kvm-vm" in fd for fd in targets), 1)
            self.assertEqual(sum("kvm-vcpu" in fd for fd in targets), 1)
            self.assertFalse((proc / f"task/{process.pid}/children").read_text().strip())
            if sig == signal.SIGALRM:
                process.send_signal(signal.SIGSTOP)
                time.sleep(4.2)
                process.send_signal(signal.SIGCONT)
            else:
                process.send_signal(sig)
            self.assertEqual(process.communicate(timeout=2), (b"", b""))
            self.assertEqual(process.returncode, -sig)
            self.assertFalse(proc.exists())
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=2)
        self.invoke()

    def test_cancel_with_live_vm_and_vcpu(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=sig):
                self.interrupt(sig)

    def test_watchdog_overrides_inherited_signal_state(self):
        self.interrupt(signal.SIGALRM)


if __name__ == "__main__":
    unittest.main(verbosity=2)
