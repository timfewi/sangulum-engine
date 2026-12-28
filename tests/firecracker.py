"""Opt-in local KVM conformance and time to the first checked TinyCC result."""

import hashlib
import json
import mmap
import os
from pathlib import Path
import shutil
import time
import unittest

from clients import ClientCase, ROOT


VM = ["--backend", "firecracker"]
BUILD = ["sh", "-ec", (ROOT / "fixtures/tiny/build.sh").read_text(), "build", "42"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Firecracker(ClientCase):
    def setUp(self):
        super().setUp()
        self.bundle = Path(os.environ["SANGUIS_VM_DIR"])
        self.state = self.home / "v1"
        info = self.call("capabilities", *VM)
        self.assertTrue(info["available"], info["reason"])
        self.assertEqual(info["backend"], "firecracker")
        self.assertEqual(info["capabilities"], {
            "filesystem_snapshot": True, "memory_snapshot": True,
            "process_resume": True, "hardware_isolation": True,
        })

    def tearDown(self):
        for name in ("api.sock", "vmm.log"):
            self.assertFalse(list(self.state.rglob(name)))
        self.assertFalse(list((self.state / "pending").iterdir()))
        for machines in (self.state / "objects").glob("*/machines"):
            self.assertEqual(len(list(machines.iterdir())), 1)

    def image(self, report):
        root = self.state / "objects" / f"{report['name']}.{report['id']}"
        return root / "machines" / report["vm"]["generation"]

    def prepare_args(self, name, backend="firecracker"):
        return ["prepare", "--source", self.source, "--rev", "HEAD", "--name", name, "--backend", backend]

    def check_image(self, report):
        vm = report["vm"]
        self.assertEqual(report["backend"], "firecracker")
        self.assertTrue(vm["stopped"])
        self.assertEqual(vm["format"], "fc-1.19.0-v13-full-x86_64")
        path = self.image(report)
        self.assertEqual({p.name for p in path.iterdir()}, {"disk", "ram", "state"})
        self.assertEqual((path / "ram").stat().st_size, vm["memory_mib"] << 20)
        self.assertEqual((path / "disk").stat().st_size, 32 << 20)
        for part in ("disk", "ram", "state"):
            file = path / part
            self.assertEqual(file.stat().st_nlink, 1)
            writable = report["kind"] == "branch" and part == "disk"
            self.assertEqual(bool(file.stat().st_mode & 0o222), writable)
            self.assertEqual(digest(file), vm[f"{part}_sha256"])

    def output(self, report, out, err=b""):
        run = report["run"]
        for field, expected in (("stdout", out), ("stderr", err)):
            self.assertEqual(Path(run[f"{field}_path"]).read_bytes(), expected)
            self.assertEqual(run[f"{field}_sha256"], hashlib.sha256(expected).hexdigest())

    def test_parallel_cold_starts(self):
        names = [f"cold-{i}" for i in range(8)]
        for offset in (0, 4):
            batch = names[offset:offset + 4]
            clients = [self.start("--json", *self.prepare_args(name), "--", *BUILD) for name in batch]
            for name, client in zip(batch, clients):
                result = self.result(client)
                self.assertEqual(result["name"], name)
                self.assertEqual(result["vm"]["sequence"], 1)
                self.output(result, b"result=42\n")
            for name in batch:
                self.call("gc", "--collect", "--expire", name)
        self.assertEqual(self.call("list")["objects"], [])

    def test_simultaneous_restores_and_checkpoint(self):
        setup = """
        test "$(ls /sys/class/net)" = lo
        test "$(pwd)" = /data/workspace
        test "$(hostname)" = "$SANGUIS_INSTANCE_ID"
        test -f fixtures/hello/package.blood
        echo ram >/tmp/token
        echo disk >token
        cat /proc/cmdline
        """
        base = self.call(*self.prepare, *VM, "--", "sh", "-ec", setup)
        self.assertEqual(base["vm"]["sequence"], 1)
        self.check_image(base)
        cmdline = Path(base["run"]["stdout_path"]).read_bytes()
        args = cmdline.split()
        self.assertIn(b"reboot=k", args)
        self.assertEqual([arg for arg in args if arg.startswith(b"initcall_blacklist=")],
                         [b"initcall_blacklist=i8042_init"])
        left = self.call("fork", "base", "--name", "left", *VM)
        right = self.call("fork", "base", "--name", "right", "--copy", "full")
        self.assertIn(left["copy_mode"], ("reflink", "full"))
        self.assertEqual(right["copy_mode"], "full")
        self.assertEqual(len({r["id"] for r in (base, left, right)}), 3)
        self.assertEqual(len({(self.image(r) / "disk").stat().st_ino for r in (base, left, right)}), 3)
        for branch in (left, right):
            self.check_image(branch)
            self.assertEqual(branch["parent_id"], base["id"])
            self.assertEqual(branch["vm"]["disk_sha256"], base["vm"]["disk_sha256"])
        modify = """
        cat /proc/cmdline
        cat /tmp/token token
        test "$(hostname)" = "$SANGUIS_INSTANCE_ID"
        echo "$SANGUIS_INSTANCE_ID $SANGUIS_SEQUENCE"
        echo "ram-$1" >/tmp/token
        echo "disk-$1" >token
        sleep 1
        """
        processes = [self.start("--json", "exec", n, *VM, "--", "sh", "-ec", modify, "task", n)
                     for n in ("left", "right")]
        results = [self.result(p) for p in processes]
        runs = [r["run"] for r in results]
        self.assertLess(max(r["started_at_ns"] for r in runs), min(r["finished_at_ns"] for r in runs))
        for branch, result in zip((left, right), results):
            self.output(result, cmdline + f"ram\ndisk\n{branch['id']} 2\n".encode())
            self.assertEqual(result["vm"]["sequence"], 2)
            self.check_image(result)
        self.assertNotEqual(results[0]["vm"]["disk_sha256"], results[1]["vm"]["disk_sha256"])
        saved = self.call("checkpoint", "left", "--name", "saved")
        self.assertEqual(saved["source_run_id"], runs[0]["run_id"])
        self.assertEqual(saved["source_id"], left["id"])
        self.check_image(saved)
        self.call("exec", "left", "--", "sh", "-ec", "rm /tmp/token token")
        for untouched in (base, results[1], saved):
            self.check_image(untouched)
            self.assertEqual(self.call("inspect", untouched["name"])["vm"], untouched["vm"])
        child = self.call("fork", "saved", "--name", "child")
        for name, origin in (("child", "left"), ("right", "right")):
            result = self.call("exec", name, "--", "cat", "/tmp/token", "token")
            self.output(result, f"ram-{origin}\ndisk-{origin}\n".encode())
            self.assertEqual(result["vm"]["sequence"], 3)
        self.assertEqual(child["parent_id"], saved["id"])
        self.assertEqual(self.call("gc", "--collect", "--expire", "base", code=1)["error"]["code"], "referenced")
        for name in ("child", "left", "right"):
            self.assertEqual(self.call("drop", name)["state"], "dropped")
        for name in ("saved", "base"):
            self.call("gc", "--collect", "--expire", name)
        self.assertEqual(self.call("list")["objects"], [])
        self.assertFalse(list((self.state / "objects").iterdir()))
        print(json.dumps({"restore_overlap": True, "fork_modes": [left["copy_mode"], right["copy_mode"]],
                          "worker_sequences": [1, 2, 3], "objects_after_gc": 0}), flush=True)

    def test_literal_transport_and_unpublishable_commands(self):
        failed = self.call(*self.prepare, *VM, "--", "sh", "-c", "exit 17", code=17)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(self.call("list")["objects"], [])
        self.call(*self.prepare, *VM)
        self.call("fork", "base", "--name", "trial")
        args = ["", "tab\tspace ", "*.blood", "$(touch bad)", "'quoted'", "a\nb\n\n", "--json", "\u2603"]
        result = self.call("exec", "trial", "--", "printf", "%s\\0", *args)
        self.output(result, b"".join(a.encode() + b"\0" for a in args))
        self.assertEqual(result["run"]["argv"][2:], args)
        cmd = "test ! -e bad && echo saved >flag; echo problem >&2; exit 23"
        result = self.call("exec", "trial", "--", "sh", "-ec", cmd, code=23)
        self.output(result, b"", b"problem\n")
        self.assertEqual(result["run"]["exit_code"], 23)
        self.assertEqual(self.call("replay", result["run"]["run_id"], "--name", "copy", code=1)
                         ["error"]["code"], "input_unavailable")
        for command, error in [
            (["sh", "-c", "rm flag; cd /tmp; sleep 6 &"], "guest_state"),
            (["head", "-c", "8193", "/dev/zero"], "guest_limit"),
            (["printf", "%s", "a" * 3400], "guest_limit"),
        ]:
            rejected = self.call("exec", "trial", "--", *command, code=1)
            self.assertEqual(rejected["error"]["code"], error)
            self.assertEqual(self.call("inspect", "trial")["vm"], result["vm"])
        self.output(self.call("exec", "trial", "--", "cat", "flag"), b"saved\n")
        streams = r"head -c 8192 /dev/zero; head -c 8192 /dev/zero | tr '\000' '\377' >&2"
        self.output(self.call("exec", "trial", "--", "sh", "-ec", streams), bytes(8192), b"\xff" * 8192)

    def test_fail_closed(self):
        self.assertEqual(self.call("capabilities")["backend"], "directory")
        directory = self.call(*self.prepare)
        self.assertFalse(directory["capabilities"]["hardware_isolation"])
        self.call("fork", "base", "--name", "host")
        sentinel = self.root / "host-marker"
        guard = self.call("exec", "host", *VM, "--", "touch", sentinel, code=1)
        self.assertEqual(guard["error"]["code"], "backend_mismatch")
        self.call(*self.prepare_args("boot"))
        self.call("fork", "boot", "--name", "guest")
        self.assertEqual(self.call("diff", "guest", code=1)["error"]["code"], "unsupported")
        self.assertEqual(self.call("exec", "guest", "--reuse", "observe", "--", "true", code=1)
                         ["error"]["code"], "unsupported")
        unavailable = self.root / "broken"
        shutil.copytree(self.bundle, unavailable)
        self.env["SANGUIS_VM_DIR"] = str(unavailable)
        initrd = unavailable / "initrd"
        initrd.chmod(0o600)
        initrd.write_bytes(b"invalid")
        self.assertFalse(self.call("capabilities", *VM)["available"])
        self.assertEqual(self.call("exec", "guest", "--", "touch", sentinel, code=1)["error"]["code"],
                         "invalid_image")
        self.env["SANGUIS_VM_DIR"] = str(self.bundle)
        self.call("exec", "guest", "--", "touch", sentinel, code=1)
        self.assertFalse(sentinel.exists())
        manifest = self.state / "names/guest"
        original = manifest.read_bytes()
        for field, value in (("format", "unknown"), ("generation", "../base"), ("stopped", False)):
            altered = json.loads(original)
            altered["vm"][field] = value
            manifest.write_text(json.dumps(altered))
            self.assertEqual(self.call("exec", "guest", "--", "true", code=1)["error"]["code"],
                             "unsupported_snapshot")
        manifest.write_bytes(original)
        branch = self.call("inspect", "guest")
        for part in ("ram", "state", "disk"):
            file = self.image(branch) / part
            mode = file.stat().st_mode
            file.chmod(0o600)
            with file.open("r+b") as stream:
                first = stream.read(1)
                stream.seek(0)
                stream.write(bytes([first[0] ^ 1]))
                stream.flush()
                self.assertEqual(self.call("exec", "guest", "--", "true", code=1)["error"]["code"],
                                 "invalid_image")
                stream.seek(0)
                stream.write(first)
            file.chmod(mode)
        disk = self.image(branch) / "disk"
        disk.rename(self.root / "disk")
        disk.symlink_to(self.root / "disk")
        self.assertEqual(self.call("checkpoint", "guest", "--name", "bad", code=1)["error"]["code"],
                         "invalid_image")
        self.call("drop", "guest")
        self.assertEqual(digest(self.root / "disk"), branch["vm"]["disk_sha256"])

    def test_client_loss_discards_private_generation(self):
        self.call(*self.prepare, *VM)
        branch = self.call("fork", "base", "--name", "trial")
        marker = os.urandom(24).hex()
        proc = self.start("--json", "exec", "trial", "--", "sh", "-ec",
                          'echo "$1" >partial; sync; sleep 10', "task", marker)
        deadline = time.monotonic() + 8
        machines = self.image(branch).parent
        while not (sockets := list(machines.glob("*/api.sock"))):
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        with sockets[0].with_name("disk").open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as disk:
            while disk.find(marker.encode()) == -1:
                self.assertIsNone(proc.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
        self.assertEqual(self.call("drop", "trial", code=1)["error"]["code"], "busy")
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        vmm = [Path("/proc") / pid / "exe" for pid in children
               if (Path("/proc") / pid / "exe").resolve() == self.bundle / "firecracker"]
        self.assertEqual(len(vmm), 1)
        fds = vmm[0].parent / "fd"
        log = sockets[0].with_name("vmm.log")
        self.assertTrue((fds / "1").is_fifo())
        self.assertTrue((fds / "2").samefile(log))
        self.assertTrue(any(fd.resolve() == log for fd in fds.iterdir() if int(fd.name) > 2))
        self.stop(proc)
        deadline = time.monotonic() + 3
        while vmm[0].exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        result = self.call("exec", "trial", "--", "test", "!", "-e", "partial")
        self.assertEqual(result["vm"]["sequence"], 2)

    def test_first_correct_build(self):
        self.env["PATH"] = f"{self.bundle}:{self.env['PATH']}"
        samples = {}
        archives = set()
        for backend in ("directory", "firecracker"):
            cold = [*self.prepare_args(f"cold-{backend}", backend), "--", *BUILD]
            for mode in ("prepare", "fork_exec"):
                if mode == "fork_exec":
                    base = self.call(*self.prepare_args(backend, backend))
                    self.assertIsNone(base["run"])
                start = time.monotonic_ns()
                if mode == "prepare":
                    result = self.call(*cold)
                else:
                    fork = self.call("fork", backend, "--name", f"trial-{backend}")
                    result = self.call("exec", fork["name"], "--backend", backend, "--", *BUILD)
                self.assertEqual(result["run"]["exit_code"], 0)
                self.output(result, b"result=42\n")
                elapsed = time.monotonic_ns() - start
                self.assertEqual(result["backend"], backend)
                self.assertEqual(result["run"]["argv"], BUILD)
                archives.add(result["archive_sha256"])
                samples[f"{backend}_{mode}"] = {
                    "first_correct_ns": elapsed, "command_ns": result["run"]["duration_ns"],
                    "operation_ns": result["duration_ns"], "stdout_sha256": result["run"]["stdout_sha256"],
                    "fork_ns": fork["duration_ns"] if mode == "fork_exec" else 0,
                    "copy_mode": fork["copy_mode"] if mode == "fork_exec" else result["copy_mode"],
                }
        self.assertEqual(len(archives), 1)
        print(json.dumps({"archive_sha256": archives.pop(), "revision": self.revision,
                          "result": 42, "samples": samples}), flush=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
