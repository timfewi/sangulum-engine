"""Opt-in local KVM conformance and time to the first checked TinyCC result."""

import hashlib
import json
import mmap
import os
from pathlib import Path
import shutil
import signal
import sys
import time
import unittest
import uuid

from clients import ClientCase, ROOT


BUILD = ["sh", "-ec", (ROOT / "fixtures/tiny/build.sh").read_text(), "build", "42"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class VmConformance:
    def setUp(self):
        super().setUp()
        self.bundle = Path(os.environ["SANGUIS_VM_DIR"])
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
        for name in ("api.sock", "vmm.log"):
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
        self.assertEqual(report["env"]["SANGUIS_INSTANCE_ID"], report["id"])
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
        test "$(hostname)" = "$SANGUIS_INSTANCE_ID"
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
        test "$(hostname)" = "$SANGUIS_INSTANCE_ID"
        echo "$SANGUIS_INSTANCE_ID $SANGUIS_SEQUENCE"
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
        self.env["SANGUIS_VM_DIR"] = str(unavailable)
        initrd = unavailable / "initrd"
        initrd.chmod(0o600)
        initrd.write_bytes(b"invalid")
        self.assertFalse(self.call("capabilities", *self.vm)["available"])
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
        self.call(*self.prepare, *self.vm)
        branch = self.call("fork", "base", "--name", "trial")
        marker = os.urandom(24).hex()
        proc = self.start("--json", "exec", "trial", "--", "sh", "-ec",
                          'echo "$1" >partial; sync; sleep 10', "task", marker)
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
        self.stop(proc)
        deadline = time.monotonic() + 3
        while (worker / "exe").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.assertEqual(self.call("inspect", "trial")["vm"], branch["vm"])
        result = self.call("exec", "trial", "--", "test", "!", "-e", "partial")
        self.assertEqual(result["vm"]["sequence"], 2)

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
        log = disk.with_name("vmm.log")
        self.assertTrue((fds / "1").is_fifo())
        self.assertTrue((fds / "2").samefile(log))
        self.assertTrue(any(fd.resolve() == log for fd in fds.iterdir() if int(fd.name) > 2))
        return vmm[0]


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
        self.env["SANGUIS_VM_DIR"] = str(private)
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
    unittest.main(defaultTest="Kvm" if direct else "Firecracker", verbosity=2)
