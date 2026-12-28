"""Opt-in local KVM conformance and time to the first checked TinyCC result."""

import ctypes
import fcntl
import hashlib
import json
import mmap
import os
from pathlib import Path
import select
import shutil
import signal
import struct
import sys
import time
import unittest
import uuid

from clients import CLI, ClientCase, ROOT


BUILD = ["sh", "-ec", (ROOT / "fixtures/tiny/build.sh").read_text(), "build", "42"]
TINY_SEED = "sh fixtures/tiny/build.sh 41; echo 41 >/tmp/ram; echo 41 >disk"
TINY_EDITS = """
for expected in "$@"; do
    previous=0
    ./tiny || previous=$?
    test "$previous" = "$expected" || exit 23
    test "$(cat /tmp/ram)" = "$previous"
    test "$(cat disk)" = "$previous"
    next=$((previous + 1))
    echo "sequence=$SANGULUM_SEQUENCE"
    sh fixtures/tiny/build.sh "$next"
    echo "$next" >/tmp/ram
    echo "$next" >disk
done
"""
TINY_PROOF = 'cat /tmp/ram disk; result=0; ./tiny || result=$?; echo "$result"'


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class VmConformance:
    def setUp(self):
        super().setUp()
        self.bundle = Path(os.environ["SANGULUM_VM_DIR"])
        self.state = self.home / "v1"
        self.vm = ["--backend", self.backend]
        info = self.call("capabilities", *self.vm)
        self.assertTrue(info["available"], info["reason"])
        self.assertEqual(info["backend"], self.backend)
        if self.backend == "kvm":
            self.assertTrue(info["experimental"])
            self.assertEqual(info["format"], self.format)
        self.assertEqual(info["capabilities"], {
            "filesystem_snapshot": True, "memory_snapshot": True,
            "process_resume": True, "hardware_isolation": True,
        })

    def tearDown(self):
        for name in ("api.sock", "vmm.log", "vm-transition"):
            self.assertFalse(list(self.state.rglob(name)))
        self.assertFalse(list((self.state / "pending").iterdir()))
        for machines in (self.state / "objects").glob("*/machines"):
            self.assertEqual(len(list(machines.iterdir())), 1)

    def image(self, report):
        root = self.state / "objects" / f"{report['name']}.{report['id']}"
        return root / "machines" / report["vm"]["generation"]

    def prepare_args(self, name, backend=None):
        return ["prepare", "--source", self.source, "--rev", "HEAD", "--name", name, "--backend", backend or self.backend]

    def check_image(self, report):
        vm = report["vm"]
        self.assertEqual(report["backend"], self.backend)
        self.assertEqual(report["workspace_path"], "/data/workspace")
        self.assertEqual(report["env"]["SANGULUM_INSTANCE_ID"], report["id"])
        self.assertTrue(vm["stopped"])
        self.assertEqual(vm["format"], self.format)
        if self.backend == "kvm":
            boot = Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()
            self.assertEqual(vm["host_boot_sha256"], hashlib.sha256(boot).hexdigest())
        else:
            self.assertNotIn("host_boot_sha256", vm)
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
        boots = set()
        command = BUILD.copy()
        command[2] = "cat /proc/sys/kernel/random/boot_id\n" + command[2]
        for offset in (0, 4):
            batch = names[offset:offset + 4]
            clients = [self.start("--json", *self.prepare_args(name), "--", *command) for name in batch]
            for name, client in zip(batch, clients):
                result = self.result(client)
                self.assertEqual(result["name"], name)
                self.assertEqual(result["vm"]["sequence"], 1)
                boot = Path(result["run"]["stdout_path"]).read_text().splitlines()[0]
                boots.add(uuid.UUID(boot))
                self.output(result, f"{boot}\nresult=42\n".encode())
            for name in batch:
                self.call("gc", "--collect", "--expire", name)
        self.assertEqual(self.call("list")["objects"], [])
        self.assertEqual(len(boots), len(names))
        print(json.dumps({"cold_starts": len(names), "distinct_boot_ids": len(boots)}), flush=True)

    def test_simultaneous_restores_and_checkpoint(self):
        setup = """
        test "$(ls /sys/class/net)" = lo
        test "$(pwd)" = /data/workspace
        test "$(hostname)" = "$SANGULUM_INSTANCE_ID"
        test -f fixtures/hello/package.blood
        echo ram >/tmp/token
        echo disk >token
        cat /proc/cmdline
        cat /proc/sys/kernel/random/boot_id
        """
        base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", setup)
        self.assertEqual(base["vm"]["sequence"], 1)
        self.check_image(base)
        identity = Path(base["run"]["stdout_path"]).read_bytes()
        args = identity.splitlines()[0].split()
        self.assertIn(b"reboot=k", args)
        self.assertEqual([arg for arg in args if arg.startswith(b"initcall_blacklist=")],
                         [b"initcall_blacklist=i8042_init"])
        boot = uuid.UUID(identity.splitlines()[-1].decode())
        forks = [self.start("--json", "fork", "base", "--name", "left", *self.vm),
                 self.start("--json", "fork", "base", "--name", "right", "--copy", "full")]
        left, right = [self.result(p) for p in forks]
        self.assertIn(left["copy_mode"], ("reflink", "full"))
        self.assertEqual(right["copy_mode"], "full")
        self.assertEqual(len({r["id"] for r in (base, left, right)}), 3)
        self.assertEqual(len({r["vm"]["generation"] for r in (base, left, right)}), 3)
        for part in ("ram", "disk", "state"):
            self.assertEqual(len({(self.image(r) / part).stat().st_ino for r in (base, left, right)}), 3)
            self.assertEqual(len({r["vm"][f"{part}_sha256"] for r in (base, left, right)}), 1)
        for branch in (left, right):
            self.check_image(branch)
            self.assertEqual(branch["parent_id"], base["id"])
        modify = """
        cat /proc/cmdline
        cat /proc/sys/kernel/random/boot_id
        cat /tmp/token token
        test "$(hostname)" = "$SANGULUM_INSTANCE_ID"
        echo "$SANGULUM_INSTANCE_ID $SANGULUM_SEQUENCE"
        echo "ram-$1" >/tmp/token
        echo "disk-$1" >token
        sleep 1
        """
        processes = [self.start("--json", "exec", n, *self.vm, "--", "sh", "-ec", modify, "task", n)
                     for n in ("left", "right")]
        results = [self.result(p) for p in processes]
        runs = [r["run"] for r in results]
        self.assertLess(max(r["started_at_ns"] for r in runs), min(r["finished_at_ns"] for r in runs))
        for branch, result in zip((left, right), results):
            self.output(result, identity + f"ram\ndisk\n{branch['id']} 2\n".encode())
            self.assertEqual(result["vm"]["sequence"], 2)
            self.check_image(result)
        for part in ("ram", "disk"):
            self.assertEqual(len({r["vm"][f"{part}_sha256"] for r in (base, *results)}), 3)
        saved = self.call("checkpoint", "left", "--name", "saved")
        self.assertEqual(saved["source_run_id"], runs[0]["run_id"])
        self.assertEqual(saved["source_id"], left["id"])
        self.check_image(saved)
        self.call("exec", "left", "--", "sh", "-ec", "rm /tmp/token token")
        for untouched in (base, results[1], saved):
            self.check_image(untouched)
            self.assertEqual(self.call("inspect", untouched["name"])["vm"], untouched["vm"])
        child = self.call("fork", "saved", "--name", "child")
        leaves = []
        for name, origin in (("child", "left"), ("right", "right")):
            result = self.call("exec", name, "--", "cat", "/proc/sys/kernel/random/boot_id", "/tmp/token", "token")
            self.output(result, f"{boot}\nram-{origin}\ndisk-{origin}\n".encode())
            self.assertEqual(result["vm"]["sequence"], 3)
            leaves.append(result)
        self.assertEqual(child["parent_id"], saved["id"])
        self.call("fork", "base", "--name", "original")
        restored = self.call("exec", "original", "--", "cat", "/proc/sys/kernel/random/boot_id", "/tmp/token", "token")
        self.output(restored, f"{boot}\nram\ndisk\n".encode())
        self.assertEqual(restored["vm"]["sequence"], 2)
        self.assertEqual({row["backend"] for row in self.call("list")["objects"]}, {self.backend})
        self.assertEqual(self.call("gc", "--collect", "--expire", "base", code=1)["error"]["code"], "referenced")
        for name in ("child", "left", "right", "original"):
            self.assertEqual(self.call("drop", name)["state"], "dropped")
        for name in ("saved", "base"):
            self.call("gc", "--collect", "--expire", name)
        self.assertEqual(self.call("list")["objects"], [])
        self.assertFalse(list((self.state / "objects").iterdir()))
        lineage = (base, *results, *leaves, restored)
        self.assertEqual(len({r["vm"]["generation"] for r in lineage}), len(lineage))
        print(json.dumps({"restore_overlap": True, "fork_modes": [left["copy_mode"], right["copy_mode"]],
                          "worker_sequences": [1, 2, 3], "objects_after_gc": 0, "guest_boot_id": str(boot),
                          "instances": [r["id"] for r in lineage],
                          "generations": [r["vm"] for r in lineage]}), flush=True)

    def test_literal_transport_and_unpublishable_commands(self):
        failed = self.call(*self.prepare, *self.vm, "--", "sh", "-c", "exit 17", code=17)
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(self.call("list")["objects"], [])
        self.call(*self.prepare, *self.vm)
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
            (["sh", "-c", "head -c 8193 /dev/zero >&2"], "guest_limit"),
            (["sh", "-c", "printf 'SG1 stale\\n' >/dev/ttyS0"], "guest_protocol"),
            (["printf", "%s", "a" * 3400], "guest_limit"),
        ]:
            rejected = self.call("exec", "trial", "--", *command, code=1)
            self.assertEqual(rejected["error"]["code"], error)
            self.assertNotIn("run", rejected)
            inspected = self.call("inspect", "trial")
            self.assertEqual(inspected["vm"], result["vm"])
            self.assertEqual(inspected["run"], result["run"])
        self.output(self.call("exec", "trial", "--", "cat", "flag"), b"saved\n")
        streams = r"head -c 8192 /dev/zero; head -c 8192 /dev/zero | tr '\000' '\377' >&2"
        self.output(self.call("exec", "trial", "--", "sh", "-ec", streams), bytes(8192), b"\xff" * 8192)

    def test_fail_closed(self):
        self.assertEqual(self.call("capabilities")["backend"], "directory")
        directory = self.call(*self.prepare)
        self.assertFalse(directory["capabilities"]["hardware_isolation"])
        self.call("fork", "base", "--name", "host")
        sentinel = self.root / "host-marker"
        guard = self.call("exec", "host", *self.vm, "--", "touch", sentinel, code=1)
        self.assertEqual(guard["error"]["code"], "backend_mismatch")
        self.call(*self.prepare_args("boot"))
        self.call("fork", "boot", "--name", "guest")
        other = "firecracker" if self.backend == "kvm" else "kvm"
        self.assertEqual(self.call("exec", "guest", "--backend", other, "--", "touch", sentinel, code=1)
                         ["error"]["code"], "backend_mismatch")
        self.assertEqual(self.call("export", "guest", "--output", sentinel, code=1)["error"]["code"], "unsupported")
        self.assertEqual(self.call("diff", "guest", code=1)["error"]["code"], "unsupported")
        self.assertEqual(self.call("exec", "guest", "--reuse", "observe", "--", "true", code=1)
                         ["error"]["code"], "unsupported")
        unavailable = self.root / "broken"
        shutil.copytree(self.bundle, unavailable)
        self.env["SANGULUM_VM_DIR"] = str(unavailable)
        initrd = unavailable / "initrd"
        initrd.chmod(0o600)
        initrd.write_bytes(b"invalid")
        self.assertFalse(self.call("capabilities", *self.vm)["available"])
        self.assertEqual(self.call("exec", "guest", "--", "touch", sentinel, code=1)["error"]["code"],
                         "invalid_image")
        self.env["SANGULUM_VM_DIR"] = str(self.bundle)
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
        self.call(*self.prepare, *self.vm)
        branch = self.call("fork", "base", "--name", "trial")
        self.cancel_generation(branch)
        self.call("drop", "trial")

    def test_project_limits_cover_images_and_live_controller(self):
        self.call(*self.limit_args(memory=255))
        self.assertIn("memory", self.limited(*self.prepare, *self.vm))
        self.call(*self.limit_args(disk=129))
        self.assertIn("disk", self.limited(*self.prepare, *self.vm))
        self.call(*self.limit_args())
        self.call(*self.prepare, *self.vm)
        observed = self.call("limits")["observed_bytes"]
        self.assertGreaterEqual(observed, 128 << 20)
        self.call(*self.limit_args(disk=(observed >> 20) + 128))
        self.limited("fork", "base", "--name", "trial", "--copy", "full")
        self.call(*self.limit_args(memory=255))
        self.limited("fork", "base", "--name", "trial")
        self.call(*self.limit_args())
        branch = self.call("fork", "base", "--name", "trial")
        image = self.image(branch)
        observed = self.call("limits")["observed_bytes"]
        self.assertGreaterEqual(observed, 256 << 20)
        self.call(*self.limit_args(disk=(observed >> 20) + 128))
        self.limited("exec", "trial", "--", "touch", "partial")
        self.limited("checkpoint", "trial", "--name", "saved")
        self.assertEqual(list(image.parent.iterdir()), [image])
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        self.call(*self.limit_args(workers=1))
        self.cancel_generation(branch, limited=True)
        self.counters(0, 0, 0, 0)
        self.call("checkpoint", "trial", "--name", "saved")
        self.assertGreaterEqual(self.call("limits")["observed_bytes"], 384 << 20)
        self.call("drop", "trial")

    def cancel_generation(self, branch, limited=False):
        self.abandon_generation(branch, limited)
        result = self.call("exec", "trial", "--", "test", "!", "-e", "partial")
        self.assertEqual(result["vm"]["sequence"], 2)
        current = self.image(result)
        self.assertEqual(list(current.parent.iterdir()), [current])
        self.assertFalse((current.parent.parent / "vm-transition").exists())

    def abandon_generation(self, branch, limited=False):
        marker = os.urandom(24).hex()
        proc = self.start("--json", "exec", "trial", "--", "sh", "-ec",
                          'echo 99 >/tmp/ram; echo 99 >disk; echo "$1" >partial; sync; sleep 6', "task", marker)
        deadline = time.monotonic() + 8
        machines = self.image(branch).parent
        while not (disks := [p for p in machines.glob("*/disk")
                             if p.parent != self.image(branch) and p.stat().st_size == 32 << 20]):
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        with disks[0].open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as disk:
            while disk.find(marker.encode()) == -1:
                self.assertIsNone(proc.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
        self.assertEqual(self.call("drop", "trial", code=1)["error"]["code"], "busy")
        worker = self.worker(proc, disks[0])
        controller = self.pidfd(int(worker.name))
        for flag in ("--dry-run", "--collect"):
            self.assertEqual(self.call("gc", flag, code=1)["error"]["code"], "busy")
            self.assertTrue(disks[0].exists())
        if limited:
            self.assertTrue(any(fd.resolve() == self.state / "limits" for fd in (worker / "fd").iterdir()))
            self.assertEqual(self.counters(1, 1, 256, 130)["available_width"], 0)
            self.limited("fork", "base", "--name", "other")
            self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
        self.stop(proc)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        self.assertTrue(self.exited(controller, 3000))
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        return disks[0].parent

    def recoverable_branch(self):
        limits = self.limit_args(workers=3, cpu=3, memory=384, disk=400, job_memory=8, job_disk=8)
        policy = self.call(*limits)["policy"]
        base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", "echo 41 >/tmp/ram; echo 41 >disk")
        branch = self.call("fork", "base", "--name", "trial")
        return policy, base, branch

    def interrupt_at(self, target, branch=None):
        create, moved, attrib, deleted, opened, directory = 0x100, 0x80, 4, 0x200, 0x20, 0x40000000
        libc = ctypes.CDLL(None, use_errno=True)
        fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        self.assertGreaterEqual(fd, 0)
        watches = {}

        def watch(path, kind, mask=create | moved | attrib | deleted):
            wd = libc.inotify_add_watch(fd, os.fsencode(path), mask)
            self.assertGreaterEqual(wd, 0, (path, ctypes.get_errno()))
            watches[wd] = (kind, path)

        def boundary(wd, mask, name):
            kind, path = watches[wd]
            if kind == "objects" and mask & create:
                root = path / name
                watch(root, "root")
                if (root / "logs").exists():
                    watch(root / "logs", "logs")
            elif kind == "root" and name == "logs" and mask & create:
                watch(path / name, "logs")
            elif kind == "logs" and mask & create and mask & directory:
                attempt = path / name
                watch(attempt, "controller")
                if (attempt / "vmm.log").exists():
                    return "log"
            elif kind == "controller":
                if mask & create and name == "vmm.log":
                    return "log"
                if name == "api.sock":
                    return "closed" if mask & deleted else "api"
            elif kind == "executable" and "log" in seen:
                return "launch"
            elif kind == "source" and name == "ram" and "api" in seen:
                return "restoring"
            elif kind == "machines" and mask & create:
                watch(path / name, "stage")
            elif kind == "stage" and name in ("ram", "state"):
                if mask & create:
                    return name
                if mask & attrib and (path / name).stat().st_mode & 0o777 == 0o400:
                    return f"seal-{name}"
            elif kind == "names" and name == "trial" and mask & moved:
                return "published"
            elif kind == "root" and name == "vm-transition" and mask & moved:
                if target == "begin":
                    return "begin"
                change = json.loads((path / name).read_bytes().splitlines()[0])
                staged = change["staged"]
                if not staged["writing"]:
                    return "sealed"
                if any(p["name"] == "ram" and not p["bytes"] for p in staged["parts"]):
                    return "registered"
                if len(staged["parts"]) == 1 and staged["parts"][0]["bytes"] == 32 << 20:
                    return "copied"

        seen = []
        try:
            if target == "launch":
                watch(CLI, "executable", opened)
            watch(self.state / "names", "names")
            if branch is None:
                watch(self.state / "objects", "objects")
                args = [*self.prepare, *self.vm, "--", "sleep", "10"]
            else:
                machines = self.image(branch).parent
                if target == "restoring":
                    watch(self.image(branch), "source", opened)
                watch(machines, "machines")
                watch(machines.parent, "root")
                watch(machines.parent / "logs", "logs")
                args = ["exec", "trial", "--", "sh", "-ec", "echo 42 >/tmp/ram; echo 42 >disk"]
            proc = self.start("--json", *args)
            pidfd = self.pidfd(proc.pid)
            deadline = time.monotonic() + 10
            while target not in seen:
                ready, _, _ = select.select([fd, pidfd], [], [], max(0, deadline - time.monotonic()))
                self.assertIn(fd, ready, (target, seen))
                batch = os.read(fd, 65536)
                pos = 0
                while pos < len(batch):
                    wd, mask, _, size = struct.unpack_from("=iIII", batch, pos)
                    name = os.fsdecode(batch[pos + 16:pos + 16 + size].rstrip(b"\0"))
                    pos += 16 + size
                    event = boundary(wd, mask, name)
                    if event:
                        seen.append(event)
                    if event == target:
                        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                        break
        finally:
            os.close(fd)
        start = time.monotonic()
        proc.communicate(timeout=3)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        self.reap_orphans()
        drain = time.monotonic() - start
        self.assertLess(drain, 3, (target, seen))
        return drain

    def recover_at(self, target, base, limited=True):
        branch = self.call("fork", "base", "--name", "trial")
        drain = self.interrupt_at(target, branch)
        current = self.call("inspect", "trial")
        published = target == "published"
        self.assertEqual(current["vm"]["sequence"], branch["vm"]["sequence"] + int(published))
        if not published:
            self.assertEqual(current["vm"], branch["vm"])
        image = self.image(current)
        stale, = [path for path in image.parent.iterdir() if path != image]
        self.assertLessEqual({p.name for p in stale.iterdir()}, {"disk", "ram", "state"})
        attempts = {p for p in (image.parent.parent / "logs").iterdir() if p.is_dir()}
        before = self.counters(0, 0, 0, 0)
        self.assertEqual(before["enabled"], limited)
        if limited:
            self.assertEqual(before["policy"]["disk_mib"], 400)
        self.collect_generation(stale, current)
        clean = self.counters(0, 0, 0, 0)
        self.assertEqual(clean["policy"], before["policy"])
        if target != "begin":
            self.assertGreaterEqual(before["observed_bytes"] - clean["observed_bytes"], 32 << 20)
        retry = self.call("exec", "trial", "--", "cat", "/tmp/ram", "disk")
        self.output(retry, b"42\n42\n" if published else b"41\n41\n")
        self.assertEqual({p for p in (image.parent.parent / "logs").iterdir() if p.is_dir()}, attempts)
        self.check_image(base)
        self.call("drop", "trial")
        self.assertFalse(image.parent.parent.exists())
        print(json.dumps({"backend": self.backend, "interrupt": target, "limited": limited,
                          "drain_s": drain, "sequence": current["vm"]["sequence"],
                          "before": before["observed_bytes"], "after": clean["observed_bytes"],
                          "retry": 42 if published else 41}), flush=True)

    def test_interrupted_stage_outputs(self):
        self.adopt_orphans()
        _, base, _ = self.recoverable_branch()
        self.call("drop", "trial")
        for target in ("begin", "copied", "ram", "registered", "state", "seal-state", "seal-ram", "sealed", "published"):
            with self.subTest(target=target):
                self.recover_at(target, base)
        self.call("gc", "--collect", "--expire", "base")
        self.assertFalse(list((self.state / "objects").iterdir()))

    def test_interrupted_seal_rejects_changed_files(self):
        self.adopt_orphans()
        _, base, branch = self.recoverable_branch()
        self.interrupt_at("seal-state", branch)
        current = self.image(branch)
        stage, = [p for p in current.parent.iterdir() if p != current]
        state = stage / "state"
        state.chmod(0o600)
        with state.open("r+b") as output:
            output.write(b"changed")
        state.chmod(0o400)
        for flag in ("--dry-run", "--collect"):
            self.assertEqual(self.call("gc", flag, code=1)["error"]["code"], "invalid_state")
            self.assertTrue(state.read_bytes().startswith(b"changed"))
        self.check_image(branch)
        self.check_image(base)
        self.call("drop", "trial")
        self.call("gc", "--collect", "--expire", "base")

    def collect_generation(self, stale, current):
        name = self.state / "names/trial"
        manifest = name.read_bytes()
        dry = self.call("gc", "--dry-run")
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["candidates"], [stale.name])
        self.assertEqual(dry["collected"], [])
        self.assertTrue(stale.is_dir())
        self.assertEqual(self.call("gc", "--collect")["collected"], [stale.name])
        self.assertFalse(stale.exists())
        self.assertEqual(self.call("gc", "--collect")["collected"], [])
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        self.assertEqual(name.read_bytes(), manifest)
        self.check_image(current)

    def test_idle_gc_restores_vm_capacity_after_client_loss(self):
        policy, base, branch = self.recoverable_branch()
        initial = self.counters(0, 0, 0, 0)["observed_bytes"]
        self.assertLessEqual(initial + (130 << 20), 400 << 20)
        stage = self.abandon_generation(branch, limited=True)
        retained = self.counters(0, 0, 0, 0)["observed_bytes"]
        self.assertGreaterEqual(retained - initial, 32 << 20)
        cmd = ["exec", "trial", "--", "sh", "-ec", "test ! -e partial; cat /tmp/ram disk"]
        self.assertIn("disk", self.limited(*cmd))
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        for directory in ("locks", "runners"):
            with (self.state / directory / ".trial.lock").open("rb") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertEqual(self.call("gc", "--collect", code=1)["error"]["code"], "busy")
                self.assertTrue(stage.is_dir())
        unknown = stage.parent / str(uuid.uuid4())
        unknown.mkdir(mode=0o700)
        with (unknown / "disk").open("wb") as disk:
            disk.truncate(32 << 20)
        (unknown / "disk").chmod(0o600)
        self.collect_generation(stage, branch)
        self.assertEqual((unknown / "disk").stat().st_size, 32 << 20)
        (unknown / "disk").unlink()
        unknown.rmdir()
        clean = self.counters(0, 0, 0, 0)
        self.assertEqual(clean["policy"], policy)
        self.assertLessEqual(clean["observed_bytes"], retained - (32 << 20))
        self.check_image(base)
        retry = self.call(*cmd)
        self.output(retry, b"41\n41\n")
        self.assertEqual(retry["vm"]["sequence"], 2)
        failed = self.call("exec", "trial", "--", "sh", "-ec", "echo 42 >disk; exit 23", code=23)
        self.assertEqual(failed["run"]["exit_code"], 23)
        self.assertEqual(self.call("inspect", "trial")["vm"], failed["vm"])
        self.output(self.call(*cmd), b"41\n42\n")
        saved = self.call("checkpoint", "trial", "--name", "saved")
        self.check_image(saved)
        self.call("drop", "trial")
        for name in ("saved", "base"):
            self.call("gc", "--collect", "--expire", name)
        self.assertEqual(self.call("list")["objects"], [])
        self.assertFalse(list((self.state / "objects").iterdir()))
        self.assertEqual(self.counters(0, 0, 0, 0)["policy"], policy)
        print(json.dumps({"vm_gc": self.backend, "disk_mib": policy["disk_mib"], "initial_bytes": initial,
                          "retained_bytes": retained, "clean_bytes": clean["observed_bytes"],
                          "retry": [41, 41], "nonzero_committed": 23, "objects_after_expiry": 0}), flush=True)

    def interrupt_publication(self, branch, published):
        prior = self.image(branch)
        name = self.state / "names/trial"
        manifest = name.read_bytes()
        proc = self.start("--json", "exec", "trial", "--", "sh", "-ec", "echo 42 >/tmp/ram; echo 42 >disk")
        deadline = time.monotonic() + 8
        while True:
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline)
            if published and name.read_bytes() != manifest:
                break
            if not published and any(
                path.name == "ram" and path.parent.parent == prior.parent and path.parent != prior
                for path in (fd.resolve() for fd in Path(f"/proc/{proc.pid}/fd").glob("*"))
            ):
                break
            time.sleep(0.002)
        self.stop(proc)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        self.assertEqual(name.read_bytes() != manifest, published)
        current = self.call("inspect", "trial")
        stale, = [p for p in prior.parent.iterdir() if p != self.image(current)]
        self.assertEqual(stale == prior, published)
        self.assertEqual({p.name for p in stale.iterdir()}, {"state", "ram", "disk"})
        self.assertEqual((stale / "ram").stat().st_size, 96 << 20)
        return stale, current

    def test_idle_gc_respects_atomic_generation_switch(self):
        policy, base, branch = self.recoverable_branch()
        for published, expected in ((False, 41), (True, 42)):
            stale, current = self.interrupt_publication(branch, published)
            self.assertEqual(current["vm"]["sequence"], branch["vm"]["sequence"] + int(published))
            self.limited("exec", "trial", "--", "true")
            self.collect_generation(stale, current)
            branch = self.call("exec", "trial", "--", "cat", "/tmp/ram", "disk")
            self.output(branch, f"{expected}\n{expected}\n".encode())
            self.assertEqual(self.counters(0, 0, 0, 0)["policy"], policy)
            self.check_image(base)

    def test_gc_preserves_unverified_vm_paths(self):
        _, base, branch = self.recoverable_branch()
        current = self.image(branch)
        machines = current.parent
        unrelated = machines / str(uuid.uuid4())
        unrelated.mkdir(mode=0o700)
        outside = self.root / "outside"
        outside.write_bytes(b"untouched")
        (unrelated / "disk").write_bytes(b"keep")
        link = machines / str(uuid.uuid4())
        link.symlink_to(self.root, target_is_directory=True)
        self.assertEqual(self.call("gc", "--collect")["collected"], [])
        branch = self.call("exec", "trial", "--", "true")
        current = self.image(branch)
        stage = self.abandon_generation(branch, limited=True)
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [stage.name])

        def rejected():
            for flag in ("--dry-run", "--collect"):
                failure = self.call("gc", flag, code=1)
                self.assertIn(failure["error"]["code"], ("invalid_image", "invalid_state", "unsafe_path"))
                self.assertEqual(outside.read_bytes(), b"untouched")
                self.assertTrue(stage.is_dir())

        journal = machines.parent / "vm-transition"
        saved = journal.read_bytes()
        journal.unlink()
        self.assertEqual(self.call("gc", "--collect")["collected"], [])
        self.assertTrue((stage / "disk").is_file())
        journal.write_bytes(saved[:-1])
        rejected()
        journal.write_bytes(saved)
        for path in (journal, machines, stage, stage / "disk"):
            hidden = path.with_name("hidden")
            path.rename(hidden)
            path.symlink_to(hidden)
            rejected()
            path.unlink()
            hidden.rename(path)
        disk = stage / "disk"
        (stage / "unknown").write_bytes(b"keep")
        rejected()
        self.assertEqual((stage / "unknown").read_bytes(), b"keep")
        (stage / "unknown").unlink()
        disk.rename(self.root / "abandoned")
        disk.symlink_to(outside)
        rejected()
        disk.unlink()
        disk.hardlink_to(outside)
        rejected()
        disk.unlink()
        shutil.copyfile(self.root / "abandoned", disk)
        disk.chmod(0o600)
        rejected()
        self.assertEqual((unrelated / "disk").read_bytes(), b"keep")
        self.assertTrue(link.is_symlink())
        self.check_image(branch)
        self.check_image(base)
        self.call("drop", "trial")
        self.assertEqual(outside.read_bytes(), b"untouched")

    def test_gc_rejects_changed_current_and_retired_images(self):
        _, base, branch = self.recoverable_branch()
        stale, current = self.interrupt_publication(branch, True)
        for target in (stale, self.image(current)):
            with (target / "disk").open("r+b") as disk:
                disk.write(b"changed")
            for flag in ("--dry-run", "--collect"):
                failure = self.call("gc", flag, code=1)
                expected = "invalid_state" if target == stale else "invalid_image"
                self.assertEqual(failure["error"]["code"], expected)
                self.assertTrue((stale / "disk").is_file())
                self.assertTrue((self.image(current) / "disk").is_file())
        self.check_image(base)
        self.call("drop", "trial")

    def test_dependent_build_publication(self):
        limits = self.limit_args(workers=1, cpu=1, memory=512, disk=640, job_cpu=1, job_memory=256, job_disk=130)
        policy = self.call(*limits)["policy"]
        base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", TINY_SEED)
        self.output(base, b"result=41\n")
        self.assertEqual(base["vm"]["sequence"], 1)
        edit = ["exec", "trial", *self.vm, "--", "sh", "-ec", TINY_EDITS, "edit"]
        for groups in [((41, 42),), ((41,), (42,))]:
            with self.subTest(groups=groups):
                branch = self.call("fork", "base", "--name", "trial")
                self.assertEqual(branch["parent_id"], base["id"])
                for sequence, group in enumerate(groups, 2):
                    previous = branch
                    branch = self.call(*edit, *map(str, group))
                    self.assertEqual(branch["vm"]["sequence"], sequence)
                    self.assertNotEqual(branch["vm"]["generation"], previous["vm"]["generation"])
                    self.assertEqual(branch["run_ids"], [*previous["run_ids"], branch["run"]["run_id"]])
                    expected = "".join(f"sequence={sequence}\nresult={n + 1}\n" for n in group)
                    self.output(branch, expected.encode())
                saved = self.call("checkpoint", "trial", "--name", "saved")
                self.assertEqual(saved["source_run_id"], branch["run"]["run_id"])
                self.assertEqual(saved["vm"]["sequence"], 1 + len(groups))
                self.call("drop", "trial")
                child = self.call("fork", "saved", "--name", "child")
                self.assertEqual(child["parent_id"], saved["id"])
                proof = self.call("exec", "child", *self.vm, "--", "sh", "-ec", TINY_PROOF)
                self.assertEqual(proof["vm"]["sequence"], 2 + len(groups))
                self.output(proof, b"43\n43\n43\n")
                self.call("drop", "child")
                self.call("gc", "--collect", "--expire", "saved")

        self.call("fork", "base", "--name", "trial")
        failed = self.call(*edit, "41", "41", code=23)
        self.assertEqual(failed["run"]["exit_code"], 23)
        self.output(failed, b"sequence=2\nresult=42\n")
        self.assertEqual(self.call("inspect", "trial")["vm"], failed["vm"])
        partial = self.call("exec", "trial", *self.vm, "--", "sh", "-ec", TINY_PROOF)
        self.assertEqual(partial["vm"]["sequence"], 3)
        self.output(partial, b"42\n42\n42\n")
        self.assertEqual(self.call("inspect", "base")["vm"], base["vm"])
        self.check_image(base)
        self.call("drop", "trial")
        self.call("gc", "--collect", "--expire", "base")
        self.assertEqual(self.call("list")["objects"], [])
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        self.assertEqual(self.counters(0, 0, 0, 0)["policy"], policy)

    def test_first_correct_build(self):
        self.env["PATH"] = f"{self.bundle}:{self.env['PATH']}"
        samples = {}
        archives = set()
        backends = ("directory", "firecracker") if self.backend == "firecracker" else ("kvm",)
        for backend in backends:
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


class Firecracker(VmConformance, ClientCase):
    backend = "firecracker"
    format = "fc-1.19.0-v13-full-x86_64"

    def worker(self, proc, disk):
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        vmm = [Path("/proc") / pid for pid in children
               if (Path("/proc") / pid / "exe").resolve() == self.bundle / "firecracker"]
        self.assertEqual(len(vmm), 1)
        fds = vmm[0] / "fd"
        log = (fds / "2").resolve(strict=True)
        self.assertEqual(log.name, "vmm.log")
        self.assertEqual(log.parent.parent, disk.parents[2] / "logs")
        self.assertRegex((vmm[0] / "status").read_text(), r"(?m)^NoNewPrivs:\s+1$")
        self.assertTrue((fds / "1").is_fifo())
        self.assertTrue((fds / "2").samefile(log))
        self.assertTrue(any(fd.resolve() == log for fd in fds.iterdir() if int(fd.name) > 2))
        return vmm[0]

    def test_controller_launch_cancellation(self):
        self.adopt_orphans()
        self.call("list")
        for limited in (False, True):
            if limited:
                self.call(*self.limit_args(workers=3, cpu=3, memory=384, disk=400, job_memory=8, job_disk=8))
            for target in ("log", "launch", "api"):
                with self.subTest(cold=target, limited=limited):
                    drain = self.interrupt_at(target)
                    self.assertEqual(self.call("list")["objects"], [])
                    self.assertFalse(list((self.state / "objects").iterdir()))
                    self.assertEqual(self.counters(0, 0, 0, 0)["enabled"], limited)
                    print(json.dumps({"cold": target, "limited": limited, "drain_s": drain}), flush=True)
            base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", "echo 41 >/tmp/ram; echo 41 >disk")
            for target in ("log", "launch", "api", "restoring", "closed"):
                with self.subTest(restore=target, limited=limited):
                    self.recover_at(target, base, limited)
            self.call("gc", "--collect", "--expire", "base")
            self.assertFalse(list((self.state / "objects").iterdir()))


class Kvm(VmConformance, ClientCase):
    backend = "kvm"
    format = "kvm-x86_64-linux-full-v1"

    def queue_index(self, report):
        image = self.image(report)
        self.assertEqual(digest(image / "state"), report["vm"]["state_sha256"])
        session = json.loads((image / "state").read_bytes())["session"]
        self.assertEqual(session["uart"]["sequence"], report["vm"]["sequence"])
        device = session["block"]
        self.assertEqual((device["version"], device["features"]), (1, (1 << 1) | (1 << 9)))
        queue = device["queue"]
        self.assertIn(queue["index"], range(65536))
        with (image / "ram").open("rb") as ram:
            for ring in ("avail", "used"):
                ram.seek(queue[ring] + 2)
                self.assertEqual(ram.read(2), queue["index"].to_bytes(2, "little"))
        return queue["index"]

    def test_negotiated_limit_and_large_writes(self):
        limits = "(cd /sys/block/vda/queue; cat max_segment_size max_segments)"
        write = """
        dd if=/dev/zero of=read.bin bs=4096 count="$1" 2>/tmp/dd-err
        sync
        printf boundary | dd of=read.bin bs=1 seek=1048572 conv=notrunc 2>/tmp/dd-err
        sync
        sha256sum read.bin
        """

        def expected(mib):
            data = bytearray(mib << 20)
            data[1048572:1048580] = b"boundary"
            return f"{hashlib.sha256(data).hexdigest()}  read.bin\n".encode()

        header = b"1048576\n1\n"
        base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", limits + write, "write", "4096")
        self.output(base, header + expected(16))
        self.queue_index(base)
        self.call("fork", "base", "--name", "trial")
        script = limits + "\nsha256sum read.bin\n" + write
        branch = self.call("exec", "trial", "--", "sh", "-ec", script, "write", "2048")
        self.output(branch, header + expected(16) + expected(8))
        self.queue_index(branch)
        resumed = self.call("exec", "trial", "--", "sha256sum", "read.bin")
        self.output(resumed, expected(8))
        self.assertEqual(resumed["vm"]["sequence"], 3)
        self.check_image(base)
        self.check_image(resumed)

    def test_transfer_budget_rolls_back(self):
        setup = "dd if=/dev/zero of=read.bin bs=1048576 count=16 2>/tmp/dd-err"
        self.call(*self.prepare, *self.vm, "--", "sh", "-ec", setup)
        self.call("fork", "base", "--name", "trial")
        reads = """
        i=0
        while [ "$i" -lt "$1" ]; do
            dd if=read.bin of=/dev/null iflag=direct bs=1048576 count=16 2>/tmp/dd-err
            i=$((i+1))
        done
        echo completed
        """
        prior = self.call("exec", "trial", "--", "sh", "-ec", reads, "read", "15")
        self.output(prior, b"completed\n")
        name = self.state / "names/trial"
        manifest = name.read_bytes()
        script = "touch partial /tmp/partial; sync\n" + reads
        rejected = self.call("exec", "trial", "--", "sh", "-ec", script, "read", "16", code=1)
        self.assertEqual(rejected["error"]["code"], "kvm_block")
        self.assertIn("transfer budget", rejected["error"]["message"])
        self.assertNotIn("run", rejected)
        self.assertEqual(name.read_bytes(), manifest)
        self.assertEqual(self.call("inspect", "trial")["vm"], prior["vm"])
        self.check_image(prior)
        recovered = self.call("exec", "trial", "--", "sh", "-ec", "test ! -e partial; test ! -e /tmp/partial")
        self.assertEqual(recovered["vm"]["sequence"], prior["vm"]["sequence"] + 1)

    def test_guest_disk_full_commits_failed_command(self):
        self.call(*self.prepare, *self.vm)
        branch = self.call("fork", "base", "--name", "trial")
        failed = self.call("exec", "trial", "--", "dd", "if=/dev/zero", "of=fill", "bs=4096", "count=8192", code=1)
        self.assertNotIn("error", failed)
        self.assertEqual(failed["run"]["exit_code"], 1)
        self.assertIn(b"No space left on device", Path(failed["run"]["stderr_path"]).read_bytes())
        self.assertEqual(failed["vm"]["sequence"], branch["vm"]["sequence"] + 1)
        self.assertEqual(self.call("inspect", "trial")["vm"], failed["vm"])
        recovered = self.call("exec", "trial", "--", "sh", "-ec", "test -s fill; rm fill; echo ok >flag; cat flag")
        self.output(recovered, b"ok\n")

    def test_queue_wrap_and_late_fork(self):
        setup = """
        dd if=/dev/zero of=read.bin bs=4096 count=128 2>/tmp/dd-err
        printf Start | dd of=read.bin conv=notrunc 2>/tmp/dd-err
        cat /proc/sys/kernel/random/boot_id
        """
        base = self.call(*self.prepare, *self.vm, "--", "sh", "-ec", setup)
        boot = Path(base["run"]["stdout_path"]).read_bytes()
        prior = self.queue_index(base)
        self.call("fork", "base", "--name", "trial")
        script = """
        i=0
        while [ "$i" -lt 64 ]; do
            dd if=read.bin bs=4096 count=128 iflag=direct 2>/tmp/dd-err
            i=$((i+1))
        done | sha256sum
        cat /proc/sys/kernel/random/boot_id
        """
        block = b"Start" + bytes((512 << 10) - 5)
        expected = hashlib.sha256(block * 64).hexdigest().encode() + b"  -\n" + boot
        indices = [prior]
        for sequence in range(2, 10):
            result = self.call("exec", "trial", "--", "sh", "-ec", script)
            self.output(result, expected)
            self.assertEqual(result["vm"]["sequence"], sequence)
            current = self.queue_index(result)
            self.assertGreaterEqual((current - prior) % 65536, 8192)
            indices.append(current)
            prior = current
        self.assertTrue(any(b < a for a, b in zip(indices, indices[1:])))
        saved = self.call("checkpoint", "trial", "--name", "saved")
        child = self.call("fork", "saved", "--name", "child")
        self.assertEqual(self.queue_index(saved), prior)
        self.assertEqual(self.queue_index(child), prior)
        leaf = self.call("exec", "child", "--", "sh", "-ec", "touch late; sha256sum read.bin; cat /proc/sys/kernel/random/boot_id")
        self.output(leaf, hashlib.sha256(block).hexdigest().encode() + b"  read.bin\n" + boot)
        self.assertNotEqual(self.queue_index(leaf), prior)
        self.call("exec", "trial", "--", "test", "!", "-e", "late")
        self.check_image(base)
        print(json.dumps({"queue_indices": indices, "late_fork_verified": True}), flush=True)

    def worker(self, proc, disk):
        children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
        self.assertEqual(len(children), 1)
        worker = Path("/proc") / children[0]
        self.assertIn(b"__kvm_run", (worker / "cmdline").read_bytes().split(b"\0"))
        self.assertEqual((worker / "task" / worker.name / "children").read_text(), "")
        self.assertIn("kvm-vcpu", (worker / "maps").read_text())
        self.assertTrue(any(fd.resolve() == disk for fd in (worker / "fd").iterdir()))
        return worker

    def wait_for_vcpu(self, proc):
        deadline = time.monotonic() + 5
        while True:
            children = Path(f"/proc/{proc.pid}/task/{proc.pid}/children").read_text().split()
            if len(children) == 1:
                child = Path("/proc") / children[0]
                try:
                    if "kvm-vcpu" in (child / "maps").read_text():
                        return child
                except (FileNotFoundError, ProcessLookupError):
                    pass
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def test_interrupted_cold_boot_is_recoverable(self):
        proc = self.start("--json", *self.prepare, *self.vm, "--", "sleep", "20")
        worker = self.wait_for_vcpu(proc)
        self.stop(proc)
        deadline = time.monotonic() + 3
        while worker.exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(self.call("list")["objects"], [])
        self.assertFalse(list((self.state / "objects").iterdir()))
        self.assertEqual(self.call(*self.prepare, *self.vm)["vm"]["sequence"], 1)

    def test_changed_stage_cannot_replace_the_committed_generation(self):
        self.call(*self.prepare, *self.vm)
        branch = self.call("fork", "base", "--name", "trial")
        image = self.image(branch)
        proc = self.start("--json", "exec", "trial", "--", "sh", "-ec", "touch partial; sleep 1")
        self.wait_for_vcpu(proc)
        proc.send_signal(signal.SIGSTOP)
        try:
            stage, = [p for p in image.parent.iterdir() if p != image]
            deadline = time.monotonic() + 5
            while not (stage / "state").exists():
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            with (stage / "disk").open("r+b") as disk:
                disk.seek(-1, os.SEEK_END)
                changed = disk.read(1)[0] ^ 1
                disk.seek(-1, os.SEEK_END)
                disk.write(bytes([changed]))
        finally:
            proc.send_signal(signal.SIGCONT)
        failure = self.result(proc, 1)
        self.assertEqual(failure["error"]["code"], "invalid_image")
        self.assertNotIn("run", failure)
        self.assertEqual(list(image.parent.iterdir()), [image])
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        self.call("exec", "trial", "--", "test", "!", "-e", "partial")

    def test_minimal_bundle_and_unsupported_operations(self):
        private = self.root / "direct"
        private.mkdir(mode=0o700)
        for name in ("kernel", "initrd", "mkfs"):
            shutil.copyfile(self.bundle / name, private / name)
            (private / name).chmod(0o500 if name == "mkfs" else 0o400)
        self.env["SANGULUM_VM_DIR"] = str(private)
        self.assertTrue(self.call("capabilities", *self.vm)["available"])
        self.assertFalse(self.call("capabilities", "--backend", "firecracker")["available"])
        self.assertFalse(self.home.exists())
        for option in (("--recipe", "blood-v1"), ("--reuse", "observe")):
            self.assertEqual(self.call(*self.prepare, *self.vm, *option, code=1)["error"]["code"], "unsupported")
        for option in ("--state", "--ram", "--disk", "--snapshot"):
            self.assertEqual(self.call(*self.prepare, *self.vm, option, "path", code=2)["error"]["code"], "usage")
        self.call(*self.prepare, *self.vm)
        self.call("fork", "base", "--name", "trial", *self.vm)
        self.output(self.call("exec", "trial", *self.vm, "--", *BUILD), b"result=42\n")
        streams = r"head -c 8192 /dev/zero | tr '\000' '\376'; head -c 8192 /dev/zero | tr '\000' '\377' >&2"
        result = self.call("exec", "trial", "--", "sh", "-ec", streams)
        self.output(result, b"\xfe" * 8192, b"\xff" * 8192)
        (private / "mkfs").chmod(0o400)
        self.assertFalse(self.call("capabilities", *self.vm)["available"])
        self.assertEqual(self.call("exec", "trial", "--", "true", code=1)["error"]["code"], "invalid_image")
        self.assertEqual(self.call("inspect", "trial")["vm"], result["vm"])

    def test_bound_generation_and_machine_state(self):
        self.call(*self.prepare, *self.vm)
        branch = self.call("fork", "base", "--name", "trial")
        name = self.state / "names/trial"
        old = name.read_bytes()
        image = self.image(branch)
        state = image / "state"
        original = state.read_bytes()
        for field, value, error in [
            ("format", Firecracker.format, "unsupported_snapshot"),
            ("host_boot_sha256", "0" * 64, "unsupported_snapshot"),
            ("sequence", 2, "invalid_image"),
            ("ram_sha256", "1" * 64, "invalid_image"),
            ("disk_sha256", "2" * 64, "invalid_image"),
        ]:
            altered = json.loads(old)
            altered["vm"][field] = value
            name.write_text(json.dumps(altered))
            self.assertEqual(self.call("inspect", "trial", code=1)["error"]["code"], error)
            self.assertEqual(self.call("checkpoint", "trial", "--name", "bad", code=1)["error"]["code"], error)
        state.chmod(0o600)
        for key, value, error in [
            ("machine.profile.tsc_khz", 1, "unsupported_snapshot"),
            ("machine.profile.host_boot", "0" * 64, "unsupported_snapshot"),
            ("machine.events", [], "kvm_checkpoint"),
            ("machine.msrs", [], "kvm_checkpoint"),
            ("block.features", 1 << 9, "unsupported_snapshot"),
            ("block.features", 1 << 1, "unsupported_snapshot"),
            ("block.features", (1 << 9) | (1 << 1) | (1 << 2), "unsupported_snapshot"),
            ("block.version", 0, "unsupported_snapshot"),
            ("block.queue.index", 65535, "kvm_queue"),
            ("block.queue.desc", 96 << 20, "kvm_queue"),
            ("block.irq", True, "kvm_checkpoint"),
            ("uart.input", "STOP", "kvm_checkpoint"),
        ]:
            altered = json.loads(old)
            payload = json.loads(original)
            obj = payload["session"]
            parts = key.split(".")
            for part in parts[:-1]:
                obj = obj[part]
            obj[parts[-1]] = value
            state.write_text(json.dumps(payload, separators=(",", ":")))
            altered["vm"]["state_sha256"] = digest(state)
            name.write_text(json.dumps(altered))
            failure = self.call("exec", "trial", "--", "touch", "bad", code=1)
            self.assertEqual(failure["error"]["code"], error, (key, failure))
            self.assertNotIn("run", failure)
            self.assertEqual(list(image.parent.iterdir()), [image])
        state.write_bytes(original)
        state.chmod(0o400)
        name.write_bytes(old)
        result = self.call("exec", "trial", "--", "test", "!", "-e", "bad")
        self.assertEqual(result["vm"]["sequence"], 2)

    def test_timeout_and_worker_death_never_publish(self):
        self.call(*self.prepare, *self.vm)
        self.call("fork", "base", "--name", "trial")
        previous = self.call("exec", "trial", "--", "echo", "previous")
        image = self.image(previous)
        name = self.state / "names/trial"
        manifest = name.read_bytes()
        for sig, expected in ((signal.SIGKILL, "kvm_boot"), (signal.SIGSTOP, "kvm_timeout"), (None, "kvm_timeout")):
            proc = self.start("--json", "exec", "trial", "--", "sh", "-ec",
                              "touch partial /tmp/partial; sync; sleep 20; echo unexpected")
            self.wait_for_vcpu(proc)
            disk, = [p for p in image.parent.glob("*/disk") if p.parent != image]
            worker = self.worker(proc, disk)
            if sig is not None:
                os.kill(int(worker.name), sig)
            failure = self.result(proc, 1)
            self.assertEqual(failure["error"]["code"], expected)
            self.assertNotIn("run", failure)
            self.assertFalse(worker.exists())
            self.assertEqual(name.read_bytes(), manifest)
            self.assertEqual(list(image.parent.iterdir()), [image])
        self.assertEqual(self.call("inspect", "trial")["run"], previous["run"])
        self.output(previous, b"previous\n")
        result = self.call("exec", "trial", "--", "sh", "-ec", "test ! -e partial; test ! -e /tmp/partial")
        self.assertEqual(result["vm"]["sequence"], previous["vm"]["sequence"] + 1)


if __name__ == "__main__":
    direct = "--kvm" in sys.argv
    if direct:
        sys.argv.remove("--kvm")
    default = "Kvm" if direct else "Firecracker"
    if "--shared" in sys.argv or "--specific" in sys.argv:
        if not direct:
            raise SystemExit("--shared and --specific require --kvm (just test-kvm-backend)")
        if len(sys.argv) != 2:
            raise SystemExit("use --shared or --specific alone, without test names or other options")
        specific = sys.argv.pop() == "--specific"
        default = [f"Kvm.{name}" for name in unittest.defaultTestLoader.getTestCaseNames(Kvm)
                   if (name in vars(Kvm)) == specific]
    unittest.main(defaultTest=default, verbosity=2)
