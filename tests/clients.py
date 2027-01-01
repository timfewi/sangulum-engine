"""Exercise the native CLI as independent, unprivileged Linux clients."""

import contextlib
import ctypes
import fcntl
import hashlib
import json
import mmap
import os
import re
from pathlib import Path
import select
import shlex
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "build/sangulum-engine"
FIXTURE = ROOT / "fixtures/hello"
SETUP = """
cp -R "$1" sample
ln -s sample/src/main.blood source-link
cd sample
blood build --dev -o "$SANGULUM_OUTPUT_DIR/greet"
"""
CLIENT = """
from pathlib import Path
import os, subprocess, sys, time

name = sys.argv[1]
for key in ["BLOOD_DB", "BLOOD_CACHE_DIR", "BLOOD_PKG_CACHE", "TMPDIR", "XDG_CACHE_HOME", "SANGULUM_OUTPUT_DIR"]:
    root = Path(os.environ[key])
    assert root.is_absolute() and root.is_dir()
    (root / "owner").write_text(name)
source = Path("source-link")
source.write_text(source.read_text().replace("the base", name))
Path("started").touch()
while not Path("proceed").exists():
    time.sleep(0.01)
exe = Path(os.environ["SANGULUM_OUTPUT_DIR"]) / "greet"
subprocess.run(["blood", "build", "--dev", "-o", exe], cwd="sample", check=True)
subprocess.run([exe], check=True)
"""
WRITER = """
from pathlib import Path
import sys, time

gate = Path(sys.argv[1])
print("begin", flush=True)
gate.with_suffix(".ready").touch()
deadline = time.monotonic() + 10
while not gate.exists():
    assert time.monotonic() < deadline
    time.sleep(0.01)
Path("finished").write_text("late")
print("finished", flush=True)
"""


class ClientCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sangulum-clients-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "private state"
        self.env = dict(os.environ, SANGULUM_HOME=str(self.home))
        self.env.pop("XDG_STATE_HOME", None)
        self.source = self.root / "source"
        subprocess.run(
            ["git", "clone", "--quiet", "--local", "--no-hardlinks", ROOT, self.source],
            check=True,
        )
        self.revision = subprocess.check_output(
            ["git", "-C", self.source, "rev-parse", "HEAD"], text=True
        ).strip()
        self.prepare = ["prepare", "--source", self.source, "--rev", "HEAD", "--name", "base"]

    def use_default_state(self, **places):
        for name in ("SANGULUM_HOME", "XDG_STATE_HOME", "HOME"):
            self.env.pop(name, None)
        self.env.update({name: str(path) for name, path in places.items()})

    def start(self, *args, barrier=None):
        argv = [CLI, *args]
        if barrier is not None:
            launch = "import os, sys; print('ready', flush=True); os.read(0, 1); os.execv(sys.argv[1], sys.argv[1:])"
            argv = [sys.executable, "-c", launch, *argv]
        process = subprocess.Popen(
            argv, env=self.env, cwd=self.root, text=True,
            stdin=barrier, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.stop, process)
        return process

    def synchronized(self, *commands):
        reader, writer = os.pipe()
        try:
            clients = [self.start("--json", *args, barrier=reader) for args in commands]
            for proc in clients:
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertEqual(proc.stdout.readline(), "ready\n")
        finally:
            os.close(reader)
            os.close(writer)
        return clients

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
        if not process.stdout.closed:
            process.communicate(timeout=3)

    def result(self, process, code=0, stderr=""):
        out, err = process.communicate(timeout=25)
        self.assertEqual(process.returncode, code, (out[:1200], err[:1200]))
        if isinstance(stderr, re.Pattern):
            self.assertRegex(err, stderr)
        else:
            self.assertEqual(err, stderr)
        data = json.loads(out)
        self.assertIs(type(data["schema_version"]), int)
        self.assertEqual(data["schema_version"], 1)
        self.assertIs(data["ok"], code == 0)
        return data

    def call(self, *args, code=0, stderr=""):
        return self.result(self.start("--json", *args), code, stderr)

    def limit_args(self, workers=4, cpu=8, memory=4096, disk=2048, job_cpu=None, job_memory=128, job_disk=32):
        args = ["limits", "--set", "--workers", str(workers), "--cpu", str(cpu),
                "--memory-mib", str(memory), "--disk-mib", str(disk),
                "--job-memory-mib", str(job_memory), "--job-disk-mib", str(job_disk)]
        if job_cpu is not None:
            args.extend(["--job-cpu", str(job_cpu)])
        return args

    def limited(self, *args):
        result = self.call(*args, code=1)
        self.assertEqual(result["error"]["code"], "resource_limit", result)
        self.assertNotIn("run", result)
        return result["error"]["message"]

    def counters(self, slots, cpu, memory, disk=None):
        live = self.call("limits")
        self.assertEqual((live["active_slots"], live["reserved_cpu"], live["reserved_memory_mib"]),
                         (slots, cpu, memory))
        if disk is None:
            self.assertGreater(live["reserved_disk_mib"], slots * live["policy"]["job_disk_mib"])
        else:
            self.assertEqual(live["reserved_disk_mib"], disk)
        return live

    def wait_for_table(self, clients, descriptors):
        path = self.home / "v1/limits"
        deadline = time.monotonic() + 2
        while not any(sum(fd.resolve() == path for fd in Path(f"/proc/{p.pid}/fd").glob("*")) >= descriptors
                      for p in clients):
            self.assertTrue(all(p.poll() is None for p in clients))
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.002)

    def wait_for(self, marker, process):
        deadline = time.monotonic() + 10
        while not marker.exists():
            if process.poll() is not None:
                self.fail(process.communicate())
            self.assertLess(time.monotonic(), deadline, marker)
            time.sleep(0.01)

    def adopt_orphans(self):
        prctl = ctypes.CDLL(None).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        self.addCleanup(self.reap_orphans)

    def reap_orphans(self):
        deadline = time.monotonic() + 5
        while True:
            try:
                if not os.waitpid(-1, os.WNOHANG)[0]:
                    self.assertLess(time.monotonic(), deadline, "test child survived cleanup")
                    time.sleep(0.01)
            except ChildProcessError:
                return

    def pidfd(self, pid):
        fd = os.pidfd_open(pid)
        self.addCleanup(os.close, fd)
        return fd

    def child(self, parent, executable, *args):
        children = Path(f"/proc/{parent}/task/{parent}/children")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            for pid in children.read_text().split():
                proc = Path("/proc") / pid
                argv = (proc / "cmdline").read_bytes().split(b"\0")
                if (proc / "exe").resolve() == Path(executable).resolve() and argv[1:1 + len(args)] == list(args):
                    fd = self.pidfd(int(pid))
                    self.assertIn(pid, children.read_text().split())
                    return int(pid), fd
            time.sleep(0.005)
        self.fail(f"missing active child: {executable}")

    def exited(self, fd, timeout_ms=0):
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        return bool(poll.poll(timeout_ms))

    def kill_owners(self, client, monitor):
        owner = self.pidfd(client.pid)
        signal.pidfd_send_signal(owner, signal.SIGSTOP)
        signal.pidfd_send_signal(monitor, signal.SIGKILL)
        signal.pidfd_send_signal(owner, signal.SIGKILL)
        self.assertEqual(client.communicate(timeout=3), ("", ""))
        self.assertEqual(client.returncode, -signal.SIGKILL)

    def idle_gc(self, mode):
        deadline = time.monotonic() + 5
        while True:
            proc = self.start("--json", "gc", mode)
            out, err = proc.communicate(timeout=3)
            self.assertEqual(err, "")
            report = json.loads(out)
            if proc.returncode == 0:
                self.assertTrue(report["ok"])
                return report
            self.assertEqual((proc.returncode, report["error"]["code"]), (1, "busy"))
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)


class Clients(ClientCase):
    def test_parallel_clients(self):
        original = (self.source / "README.md").read_bytes()
        (self.source / "README.md").write_text("dirty")
        (self.source / "untracked").touch()
        base = self.call(*self.prepare, "--", "sh", "-ec", SETUP, "setup", FIXTURE)
        self.assertEqual(base["revision"], self.revision)
        self.assertEqual(base["backend"], "directory")
        self.assertIn("HOME", base["unmanaged_paths"])
        self.assertEqual(base["capabilities"], {
            "filesystem_snapshot": True, "memory_snapshot": False,
            "process_resume": False, "hardware_isolation": False,
        })
        workspace = Path(base["workspace_path"])
        self.assertEqual((workspace / "README.md").read_bytes(), original)
        self.assertFalse((workspace / "untracked").exists())
        self.assertFalse((workspace / ".git").exists())
        self.assertFalse((workspace / "README.md").stat().st_mode & 0o222)
        names = ["left", "right"]
        forks = [
            self.start("fork", "base", "--name", name, "--copy", mode, "--json")
            for name, mode in zip(names, ["full", "auto"])
        ]
        branches = [self.result(p) for p in forks]
        self.assertEqual(branches[0]["copy_mode"], "full")
        self.assertIn(branches[1]["copy_mode"], ["full", "reflink"])
        roots = [Path(b["workspace_path"]) for b in branches]
        self.assertEqual(len({(p / "source-link").stat().st_ino for p in [workspace, *roots]}), 3)
        for item, path in zip(branches, roots):
            self.assertEqual(item["parent_id"], base["id"])
            self.assertEqual(item["runs"], [])
            self.assertIsNone(item["run"])
            self.assertTrue((path / "source-link").is_symlink())
            self.assertTrue(os.access(Path(item["env"]["SANGULUM_OUTPUT_DIR"]) / "greet", os.X_OK))
        clients = [
            self.start("exec", name, "--json", "--", sys.executable, "-c", CLIENT, name)
            for name in names
        ]
        for path, client in zip(roots, clients):
            self.wait_for(path / "started", client)
        for name in names:
            for op in [
                ("drop", name), ("exec", name, "--", "true"),
                ("checkpoint", name, "--name", "busy"), ("diff", name),
                ("gc", "--collect"),
            ]:
                self.assertEqual(self.call(*op, code=1)["error"]["code"], "busy")
        for path in roots:
            (path / "proceed").touch()
        for name, branch, path, client in zip(names, branches, roots, clients):
            result = self.result(client)
            run = result["run"]
            self.assertEqual(run["exit_code"], 0)
            self.assertEqual(run["argv"], [sys.executable, "-c", CLIENT, name])
            self.assertGreater(run["duration_ns"], 0)
            self.assertGreaterEqual(run["finished_at_ns"], run["started_at_ns"])
            self.assertIn(f"hello from {name}", Path(run["stdout_path"]).read_text())
            self.assertIn(f"from {name}", (path / "source-link").read_text())
            self.assertEqual(self.call("inspect", name)["runs"], [run])
            for value in branch["env"].values():
                self.assertEqual((Path(value) / "owner").read_text(), name)
        self.assertIn("from the base", (workspace / "source-link").read_text())
        self.assertEqual((self.source / "README.md").read_text(), "dirty")
        self.assertFalse((self.source / "sample").exists())
        for value in base["env"].values():
            self.assertFalse((Path(value) / "owner").exists())
        self.call("drop", "left")
        self.assertFalse(roots[0].exists())
        self.assertIn("from right", (roots[1] / "source-link").read_text())
        self.call("drop", "right")
        self.assertEqual(self.call("inspect", "base")["id"], base["id"])

    def test_failed_setup_and_exit_status(self):
        failed = self.call(*self.prepare, "--", "sh", "-c", "printf ' \\t\\n\\n'; exit 17", code=17,
                           stderr="sangulum-engine: preparation failed, its logs are removed\nstdout:\n \t\n\n")
        self.assertEqual(failed["run"]["exit_code"], 17)
        failed = self.call(*self.prepare, "--", "sh", "-c", "exit 17", code=17)
        self.assertEqual(failed["run"]["exit_code"], 17)
        self.assertFalse(Path(failed["workspace_path"]).exists())
        self.assertEqual(self.call("inspect", "base", code=1)["error"]["code"], "not_found")
        self.call(*self.prepare)
        self.call(*self.prepare, code=1)
        self.call("drop", "base", code=1)
        self.call("exec", "base", "--", "true", code=1)
        self.call("fork", "base", "--name", "a")
        args = ["sh", "-c", 'printf "%s" "$1"; printf "err" >&2; exit 23', "arg", "--json"]
        failed = self.call("exec", "a", "--", *args, code=23)
        run = failed["run"]
        self.assertEqual(run["argv"], args)
        self.assertEqual(run["result"], "failed")
        self.assertEqual(Path(run["stdout_path"]).read_bytes(), b"--json")
        self.assertEqual(Path(run["stderr_path"]).read_bytes(), b"err")
        again = self.call("exec", "a", "--", "true")
        self.assertEqual(again["run_ids"], [run["run_id"], again["run"]["run_id"]])
        self.assertEqual(again["runs"][0], run)
        self.call("drop", "a")
        self.call("drop", "a", code=1)

    def test_a_failed_setup_shows_the_end_of_its_logs(self):
        script = r"echo out; seq 5000 >&2; printf 'bad \033[31m\007\r\377 end' >&2; exit 4"
        proc = self.start("--json", *self.prepare, "--", "sh", "-c", script)
        out, err = proc.communicate(timeout=25)
        self.assertEqual(proc.returncode, 4)
        head, _, tail = err.partition("stderr, last ")
        self.assertEqual(head, "sangulum-engine: preparation failed, its logs are removed\nstdout:\nout\n")
        self.assertRegex(tail, r"\A40\d\d of 239\d\d bytes:\n4\d\d\d\n")
        self.assertTrue(tail.endswith("\n4999\n5000\nbad ?[31m?\n? end\n"), tail[-60:])
        self.assertLess(len(err), 4300)
        failed = json.loads(out)
        self.assertNotIn("failure_output", failed)
        self.assertNotIn(r"4999\n5000", out)
        self.assertFalse(Path(failed["run"]["stderr_path"]).exists())
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "work")
        self.assertNotIn("failure_output", self.call("exec", "work", "--", "sh", "-c", "echo kept >&2; exit 4", code=4))

    def test_unsafe_paths(self):
        target = self.root / "keep"
        target.write_text("untouched")
        for bad in ["..", ".", "../keep", "/tmp", "a/b", "-x", "x" * 65]:
            self.call("drop", bad, code=2)
        self.call("prepare", "--source", self.source, "--rev", "HEAD:README.md", "--name", "bad", code=1)
        for link in [str(target), "../../../../../../keep"]:
            rejected = self.call(*self.prepare, "--", "ln", "-s", link, "out", code=1)
            self.assertEqual(rejected["error"]["code"], "unsafe_path")
        rejected = self.call(*self.prepare, "--", "ln", target, "hardlink", code=1)
        self.assertEqual(rejected["error"]["code"], "unsafe_path")
        self.assertTrue(target.stat().st_mode & 0o200)
        self.call(*self.prepare)
        branch = self.call("fork", "base", "--name", "a")
        (Path(branch["workspace_path"]) / "out").symlink_to(target)
        self.call("drop", "a")
        self.assertEqual(target.read_text(), "untouched")
        for value in ("", "relative"):
            self.env["SANGULUM_HOME"] = value
            self.assertEqual(self.call("inspect", "base", code=1)["error"]["code"], "home")
        alias = self.root / "alias"
        alias.symlink_to(self.home)
        self.env["SANGULUM_HOME"] = str(alias)
        self.call("inspect", "base", code=1)
        self.env["SANGULUM_HOME"] = str(self.source / "state")
        self.call(*self.prepare, code=1)
        self.assertFalse((self.source / "state").exists())

    def test_the_default_state_lies_below_the_home_directory(self):
        user, link = self.root / "user home", self.root / "link"
        user.mkdir()
        link.symlink_to(user)
        self.use_default_state(HOME=link)
        state = user / ".local/state/sangulum-engine"
        self.call(*self.prepare)
        self.assertEqual((state.stat().st_mode & 0o777, (state / "v1").stat().st_mode & 0o777), (0o700, 0o700))
        workspace = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        self.assertTrue(workspace.is_relative_to(state / "v1/objects"))
        probe = "import os, sys; print(os.environ.get('SANGULUM_HOME'), os.environ['HOME'], os.path.exists(sys.argv[1]))"
        private = workspace.parent / "home"
        for flags, seen in (((), (link, True)), (("--clean-env",), (private, True)), (("--sandbox",), (private, False))):
            with self.subTest(flags=flags):
                run = self.call("exec", "work", *flags, "--", sys.executable, "-c", probe, state / "v1/names/work")["run"]
                self.assertEqual(Path(run["stdout_path"]).read_text(), f"None {seen[0]} {seen[1]}\n")
        self.assertEqual(self.call("replay", run["run_id"], "--name", "again")["kind"], "branch")
        self.call("checkpoint", "work", "--name", "saved")
        self.assertIsNone(self.call("limits")["policy"])
        listed = self.call("list")["objects"]
        self.assertEqual({item["name"] for item in listed}, {"base", "work", "again", "saved"})
        self.env["SANGULUM_HOME"] = str(state)
        self.assertEqual(self.call("list")["objects"], listed)

    def test_xdg_state_home_comes_before_the_home_directory(self):
        user, xdg = self.root / "user", self.root / "xdg"
        user.mkdir()
        self.use_default_state(HOME=user, XDG_STATE_HOME=xdg)
        self.call(*self.prepare)
        self.assertTrue((xdg / "sangulum-engine/v1/names/base").is_file())
        self.assertEqual(list(user.iterdir()), [])

    def test_a_default_that_depends_on_the_process_stays_the_same(self):
        self.use_default_state(XDG_STATE_HOME="/proc/self/cwd")
        self.call(*self.prepare, "--", "touch", "prepared")
        workspace = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        self.assertTrue(workspace.is_relative_to(self.root / "sangulum-engine/v1/objects"))
        for flags in ((), ("--clean-env",)):
            with self.subTest(flags=flags):
                self.call("exec", "work", *flags, "--", "touch", "ran")
        self.assertTrue((workspace / "prepared").exists())
        self.assertFalse((workspace / "sangulum-engine").exists())

    def test_a_default_state_that_cannot_be_used_is_reported(self):
        self.use_default_state()
        error = self.call("list", code=1)["error"]
        self.assertEqual(error, {"code": "home", "message": "set SANGULUM_HOME to a dedicated absolute path, because "
                                                            "neither XDG_STATE_HOME nor HOME is one"})
        self.use_default_state(HOME=self.source)
        error = self.call(*self.prepare, code=1)["error"]
        self.assertEqual(error["code"], "home")
        self.assertIn(f"{self.source}/.local/state/sangulum-engine", error["message"])
        self.assertIn("set SANGULUM_HOME to another directory", error["message"])
        self.assertFalse((self.source / ".local").exists())

    def test_cancellation_and_recovery(self):
        for op, sig in [(self.prepare, signal.SIGKILL), (["exec", "a"], signal.SIGTERM)]:
            marker = self.root / f"pid-{sig}"
            p = self.start("--json", *op, "--", "sh", "-c", 'echo $$ > "$1"; exec sleep 45', "wait", marker)
            self.wait_for(marker, p)
            pid = int(marker.read_text())
            p.send_signal(sig)
            p.communicate(timeout=3)
            self.assertNotEqual(p.returncode, 0)
            if op == self.prepare:
                self.call("inspect", "base", code=1)
                self.assertFalse(list((self.home / "v1/objects").iterdir()))
                self.call(*self.prepare)
                self.call("fork", "base", "--name", "a")
            else:
                run = self.call("inspect", "a")["run"]
                self.assertEqual(run["result"], "interrupted")
                self.assertIsNone(run["exit_code"])
                self.call("replay", run["run_id"], "--name", "retry", code=1)
                self.call("drop", "a")
            self.assertFalse(Path(f"/proc/{pid}").exists())

    def test_lost_supervisor_fences_branch_and_redirected_descendant(self):
        self.adopt_orphans()
        self.call(*self.prepare)
        state = self.home / "v1"
        for nested in (False, True):
            gate = self.root / ("nested" if nested else "direct")
            branch = self.call("fork", "base", "--name", "trial")
            workspace = Path(branch["workspace_path"])
            command = [sys.executable, "-B", "-c", WRITER, gate]
            if nested:
                command = ["sh", "-c", '"$@" > redirected 2>&1; exit $?', "wrapper", *command]
            client = self.start("--json", "exec", "trial", "--", *command)
            self.wait_for(gate.with_suffix(".ready"), client)
            supervisor, monitor = self.child(client.pid, CLI, b"__supervise")
            if nested:
                shell, leader = self.child(supervisor, shutil.which("sh"))
                _, writer = self.child(shell, sys.executable)
                self.kill_owners(client, monitor)
                signal.pidfd_send_signal(leader, signal.SIGKILL)
                self.assertTrue(self.exited(leader, 3000))
            else:
                _, writer = self.child(supervisor, sys.executable)
                signal.pidfd_send_signal(monitor, signal.SIGKILL)
                lost = self.result(client, 1)
                self.assertEqual(lost["error"]["code"], "runner_lost")
                self.assertNotIn("run", lost)
            for args in [
                ("inspect", "trial"), ("exec", "trial", "--", "true"), ("drop", "trial"),
                ("checkpoint", "trial", "--name", "saved"), ("diff", "trial"),
                ("export", "trial", "--output", "premature.patch"), ("gc", "--collect"),
            ]:
                self.assertEqual(self.call(*args, code=1)["error"]["code"], "busy", args)
            self.call("fork", "base", "--name", "peer")
            self.call("exec", "peer", "--", "true")
            self.call("drop", "peer")
            self.assertFalse(self.exited(writer))
            gate.touch()
            self.assertTrue(self.exited(writer, 3000))
            run = self.call("inspect", "trial")["run"]
            self.assertEqual(run["result"], "interrupted")
            self.assertIsNone(run["exit_code"])
            self.assertEqual((run["duration_ns"], run["finished_at_ns"]), (0, 0))
            for field in ("stdout_sha256", "stderr_sha256", "workspace_sha256", "output_sha256"):
                self.assertEqual(run[field], "")
            self.assertFalse((state / "inputs" / run["run_id"] / "record").exists())
            error = self.call("replay", run["run_id"], "--name", "retry", code=1)
            self.assertEqual(error["error"]["code"], "input_unavailable")
            log = workspace / "redirected" if nested else Path(run["stdout_path"])
            self.assertEqual(log.read_text(), "begin\nfinished\n")
            self.call("exec", "trial", "--", "test", "-f", "finished")
            self.call("drop", "trial")

    def test_pending_setup_survives_owner_and_supervisor_loss(self):
        self.adopt_orphans()
        gate = self.root / "setup"
        proc = self.start("--json", *self.prepare, "--", sys.executable, "-B", "-c", WRITER, gate)
        self.wait_for(gate.with_suffix(".ready"), proc)
        supervisor, monitor = self.child(proc.pid, CLI, b"__supervise")
        _, writer = self.child(supervisor, sys.executable)
        self.kill_owners(proc, monitor)
        state = self.home / "v1"
        pending = state / "pending/base"
        original = pending.read_text()
        root = state / "objects" / f"base.{original}"
        self.assertEqual(self.call("list")["objects"], [])
        self.assertEqual(self.call(*self.prepare, code=1)["error"]["code"], "busy")
        self.call(*self.prepare[:-1], "peer", "--", "true")
        self.assertEqual(pending.read_text(), original)
        self.assertTrue((root / "data/workspace").is_dir())
        self.assertFalse(self.exited(writer))
        gate.touch()
        self.assertTrue(self.exited(writer, 3000))
        retry = self.call(*self.prepare)
        self.assertNotEqual(retry["id"], original)
        self.assertFalse(root.exists())
        self.assertFalse(pending.exists())

    def test_exit_137_is_a_replayable_command_failure(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        result = self.call("exec", "trial", "--", "sh", "-c", "echo explicit; exit 137", code=137)
        run = result["run"]
        self.assertEqual((run["result"], run["exit_code"]), ("failed", 137))
        self.assertEqual(run["stdout_sha256"], hashlib.sha256(b"explicit\n").hexdigest())
        replay = self.call("replay", run["run_id"], "--name", "retry", code=137)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        self.assertEqual(replay["run"]["exit_code"], 137)

    def test_capture_before_manifest_commit_is_not_replayable(self):
        self.call(*self.prepare, "--reuse", "observe")
        self.call("fork", "base", "--name", "trial")
        state = self.home / "v1"
        marker = self.root / "invocations"
        with (state / "work/.gate.lock").open("r+b") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            client = self.start("--json", "exec", "trial", "--reuse", "observe", "--",
                                "sh", "-ec", 'echo ran >> "$1"', "test", marker)
            self.wait_for(marker, client)
            pending = json.loads((state / "names/trial").read_text())["run"]
            uid = pending["run_id"]
            record = state / "inputs" / uid / "record"
            self.wait_for(record, client)
            self.assertEqual(json.loads(record.read_text())["run"]["result"], "success")
            self.assertEqual(pending["result"], "interrupted")
            for args in (["replay", uid, "--name", "retry"], ["retain", uid, "--name", "held"],
                         ["drop", "trial"], ["gc", "--collect"]):
                self.assertEqual(self.call(*args, code=1)["error"]["code"], "busy")
            client.kill()
            client.communicate(timeout=3)
            self.assertEqual(client.returncode, -signal.SIGKILL)
        self.assertEqual(self.call("inspect", "trial")["run"], pending)
        self.assertEqual(self.call("retain", uid, "--name", "held", code=1)["error"]["code"], "input_unavailable")
        self.assertEqual(self.call("replay", uid, "--name", "retry", code=1)["error"]["code"], "input_unavailable")
        saved = self.call("checkpoint", "trial", "--name", "saved")
        good = self.call("exec", "trial", "--", "true")["run"]["run_id"]
        self.call("drop", "trial")
        self.call("fork", "base", "--name", "trial")
        self.assertEqual(self.call("replay", uid, "--name", "retry", code=1)["error"]["code"], "input_unavailable")
        self.assertEqual(self.call("replay", good, "--name", "retry")["replay_status"], "reproduced_success")
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        self.assertEqual(self.call("gc", "--collect", "--expire", "saved")["collected"], sorted([uid, saved["id"]]))
        self.assertEqual(marker.read_text(), "ran\n")

    def test_observation_failure_cannot_commit_a_capture(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        command = ["exec", "trial", "--reuse", "observe", "--", "true"]
        committed = self.call(*command)
        first = committed["run"]["run_id"]
        state = self.home / "v1"
        (state / "work/seen" / committed["work"]["key"][:3]).write_text("{")
        self.assertEqual(self.call(*command, code=1)["error"]["code"], "invalid_state")
        current = self.call("inspect", "trial")
        self.assertEqual(current["runs"][0], committed["run"])
        self.assertEqual(current["run"]["result"], "interrupted")
        uid = current["run"]["run_id"]
        staged = json.loads((state / "inputs" / uid / "record").read_text())
        self.assertEqual(staged["run"]["result"], "success")
        self.assertEqual(self.call("replay", uid, "--name", "retry", code=1)["error"]["code"], "input_unavailable")
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        self.call("drop", "trial")
        self.assertFalse((state / "inputs" / uid / "retained").exists())
        self.assertEqual(self.call("replay", uid, "--name", "trial", code=1)["error"]["code"], "input_unavailable")
        self.assertEqual(self.call("replay", first, "--name", "trial")["replay_status"], "reproduced_success")
        self.assertEqual(self.call("gc", "--collect")["collected"], [uid])

    def test_replay_manifest_failure_leaves_only_collectible_input(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        state = self.home / "v1"
        marker = self.root / "invocations"
        script = 'echo ran >> "$1"; if test -n "$BLOCK_NAME"; then mkdir "$BLOCK_NAME"; fi; exit 137'
        self.env["BLOCK_NAME"] = ""
        run = self.call("exec", "trial", "--", "sh", "-ec", script, "test", marker, code=137)["run"]
        target = state / "names/retry"
        self.env["BLOCK_NAME"] = str(target)
        failure = self.call("replay", run["run_id"], "--name", "retry", code=1)
        self.assertEqual(failure["error"]["code"], "io")
        target.rmdir()
        self.env["BLOCK_NAME"] = ""
        pending = state / "pending/retry"
        orphan, = self.call("gc", "--dry-run")["candidates"]
        staged = json.loads((state / "inputs" / orphan / "record").read_text())
        self.assertEqual(staged["source_id"], pending.read_text())
        self.assertEqual(staged["run"]["exit_code"], 137)
        self.assertEqual(self.call("replay", orphan, "--name", "other", code=1)["error"]["code"], "input_unavailable")
        self.assertEqual(self.call("replay", orphan, "--name", "retry", code=1)["error"]["code"], "input_unavailable")
        self.assertFalse(pending.exists())
        self.assertFalse(target.exists())
        self.assertEqual(marker.read_text().splitlines(), ["ran", "ran"])
        self.assertEqual(self.call("gc", "--collect")["collected"], [orphan])
        replay = self.call("replay", run["run_id"], "--name", "retry", code=137)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        pending.write_text(replay["id"])
        self.assertEqual(self.call("inspect", "retry")["run"], replay["run"])
        self.assertFalse(pending.exists())
        self.call("drop", "retry")
        again = self.call("replay", replay["run"]["run_id"], "--name", "retry", code=137)
        self.assertEqual(again["replay_status"], "reproduced_failure")

    def test_brief_responses_leave_out_only_what_repeats(self):
        left_out = {"env", "run_ids", "runs"}
        self.assertFalse(left_out & self.call(*self.prepare, "--brief").keys())
        full = self.call("fork", "base", "--name", "full")
        brief = self.call("fork", "base", "--name", "trial", "--brief")
        self.assertEqual([key for key in full if key not in left_out], list(brief))
        sizes = []
        for _ in range(3):
            done = self.start("--json", "exec", "trial", "--brief", "--", "sh", "-c", "echo output; exit 3")
            text, _ = done.communicate(timeout=30)
            self.assertEqual((done.returncode, text.count("\n")), (3, 1))
            answer = json.loads(text)
            sizes.append(len(text))
        self.assertLess(max(sizes) - min(sizes), 40)
        self.assertEqual((answer["ok"], answer["run"]["exit_code"]), (False, 3))
        stored = self.call("inspect", "trial")
        self.assertEqual((len(stored["runs"]), len(stored["run_ids"])), (3, 3))
        self.assertEqual(stored["runs"][-1], answer["run"])
        self.assertEqual(self.call("inspect", "trial", "--brief") | {"duration_ns": 0},
                         {key: value for key, value in stored.items() if key not in left_out} | {"duration_ns": 0})
        for command in (("checkpoint", "trial", "--name", "saved"), ("replay", answer["run"]["run_id"], "--name", "again")):
            reply = self.call(*command, "--brief", code=3 if command[0] == "replay" else 0)
            self.assertFalse(left_out & reply.keys())
        self.assertEqual(reply["replay_status"], "reproduced_failure")
        self.assertEqual(self.call("inspect", "missing", "--brief", code=1).keys(), {"schema_version", "operation", "ok", "error"})
        behind = self.call("exec", "full", "--", "echo", "--brief")
        self.assertEqual((behind["run"]["argv"], len(behind["runs"])), (["echo", "--brief"], 1))
        text = [self.start("--json", "inspect", "full", *option).communicate(timeout=30)[0] for option in ([], ["--brief"])]
        run = text[1][text[1].index('"run":{') + 6:text[1].index(',"duration_ns":', text[1].index('"timed_out":'))]
        self.assertEqual(json.loads(run), behind["run"])
        self.assertEqual(text[0].count(run), 2)

    def test_errors_name_a_next_step_that_works(self):
        def advice(*args, code):
            error = self.call(*args, code=1)["error"]
            self.assertEqual(error["code"], code)
            found = re.search(r"`sangulum-engine ([^`]+)`", error["message"])
            self.assertIsNotNone(found, error)
            return found[1].split()

        self.call(*self.prepare)
        self.assertEqual(advice("inspect", "missing", code="not_found"), ["list"])
        self.assertEqual({item["name"] for item in self.call("list")["objects"]}, {"base"})
        step = advice("exec", "base", "--", "true", code="immutable")
        self.assertEqual(self.call(*[word.replace("BRANCH", "trial") for word in step])["kind"], "branch")
        step = advice("fork", "trial", "--name", "copy", code="not_base")
        saved = self.call(*[word.replace("BASE", "saved") for word in step])
        self.assertEqual(saved["kind"], "base")
        step = advice("drop", "saved", code="immutable")
        self.assertEqual(self.call(*step)["candidates"], [saved["id"]])
        self.assertEqual(self.call("inspect", "saved")["id"], saved["id"])
        self.call(*[word.replace("--dry-run", "--collect") for word in step])
        self.assertEqual(self.call("inspect", "saved", code=1)["error"]["code"], "not_found")
        self.assertEqual(self.call("fork", "base", "--name", "trial", code=1)["error"],
                         {"code": "exists", "message": "name already published: trial, choose another one"})
        self.assertIn("run_id", self.call("replay", "trial", "--name", "again", code=2)["error"]["message"])
        run = self.call("exec", "trial", "--", "true")["run"]["run_id"]
        self.assertEqual(self.call("replay", run, "--name", "again")["replay_status"], "reproduced_success")

    def test_an_unknown_revision_is_named(self):
        for rev in ("nosuchrev", "0" * 40, "HEAD:missing"):
            error = self.call("prepare", "--source", self.source, "--rev", rev, "--name", "base", code=1)["error"]
            self.assertEqual(error, {"code": "tool", "message": f"unknown revision: {rev}"})
        bare = self.root / "no-repository"
        bare.mkdir()
        error = self.call("prepare", "--source", bare, "--rev", "HEAD", "--name", "base", code=1)["error"]
        self.assertEqual(error["code"], "tool")
        self.assertIn("not a git repository", error["message"])

    def test_other_commands_refuse_brief(self):
        for command in (["limits"], ["limits", "--clear"], ["list"], ["gc", "--dry-run"], ["drop", "trial"], ["diff", "base", "saved"],
                        ["export", "base", "saved", "--output", str(self.root / "change.patch")], ["capabilities"],
                        ["kvm-selftest"], ["kvm-boot"], ["kvm-disk"], ["kvm-restore"]):
            with self.subTest(command=command):
                self.assertEqual(self.call(*command, "--brief", code=2)["error"]["code"], "usage")

    def test_partial_drop_keeps_completion_authority(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        ids = [self.call("exec", "trial", "--", "true")["run"]["run_id"] for _ in range(2)]
        inputs = self.home / "v1/inputs"
        blocked = inputs / ids[1] / "retained"
        blocked.mkdir()
        self.assertEqual(self.call("drop", "trial", code=1)["error"]["code"], "io")
        self.assertEqual(self.call("inspect", "trial")["run_ids"], ids)
        self.assertTrue((inputs / ids[0] / "retained").is_file())
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        blocked.rmdir()
        self.assertEqual(self.call("replay", ids[1], "--name", "live")["replay_status"], "reproduced_success")
        self.call("drop", "trial")
        self.assertEqual(self.call("replay", ids[0], "--name", "gone")["replay_status"], "reproduced_success")
        blocked.write_bytes((inputs / ids[0] / "retained").read_bytes())
        refused = self.call("replay", ids[1], "--name", "mismatched", code=1)
        self.assertEqual(refused["error"]["code"], "input_unavailable")
        blocked.unlink()
        refused = self.call("replay", ids[1], "--name", "unproven", code=1)
        self.assertEqual(refused["error"]["code"], "input_unavailable")

    def test_archive_identity(self):
        first = self.call(*self.prepare)
        path = self.source / ".git/info/attributes"
        path.write_text(".editorconfig binary export-ignore\n")
        second = self.call(*self.prepare[:-1], "filtered")
        self.assertEqual(first["revision"], second["revision"])
        self.assertNotEqual(first["archive_sha256"], second["archive_sha256"])
        archive = subprocess.check_output(["git", "-C", self.source, "archive", "HEAD"])
        self.assertEqual(second["archive_sha256"], hashlib.sha256(archive).hexdigest())
        self.assertTrue((Path(first["workspace_path"]) / ".editorconfig").exists())
        self.assertFalse((Path(second["workspace_path"]) / ".editorconfig").exists())
        branch = self.call("fork", "filtered", "--name", "child")
        self.assertEqual(branch["archive_sha256"], second["archive_sha256"])
        self.assertEqual(branch["source_mode"], "git_archive")
        self.assertEqual(branch["source_limits"], ["export-ignore", "export-subst", "no submodule contents"])

    def test_retain_preserves_an_earlier_input_without_running_it(self):
        base = self.call(*self.prepare)
        self.assertNotIn("retained", base)
        branch = self.call("fork", "base", "--name", "trial")
        marker = self.root / "invocations"
        self.env["TEST_LABEL"] = "value-never-exported"
        run = self.call("exec", "trial", "--clean-env", "--pass-env", "TEST_LABEL", "--timeout", "8",
                        "--", "sh", "-ec", 'echo ran >> "$1"; touch changed; exit 5', "test", marker, code=5)["run"]
        uid = run["run_id"]
        other = self.call("exec", "trial", "--", "touch", "later")["run"]
        saved = self.call("retain", uid, "--name", "proof", "--brief")
        self.assertEqual(saved["kind"], "base")
        self.assertEqual(saved["parent_id"], base["id"])
        self.assertEqual(saved["source_id"], branch["id"])
        self.assertEqual(saved["source_run_id"], uid)
        self.assertIsNone(saved["run"])
        self.assertNotIn("runs", saved)
        self.assertNotIn("value-never-exported", json.dumps(saved))
        self.assertNotIn(str(marker), json.dumps(saved))
        self.assertEqual(saved["retained"], {
            "result": "failed", "exit_code": 5, "timed_out": False, "clean_env": True,
            "pass_env": ["TEST_LABEL"], "timeout_s": 8, "sandboxed": False,
        })
        work = Path(saved["workspace_path"])
        self.assertFalse(work.stat().st_mode & 0o222)
        self.assertFalse((work / "changed").exists())
        self.assertFalse((work / "later").exists())
        self.assertEqual(self.call("retain", uid, "--name", "proof", code=1)["error"]["code"], "exists")
        self.call("drop", "trial")
        self.assertEqual(self.call("gc", "--collect")["collected"], [other["run_id"]])
        self.assertEqual(self.call("gc", "--collect", "--expire", "base", code=1)["error"]["code"], "referenced")
        self.assertEqual(self.call("inspect", "proof")["retained"], saved["retained"])
        self.assertEqual(marker.read_text(), "ran\n")
        replay = self.call("replay", uid, "--name", "retry", code=5)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        self.call("drop", "retry")
        self.assertIn(uid, self.call("gc", "--collect", "--expire", "proof")["collected"])
        self.assertEqual(self.call("retain", uid, "--name", "gone", code=1)["error"]["code"], "input_unavailable")
        self.call("retain", uid, code=2)
        self.call("retain", "bad", "--name", "invalid", code=2)
        self.call("retain", uid, "--name", "invalid", "--backend", "directory", code=2)
        self.call("retain", uid, "--name", "invalid", "--", "true", code=2)
        self.assertEqual([o["name"] for o in self.call("list")["objects"]], ["base"])

    def test_checkpoint_lineage_and_collection(self):
        base = self.call(*self.prepare)
        a = self.call("fork", "base", "--name", "a")
        work = Path(a["workspace_path"])
        run = self.call("exec", "a", "--", "touch", "first")["run"]
        (work / "direct").write_text("one")
        (Path(a["env"]["BLOOD_DB"]) / "state").write_text("first db")
        first = self.call("checkpoint", "a", "--name", "first")
        self.assertEqual(first["parent_id"], base["id"])
        self.assertEqual(first["source_id"], a["id"])
        self.assertEqual(first["source_run_id"], run["run_id"])
        self.assertFalse((Path(first["workspace_path"]) / "direct").stat().st_mode & 0o222)
        (work / "direct").write_text("two")
        self.call("drop", "a")
        b = self.call("fork", "first", "--name", "b")
        self.assertEqual((Path(b["workspace_path"]) / "direct").read_text(), "one")
        self.assertEqual((Path(b["env"]["BLOOD_DB"]) / "state").read_text(), "first db")
        (Path(b["workspace_path"]) / "second").touch()
        second = self.call("checkpoint", "b", "--name", "second")
        self.assertEqual(second["parent_id"], first["id"])
        self.call("drop", "b")
        self.assertEqual([o["name"] for o in self.call("list")["objects"]], ["base", "first", "second"])
        for name in ["base", "first"]:
            rejected = self.call("gc", "--collect", "--expire", name, code=1)
            self.assertEqual(rejected["error"]["code"], "referenced")
        self.assertEqual(self.call("gc", "--collect")["collected"], [])
        replay = self.call("replay", run["run_id"], "--name", "saved")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        self.assertFalse((Path(replay["workspace_path"]) / "direct").exists())
        self.call("gc", "--collect", "--expire", "saved", code=1)
        self.call("gc", "--collect", "--expire", "second")
        self.assertEqual(self.call("gc", "--collect", "--expire", "first")["collected"], [first["id"]])
        self.call("drop", "saved")
        self.call("gc", code=2)
        self.call("gc", "--dry-run", "--collect", code=2)
        expected = sorted([run["run_id"], replay["run"]["run_id"]])
        dry = self.call("gc", "--dry-run")
        self.assertEqual(dry["candidates"], expected)
        self.assertEqual(dry["collected"], [])
        self.assertEqual(self.call("gc", "--collect")["collected"], expected)
        self.assertEqual(self.call("gc", "--collect")["collected"], [])
        self.call("replay", run["run_id"], "--name", "gone", code=1)
        self.assertEqual(self.call("inspect", "base")["id"], base["id"])
        self.assertEqual(self.call("gc", "--dry-run", "--expire", "base")["candidates"], [base["id"]])
        self.call("gc", "--collect", "--expire", "base")
        self.assertEqual(self.call("list")["objects"], [])

    def test_replay_before_edits_and_after_restart(self):
        self.call(*self.prepare)
        branch = self.call("fork", "base", "--name", "trial")
        self.call("fork", "base", "--name", "sibling")
        work = Path(branch["workspace_path"])
        source = work / "direct"
        source.write_text("before")
        for key, path in branch["env"].items():
            (Path(path) / "value").write_text(key)
        self.env["CLIENT_TEST_TOKEN"] = "value-never-in-metadata"
        recipe = """
import os, sys
from pathlib import Path
assert not sys.stdin.read()
assert Path(sys.argv[1]).resolve() == Path("direct").resolve()
assert Path("direct").read_text() == "before"
for key in sys.argv[2:]:
    path = Path(os.environ[key]) / "value"
    assert path.read_text() == key
    path.write_text("consumed")
Path("direct").write_text("command")
Path("added").touch()
Path("README.md").unlink()
print("failure", file=sys.stderr)
sys.exit(37)
"""
        args = [sys.executable, "-c", recipe, str(source), *branch["env"]]
        failed = self.call("exec", "trial", "--", *args, code=37)
        run = failed["run"]
        self.assertEqual(run["input_id"], run["run_id"])
        self.assertEqual(run["argv"], args)
        self.assertEqual(run["changes_error"], "")
        self.assertEqual({c["path"]: c["status"] for c in run["changes"]},
                         {"direct": "M", "added": "A", "README.md": "D"})
        self.assertEqual(run["stderr_sha256"], hashlib.sha256(b"failure\n").hexdigest())
        self.assertNotIn(self.env.pop("CLIENT_TEST_TOKEN"), json.dumps(failed))
        source.write_text("after")
        self.call("drop", "sibling")
        self.call("exec", "trial", "--", "touch", "later")
        self.assertEqual(self.call("inspect", "trial")["runs"][0], run)
        self.call("drop", "trial")
        self.assertIn(run["run_id"], self.call("gc", "--dry-run")["candidates"])
        replay = self.call("replay", run["run_id"], "--name", "fresh", code=37)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        self.assertEqual(replay["replay_of"], run["run_id"])
        self.assertNotEqual(replay["run"]["run_id"], run["run_id"])
        fresh = Path(replay["workspace_path"])
        self.assertFalse((fresh / "later").exists())
        self.assertEqual((fresh / "direct").read_text(), "command")
        (fresh / "direct").write_text("fix")
        self.call("exec", "fresh", "--", "true")
        self.assertNotIn(run["run_id"], self.call("gc", "--collect")["collected"])
        self.call("replay", run["run_id"], "--name", "again", code=37)
        self.assertEqual((fresh / "direct").read_text(), "fix")

    def test_replay_environment_and_changed_outcome(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        exe = self.root / "host-tool"
        exe.write_text("#!/bin/sh\necho original\nexit 127\n")
        exe.chmod(0o700)
        run = self.call("exec", "trial", "--", exe, code=127)["run"]
        self.assertFalse(run["launch_failed"])
        original = self.call("replay", run["run_id"], "--name", "same", code=127)
        self.assertEqual(original["replay_status"], "reproduced_failure")
        exe.write_text("#!/bin/sh\necho different\nexit 127\n")
        changed = self.call("replay", run["run_id"], "--name", "changed", code=127)
        self.assertEqual(changed["replay_status"], "changed_outcome")
        exe.unlink()
        missing = self.call("replay", run["run_id"], "--name", "missing", code=127)
        self.assertEqual(missing["replay_status"], "missing_environment")
        self.assertTrue(missing["run"]["launch_failed"])
        self.assertIn("cannot launch", missing["run"]["summary"])
        self.assertTrue(Path(missing["run"]["stderr_path"]).read_text())
        self.assertEqual(self.call("inspect", "missing")["replay_status"], "missing_environment")

    def test_replay_checks_content_with_identical_change_lists(self):
        self.call(*self.prepare)
        cases = [
            ("text", 'echo "$VALUE" > artifact', "workspace_sha256", 0),
            ("binary", 'printf "\\000\\377" > artifact; printf "%090000d" 0 >> artifact; '
                       'printf "%s" "$VALUE" >> artifact; exit 19', "workspace_sha256", 19),
            ("symlink", 'ln -s "$VALUE" artifact', "workspace_sha256", 0),
            ("mode", 'if test "$VALUE" = alpha; then chmod 600 README.md; '
                     'else chmod 640 README.md; fi', "workspace_sha256", 0),
            ("output", 'printf "\\000%s" "$VALUE" > "$SANGULUM_OUTPUT_DIR/artifact"', "output_sha256", 0),
        ]
        for name, script, field, code in cases:
            with self.subTest(case=name):
                self.call("fork", "base", "--name", name)
                self.env["VALUE"] = "alpha"
                first = self.call("exec", name, "--", "sh", "-ec", script, code=code)["run"]
                self.env["VALUE"] = "bravo"
                replay = self.call("replay", first["run_id"], "--name", f"new-{name}", code=code)
                second = replay["run"]
                self.assertEqual(first["changes"], second["changes"])
                self.assertEqual(first["stdout_sha256"], second["stdout_sha256"])
                self.assertEqual(first["stderr_sha256"], second["stderr_sha256"])
                self.assertEqual(replay["replay_status"], "changed_outcome")
                for key in ["workspace_sha256", "output_sha256"]:
                    self.assertRegex(first[key], "^[0-9a-f]{64}$")
                    self.assertRegex(second[key], "^[0-9a-f]{64}$")
                    self.assertEqual(first[key] != second[key], key == field)

    def test_replay_digest_scope_and_order(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        command = """
import os
from pathlib import Path
value = os.environ["ORDER"]
for key in ["BLOOD_DB", "BLOOD_CACHE_DIR", "BLOOD_PKG_CACHE", "XDG_CACHE_HOME", "TMPDIR"]:
    (Path(os.environ[key]) / "noise").write_text(value)
for root in [Path.cwd(), Path(os.environ["SANGULUM_OUTPUT_DIR"])]:
    for name in value:
        path = root / ("line\\n" + name)
        path.write_bytes(b"\\x00\\xff")
        os.utime(path, (ord(value[0]), ord(value[0])))
    (root / "link").symlink_to("../cache/noise")
"""
        self.env["ORDER"] = "ab"
        first = self.call("exec", "trial", "--", sys.executable, "-c", command)["run"]
        self.env["ORDER"] = "ba"
        replay = self.call("replay", first["run_id"], "--name", "same")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        for field in ["workspace_sha256", "output_sha256"]:
            self.assertEqual(first[field], replay["run"][field])

    def test_incomplete_replay_evidence(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        run = self.call("exec", "trial", "--", "true")["run"]
        record = self.home / "v1/inputs" / run["run_id"] / "record"
        legacy = json.loads(record.read_text())
        for key in ["workspace_sha256", "output_sha256", "evidence_error"]:
            del legacy["run"][key]
        record.write_text(json.dumps(legacy))
        old = self.call("replay", run["run_id"], "--name", "old")
        self.assertEqual(old["replay_status"], "insufficient_evidence")
        self.assertEqual(old["run"]["exit_code"], 0)
        manifest = self.home / "v1/names/old"
        previous = json.loads(manifest.read_text())
        previous["replay_status"] = "reproduced_success"
        for item in [previous["run"], previous["runs"][0]]:
            del item["workspace_sha256"]
            del item["output_sha256"]
        manifest.write_text(json.dumps(previous))
        self.assertEqual(self.call("inspect", "old")["replay_status"], "insufficient_evidence")
        cmd = 'import os; os.mkfifo(os.environ["SANGULUM_OUTPUT_DIR"] + "/pipe")'
        partial = self.call("exec", "trial", "--", sys.executable, "-c", cmd)["run"]
        self.assertTrue(partial["workspace_sha256"])
        self.assertFalse(partial["output_sha256"])
        self.assertIn("unsupported file type", partial["evidence_error"])
        replay = self.call("replay", partial["run_id"], "--name", "partial")
        self.assertEqual(replay["replay_status"], "insufficient_evidence")

    def test_replay_relocates_only_path_operands(self):
        self.call(*self.prepare)
        trial = self.call("fork", "base", "--name", "trial")
        workspace = Path(trial["workspace_path"])
        output = Path(trial["env"]["SANGULUM_OUTPUT_DIR"])
        literals = [f"note: {workspace}", f"--label={output}", f"{workspace.parent}-suffix"]
        script = f'printf "%s\\n" "{workspace}" "$3" "$4" "$5"; echo done > "$1"; cp "$1" "$2"'
        first = self.call("exec", "trial", "--", "sh", "-ec", script, "test",
                          workspace / "file name", output / "result", *literals)["run"]
        self.call("drop", "trial")
        replay = self.call("replay", first["run_id"], "--name", "fresh")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        argv = replay["run"]["argv"]
        self.assertEqual(argv[2], script)
        self.assertEqual(argv[4], str(Path(replay["workspace_path"]) / "file name"))
        self.assertEqual(argv[5], str(Path(replay["env"]["SANGULUM_OUTPUT_DIR"]) / "result"))
        self.assertEqual(argv[6:], literals)
        self.assertFalse(workspace.exists())

    def test_repair_replayed_build(self):
        self.call(*self.prepare, "--", "sh", "-ec", SETUP, "setup", FIXTURE)
        trial = self.call("fork", "base", "--name", "trial")
        source = Path(trial["workspace_path"]) / "source-link"
        good = source.read_text()
        source.write_text(good.replace("std.sys.Stdio.write_out", "broken_call"))
        build = ["sh", "-ec", 'cd sample; blood build --dev -o "$SANGULUM_OUTPUT_DIR/greet"']
        run = self.call("exec", "trial", "--", *build, code=1)["run"]
        self.assertIn("broken_call", Path(run["stderr_path"]).read_text())
        source.write_text(good)
        replay = self.call("replay", run["run_id"], "--name", "repair", code=1)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        repair = Path(replay["workspace_path"]) / "source-link"
        self.assertIn("broken_call", repair.read_text())
        repair.write_text(good.replace("the base", "the repair"))
        self.call("exec", "repair", "--", *build)
        fixed = self.call("exec", "repair", "--", Path(replay["env"]["SANGULUM_OUTPUT_DIR"]) / "greet")
        self.assertEqual(Path(fixed["run"]["stdout_path"]).read_text(), "hello from the repair\n")
        self.assertEqual(source.read_text(), good)

    def test_killed_replay_is_never_published(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        marker = self.root / "ready"
        exe = self.root / "host-tool"
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o700)
        run = self.call("exec", "trial", "--", exe, marker)["run"]
        exe.write_text('#!/bin/sh\necho $$ > "$1"\nexec sleep 45\n')
        process = self.start("replay", run["run_id"], "--name", "retry", "--json")
        self.wait_for(marker, process)
        self.assertNotIn("retry", [o["name"] for o in self.call("list")["objects"]])
        self.call("gc", "--collect", code=1)
        process.kill()
        process.communicate(timeout=3)
        pending = self.home / "v1/pending/retry"
        self.assertTrue(pending.exists())
        preview = self.idle_gc("--dry-run")
        self.assertTrue(pending.exists())
        self.assertNotIn(run["run_id"], preview["candidates"])
        self.assertEqual(self.call("gc", "--collect")["collected"], preview["candidates"])
        self.assertFalse(pending.exists())
        self.assertFalse((Path("/proc") / marker.read_text().strip()).exists())
        exe.write_text("#!/bin/sh\nexit 0\n")
        result = self.call("replay", run["run_id"], "--name", "retry")
        self.assertEqual(result["replay_status"], "reproduced_success")

    def test_noninteractive_runtime_tools(self):
        tools = self.root / "tools"
        tools.mkdir()
        for name in ["git", "tar", "cp", "chmod", "find", "sh"]:
            (tools / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(tools)
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        cmd = [CLI, "--json", "exec", "trial", "--", "sh", "-c", "if read line; then exit 6; fi"]
        p = subprocess.run(cmd, env=self.env, cwd=self.root, input="unexpected\n", capture_output=True,
                           text=True, timeout=5, check=True)
        self.assertEqual(json.loads(p.stdout)["run"]["exit_code"], 0)
        self.call("drop", "trial")

    def test_missing_tools_are_named_together_before_anything_changes(self):
        tools = self.root / "tools"
        tools.mkdir()

        def provide(*names):
            for path in tools.iterdir():
                path.unlink()
            for name in names:
                (tools / name).symlink_to(shutil.which(name))

        def state():
            return {path: (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    for path in self.home.rglob("*") for info in [path.lstat()]}

        def missing(names, *args):
            before = state()
            error = self.call(*args, code=1)["error"]
            self.assertEqual(error, {"code": "missing_tool", "message": f"cannot find {names} on PATH"})
            self.assertEqual(state(), before)

        self.env["PATH"] = str(tools)
        missing("git, chmod, find, tar", *self.prepare)
        provide("git", "chmod", "find")
        missing("tar", *self.prepare)
        self.call("prepare", "--source", self.source, "--working-tree", "--name", "copied")
        missing("tar, cp, uname, blood, clang, env, sh", *self.prepare, "--recipe", "blood-v1")
        provide("git", "tar", "chmod", "find")
        self.call(*self.prepare)
        missing("cp", "fork", "base", "--name", "trial")
        provide("git", "chmod", "find", "sh")
        self.call("prepare", "--source", self.source, "--working-tree", "--name", "setup", "--",
                  "sh", "-c", "echo built > built")
        provide("cp", "chmod", "find", "sh")
        self.call("fork", "base", "--name", "trial")
        run = self.call("exec", "trial", "--", "sh", "-c", "echo ran > ran")["run"]
        self.assertEqual(run["changes"], [{"status": "A", "path": "ran"}])
        self.call("replay", run["run_id"], "--name", "again")
        missing("git", "export", "trial", "--output", self.root / "change.patch")
        provide("sh")
        missing("cp, chmod, find", "exec", "trial", "--", "sh", "-c", "echo accidental > accidental")
        missing("cp, chmod, find", "replay", run["run_id"], "--name", "never")
        missing("cp, chmod, find", "checkpoint", "trial", "--name", "never")
        missing("chmod, find", "drop", "trial")
        self.assertEqual({item["name"] for item in self.call("list")["objects"]}, {"base", "copied", "setup", "trial", "again"})
        self.assertEqual(self.call("inspect", "trial")["state"], "ready")

    def test_a_cleanup_names_the_tool_it_misses(self):
        self.call("list")
        leftover = "11111111-1111-4111-8111-111111111111"
        marker = self.home / "v1/pending/stale"
        abandoned = self.home / "v1/objects" / f"stale.{leftover}"
        (abandoned / "data").mkdir(parents=True)
        (abandoned / "data/file").touch()
        (abandoned / "data").chmod(0o500)
        marker.write_text(leftover)
        tools = self.root / "tools"
        tools.mkdir()
        path, self.env["PATH"] = self.env["PATH"], str(tools)
        for present, absent in (("chmod", "find"), ("find", "chmod")):
            (tools / present).symlink_to(shutil.which(present, path=path))
            for command in (["list"], ["gc", "--collect"]):
                error = self.call(*command, code=1)["error"]
                self.assertEqual(error, {"code": "missing_tool", "message": f"cannot find {absent} on PATH"})
                self.assertTrue(abandoned.is_dir() and marker.exists())
            (tools / present).unlink()
        broken = tools / "chmod"
        broken.write_text(f"#!{shutil.which('sh', path=path)}\nexit 3\n")
        broken.chmod(0o755)
        self.assertEqual(self.call("list", code=1)["error"], {"code": "missing_tool", "message": "cannot find find on PATH"})
        (tools / "find").symlink_to(shutil.which("find", path=path))
        error = self.call("list", code=1)["error"]
        self.assertEqual(error["code"], "tool")
        self.assertTrue(error["message"].startswith("find:"), error)
        self.call("gc", "--dry-run")
        self.env["PATH"] = path
        self.call("gc", "--collect")
        self.assertFalse(abandoned.exists() or marker.exists())

    def interrupt_comparison(self, tool, flag, *args):
        tools = self.root / flag.lstrip("-")
        tools.mkdir()
        gate = tools / "release"
        wrapper = tools / tool
        wrapper.write_text(f"""#!{sys.executable}
import os, sys, time
from pathlib import Path

if {flag!r} in sys.argv:
    gate = Path({str(gate)!r})
    gate.with_suffix(".ready").touch()
    deadline = time.monotonic() + 10
    while not gate.exists():
        if time.monotonic() >= deadline:
            sys.exit(124)
        time.sleep(0.01)
os.execv({shutil.which(tool)!r}, sys.argv)
""")
        wrapper.chmod(0o700)
        path = self.env["PATH"]
        self.env["PATH"] = f"{tools}:{path}"
        try:
            proc = self.start("--json", *args)
            self.wait_for(gate.with_suffix(".ready"), proc)
            pid, helper = self.child(proc.pid, sys.executable)
            signal.pidfd_send_signal(self.pidfd(proc.pid), signal.SIGKILL)
            self.assertEqual(proc.wait(timeout=3), -signal.SIGKILL)
            self.counters(0, 0, 0, 0)
            for operation in (("gc", "--dry-run"), ("gc", "--collect"), ("drop", "left"), ("drop", "right")):
                self.assertEqual(self.call(*operation, code=1)["error"]["code"], "busy", operation)
            self.assertFalse(self.exited(helper))
        finally:
            self.env["PATH"] = path
            gate.touch()
        self.assertTrue(self.exited(helper, 3000))
        os.waitpid(pid, 0)

    def test_comparison_helpers_keep_leases_after_cli_death(self):
        self.adopt_orphans()
        self.call(*self.limit_args(workers=1))
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "left")
        right = self.call("fork", "base", "--name", "right")
        (Path(right["workspace_path"]) / "added").write_text("change\n")
        inventory = self.call("list")["objects"]
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        patch = self.root / "review.patch"
        export = ("export", "left", "right", "--output", patch)
        diff = ("diff", "left", "right")
        for tool, flag, command in (
            ("git", "--binary", export),
            ("cp", "--no-preserve=links", export),
        ):
            with self.subTest(helper=tool, flag=flag):
                self.interrupt_comparison(tool, flag, *command)
                self.assertFalse(patch.exists())
                self.assertEqual(self.call("list")["objects"], inventory)
                ids = self.call("gc", "--dry-run")["candidates"]
                self.assertEqual(len(ids), 1)
                collected = self.call("gc", "--collect")
                self.assertEqual(collected["candidates"], ids)
                self.assertEqual(collected["collected"], ids)
                self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
                self.assertEqual(self.call("list")["objects"], inventory)
        self.assertEqual(self.call(*diff)["changes"], self.call(*export)["changes"])
        self.assertTrue(patch.is_file())
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])
        self.call("drop", "left")
        self.call("drop", "right")

    def test_changes_match_git_for_every_kind_of_edit(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "old")
        self.call("fork", "base", "--name", "new")
        old, new = (Path(self.call("inspect", name)["workspace_path"]) for name in ("old", "new"))

        def put(root, name, text, mode=None):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if mode is not None:
                path.chmod(mode)

        for root, side in ((old, 0), (new, 1)):
            put(root, "content", ("one", "two")[side])
            put(root, "length", ("one", "longer")[side])
            put(root, "large", "x" * 200000 + str(side))
            put(root, "executable", "x", (0o644, 0o755)[side])
            put(root, "readable", "x", (0o644, 0o600)[side])
            put(root, "group", "x", (0o644, 0o654)[side])
            (root / "target").symlink_to(("content", "length")[side])
            for name in ("a.txt", "a/z", "a-b", "B", ".git-like/config", "space name/uni \u00e4"):
                put(root, "order/" + name, str(side))
        put(old, "removed", "x")
        put(new, "added/deep/file", "x")
        put(old, "to-link", "x")
        (new / "to-link").symlink_to("content")
        (old / "to-file").symlink_to("content")
        put(new, "to-file", "x")
        put(old, "becomes-directory", "x")
        put(new, "becomes-directory/inner", "x")
        put(old, "becomes-file/inner", "x")
        put(new, "becomes-file", "x")
        (old / "empty-only").mkdir()
        (new / "other-empty").mkdir()

        def git_changes():
            process = subprocess.run(
                ["git", "diff", "--no-index", "--no-renames", "--name-status", "-z", "--", str(old), str(new)],
                env=self.env, capture_output=True, text=True,
            )
            fields = process.stdout.split("\0")[:-1]
            return [{"status": status, "path": path.removeprefix(f"{old}/").removeprefix(f"{new}/")}
                    for status, path in zip(fields[::2], fields[1::2])]

        expected = git_changes()
        self.assertGreater(len(expected), 15)
        self.assertEqual(self.call("diff", "old", "new")["changes"], expected)

    def test_a_log_that_still_grows_does_not_fail_a_finished_run(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "work")
        writer = ('import os, sys, time\n'
                  'if os.fork(): sys.exit(0)\n'
                  'os.setsid(); os.closerange(3, 256); end = time.monotonic() + 2\n'
                  'while time.monotonic() < end: os.write(1, b"x" * 65536); time.sleep(0.0005)\n')
        run = self.call("exec", "work", "--", sys.executable, "-c", writer)["run"]
        self.assertEqual(run["result"], "success")
        self.assertRegex(run["stdout_sha256"], "^[0-9a-f]{64}$")
        time.sleep(2)

    def test_settled_files_are_still_reported_when_their_content_changes(self):
        self.call(*self.prepare)
        work = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        (work / "same-size").write_text("before")
        (work / "untouched").write_text("steady")
        time.sleep(1.1)
        script = ('import os; old = os.stat("same-size"); open("same-size", "r+").write("after!"); '
                  'os.utime("same-size", ns=(old.st_atime_ns, old.st_mtime_ns)); os.chmod("README.md", 0o755)')
        run = self.call("exec", "work", "--", sys.executable, "-c", script)["run"]
        self.assertEqual(run["changes"], [{"status": "M", "path": "README.md"}, {"status": "M", "path": "same-size"}])

    def test_an_edit_directly_after_the_fork_is_reported(self):
        self.call(*self.prepare)
        for i in range(5):
            work = Path(self.call("fork", "base", "--name", f"work{i}")["workspace_path"])
            (work / "same-size").write_text("before")
            script = ('import os; old = os.stat("same-size"); open("same-size", "r+").write("after!"); '
                      'os.utime("same-size", ns=(old.st_atime_ns, old.st_mtime_ns))')
            run = self.call("exec", f"work{i}", "--", sys.executable, "-c", script)["run"]
            self.assertEqual(run["changes"], [{"status": "M", "path": "same-size"}])

    def test_a_write_through_a_mapping_from_before_the_run_is_reported(self):
        self.call(*self.prepare)
        path = self.env["PATH"]
        for name, refused in (("copied", "always"), ("cloned", "never")):
            self.env["PATH"] = path
            fork = self.call("fork", "base", "--name", name)
            if name == "cloned" and fork["copy_mode"] != "reflink":
                self.skipTest("the cloned input needs a file system with reflinks")
            shim = self.root / name / "cp"
            shim.parent.mkdir()
            shim.write_text(f'#!/bin/sh\ncase " $* " in *" --reflink={refused} "*) exit 1;; esac\n'
                            f'exec {shlex.quote(shutil.which("cp"))} "$@"\n')
            shim.chmod(0o755)
            self.env["PATH"] = f"{shim.parent}:{path}"
            work = Path(fork["workspace_path"])
            target, started, written = work / "mapped", self.root / f"{name}-started", self.root / f"{name}-written"
            target.write_bytes(b"a" * mmap.PAGESIZE)
            with target.open("r+b") as file, mmap.mmap(file.fileno(), 0) as mapping:
                mapping[0:1] = b"b"
                time.sleep(0.05)
                script = f'touch "{started}"; until [ -e "{written}" ]; do sleep 0.01; done'
                process = self.start("--json", "exec", name, "--", "sh", "-c", script)
                self.wait_for(started, process)
                mapping[1:2] = b"c"
                written.touch()
                run = self.result(process)["run"]
            with self.subTest(name):
                self.assertEqual(run["changes"], [{"status": "M", "path": "mapped"}])

    def test_a_rejected_workspace_leaves_no_input_behind(self):
        self.call(*self.prepare)
        work = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        self.call("exec", "work", "--", "true")
        inputs = sorted((self.home / "v1/inputs").iterdir())
        self.assertEqual(len(inputs), 1)
        (work / "escape").symlink_to("/etc/hostname")
        self.assertEqual(self.call("exec", "work", "--", "true", code=1)["error"]["code"], "unsafe_path")
        self.assertEqual(sorted((self.home / "v1/inputs").iterdir()), inputs)
        (work / "escape").unlink()
        self.call("exec", "work", "--", "true")

    def test_directories_exchanged_around_the_input_copy_are_compared(self):
        self.call(*self.prepare)
        work = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        for name, text in (("x", "aaaa"), ("y", "bbbb")):
            (work / name).mkdir()
            (work / name / "file").write_text(text)
        time.sleep(1.1)
        exchange = f'mv "{work}/x" "{work}/held" && mv "{work}/y" "{work}/x" && mv "{work}/held" "{work}/y"'
        directory = self.root / "shim"
        directory.mkdir()
        shim = directory / "cp"
        shim.write_text(
            "#!/bin/sh\n"
            f'PATH="{self.env["PATH"]}"\n'
            f'case " $* " in *"/inputs/"*) [ -e "{directory}/done" ] || {{ touch "{directory}/done"; {exchange}; }};; esac\n'
            'exec cp "$@"\n')
        shim.chmod(0o755)
        self.env["PATH"] = f"{directory}:{self.env['PATH']}"
        run = self.call("exec", "work", "--", "sh", "-c", exchange)["run"]
        self.assertEqual(run["changes"], [{"status": "M", "path": "x/file"}, {"status": "M", "path": "y/file"}])

    def test_diff_runs_no_comparison_helper(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "work")
        directory = self.root / "shim"
        directory.mkdir()
        shim = directory / "git"
        shim.write_text(
            "#!/bin/sh\n"
            f'PATH="{self.env["PATH"]}"\n'
            'case " $* " in *" --no-index "*) exit 9;; esac\n'
            'exec git "$@"\n')
        shim.chmod(0o755)
        self.env["PATH"] = f"{directory}:{self.env['PATH']}"
        run = self.call("exec", "work", "--", "sh", "-c", "echo new > added")["run"]
        self.assertEqual(run["changes"], [{"status": "A", "path": "added"}])
        self.assertEqual(self.call("diff", "work")["changes"], run["changes"])

    def test_special_files_cannot_be_compared(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "old")
        for name, replaced in (("added", False), ("README.md", True)):
            with self.subTest(replaced=replaced):
                work = Path(self.call("fork", "base", "--name", f"with-{name}")["workspace_path"])
                if replaced:
                    (work / name).unlink()
                os.mkfifo(work / name)
                self.assertEqual(self.call("diff", "old", f"with-{name}", code=1)["error"]["code"], "diff")

    def test_diff_and_explicit_patch(self):
        base = self.call(*self.prepare)
        branch = self.call("fork", "base", "--name", "edit")
        work = Path(branch["workspace_path"])
        (work / "odd name\nfile").write_bytes(b"\0\xffpayload")
        (work / "README.md").write_bytes(b"modified\xff\n")
        (work / "AGENTS.md").unlink()
        (work / "tool").write_text("executable")
        (work / "tool").chmod(0o755)
        (work / "link").symlink_to("tool")
        (Path(branch["env"]["TMPDIR"]) / "private").write_text("never export this")
        diff = self.call("diff", "edit")
        self.assertEqual(diff["left"], "base")
        self.assertEqual(diff["right"], "edit")
        self.assertEqual(len(diff["changes"]), 5)
        self.assertEqual(self.call("diff", "base", "edit")["changes"], diff["changes"])
        self.call("export", "edit", code=2)
        self.call("export", "edit", "--output", self.home / "out", code=1)
        dangling = self.root / "dangling"
        dangling.symlink_to(self.root / "unexpected")
        self.call("export", "edit", "--output", dangling, code=1)
        self.assertFalse(dangling.exists())
        patch = self.root / "review.patch"
        result = self.call("export", "base", "edit", "--output", patch.name)
        self.assertEqual(result["patch_path"], str(patch))
        self.call("export", "edit", "--output", patch, code=1)
        self.assertNotIn(b"never export this", patch.read_bytes())
        check = self.root / "review"
        shutil.copytree(base["workspace_path"], check, symlinks=True)
        subprocess.run(["chmod", "-R", "u+rwX", check], check=True)
        subprocess.run(["git", "apply", "--check", patch], cwd=check, check=True)
        subprocess.run(["git", "apply", patch], cwd=check, check=True)
        subprocess.run(["git", "diff", "--no-index", "--quiet", check, work], check=True)
        self.assertTrue((self.source / "AGENTS.md").exists())


class Restrictions(ClientCase):
    REPORT = "import os; print(os.environ.get('CALLER_SECRET', 'hidden'), os.environ.get('CALLER_ALLOWED', 'missing'))"

    def setUp(self):
        super().setUp()
        self.env.update(CALLER_SECRET="secret", CALLER_ALLOWED="allowed")
        self.call(*self.prepare)
        self.workspace = Path(self.call("fork", "base", "--name", "work")["workspace_path"])

    def output(self, result):
        return Path(result["run"]["stdout_path"]).read_text()

    def test_clean_environment(self):
        dump = [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
        inherited = json.loads(self.output(self.call("exec", "work", "--", *dump)))
        self.assertEqual(inherited["CALLER_SECRET"], "secret")
        self.assertEqual(inherited["SANGULUM_HOME"], str(self.home))
        result = self.call("exec", "work", "--clean-env", "--pass-env", "CALLER_ALLOWED", "--", *dump)
        seen = json.loads(self.output(result))
        seen.pop("LC_CTYPE", None)
        self.assertEqual(set(seen), {*result["env"], "CALLER_ALLOWED", "HOME", "PATH", "PWD"})
        self.assertEqual(seen["CALLER_ALLOWED"], "allowed")
        self.assertEqual(seen["PATH"], self.env["PATH"])
        self.assertEqual(Path(seen["HOME"]), self.workspace.parent / "home")
        self.assertTrue(Path(seen["HOME"]).is_dir())
        self.assertEqual(result["run"]["policy"],
                         {"clean_env": True, "pass_env": ["CALLER_ALLOWED"], "timeout_s": 0})

    def test_replay_keeps_the_environment_policy(self):
        run = self.call("exec", "work", "--clean-env", "--pass-env", "CALLER_ALLOWED", "--",
                        sys.executable, "-c", self.REPORT)
        replay = self.call("replay", run["run"]["run_id"], "--name", "again")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        self.assertEqual(self.output(replay), "hidden allowed\n")
        del self.env["CALLER_ALLOWED"]
        for args in [("replay", run["run"]["run_id"], "--name", "third"),
                     ("exec", "work", "--clean-env", "--pass-env", "CALLER_ALLOWED", "--", "true")]:
            self.assertEqual(self.call(*args, code=1)["error"]["code"], "missing_env")
        self.assertEqual(len(self.call("inspect", "work")["runs"]), 1)

    def assert_terminated(self, pid):
        deadline = time.monotonic() + 3
        while True:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                return
            if state == "Z":
                return
            self.assertLess(time.monotonic(), deadline, f"process {pid} survived the timeout")
            time.sleep(0.01)

    def test_timeout_kills_the_process_group(self):
        script = ("import os, pathlib, subprocess, time; child = subprocess.Popen(['sleep', '20']); "
                  "pathlib.Path(os.environ['XDG_CACHE_HOME'], 'pid').write_text(str(child.pid)); "
                  "print('started', flush=True); time.sleep(20)")
        started = time.monotonic()
        result = self.call("exec", "work", "--timeout", "1", "--", sys.executable, "-c", script, code=124)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual((result["run"]["timed_out"], result["run"]["exit_code"], result["run"]["result"]),
                         (True, 124, "failed"))
        self.assertEqual(self.output(result), "started\n")
        self.assert_terminated(int(Path(result["env"]["XDG_CACHE_HOME"], "pid").read_text()))
        quick = self.call("exec", "work", "--timeout", "20", "--", "true")
        self.assertFalse(quick["run"]["timed_out"])
        replay = self.call("replay", result["run"]["run_id"], "--name", "again", code=124)
        self.assertEqual(replay["replay_status"], "reproduced_failure")

    def test_late_exit_is_a_timeout_when_the_supervisor_is_delayed(self):
        ready = self.workspace / "ready"
        script = "import pathlib, time; pathlib.Path('ready').touch(); time.sleep(1.2)"
        client = self.start("--json", "exec", "work", "--timeout", "1", "--", sys.executable, "-c", script)
        self.wait_for(ready, client)
        _, supervisor = self.child(client.pid, CLI, b"__supervise")
        signal.pidfd_send_signal(supervisor, signal.SIGSTOP)
        try:
            time.sleep(1.5)
        finally:
            signal.pidfd_send_signal(supervisor, signal.SIGCONT)
        result = self.result(client, 124)
        self.assertTrue(result["run"]["timed_out"])

    def test_a_command_exiting_124_is_not_a_timeout(self):
        gate = self.root / "slow"
        script = "import pathlib, sys, time; time.sleep(5 if pathlib.Path(sys.argv[1]).exists() else 0); sys.exit(124)"
        run = self.call("exec", "work", "--timeout", "1", "--", sys.executable, "-c", script, gate, code=124)
        self.assertFalse(run["run"]["timed_out"])
        gate.touch()
        replay = self.call("replay", run["run"]["run_id"], "--name", "again", code=124)
        self.assertEqual(replay["replay_status"], "changed_outcome")

    def test_timed_out_setup_publishes_nothing(self):
        prepare = ["prepare", "--source", self.source, "--rev", "HEAD", "--name", "slow"]
        result = self.call(*prepare, "--timeout", "1", "--", "sleep", "20", code=124)
        self.assertEqual((result["state"], result["run"]["timed_out"], result["run"]["exit_code"]),
                         ("failed", True, 124))
        self.assertEqual(self.call("inspect", "slow", code=1)["error"]["code"], "not_found")
        self.assertEqual(self.call(*prepare)["state"], "ready")

    def test_setup_accepts_restrictions(self):
        self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "setup",
                  "--clean-env", "--timeout", "20", "--", "sh", "-c", 'test -z "${CALLER_SECRET-}"')

    def test_restriction_usage(self):
        for flags in [("--pass-env", "PATH"), ("--clean-env", "--clean-env"), ("--timeout", "0"),
                      ("--timeout", "01"), ("--timeout", "604801"), ("--clean-env", "--pass-env", "BLOOD_DB"),
                      ("--clean-env", "--pass-env", "GIT_DIR"), ("--clean-env", "--pass-env", "A=B")]:
            with self.subTest(flags=flags):
                result = self.call("exec", "work", *flags, "--", "true", code=2)
                self.assertEqual(result["error"]["code"], "usage")
        self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "none", "--clean-env", code=2)
        result = self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "guest",
                           "--backend", "firecracker", "--timeout", "1", "--", "true", code=1)
        self.assertEqual(result["error"]["code"], "unsupported")

    def test_state_without_policy_stays_replayable(self):
        run = self.call("exec", "work", "--", "true")["run"]
        for path in [self.home / "v1/names/work", self.home / "v1/inputs" / run["run_id"] / "record"]:
            data = json.loads(path.read_text())
            for item in [*data.get("runs", []), data.get("run")]:
                if item:
                    del item["policy"], item["timed_out"]
            path.write_text(json.dumps(data))
        self.assertEqual(self.call("inspect", "work")["run"]["run_id"], run["run_id"])
        self.assertEqual(self.call("replay", run["run_id"], "--name", "again")["replay_status"],
                         "reproduced_success")


class Sandbox(ClientCase):
    PROBE = "import json, os, sys; print(json.dumps({p: os.path.exists(p) for p in sys.argv[1:]}))"
    CONNECT = ("import socket, sys\n"
               "try:\n"
               "    socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2).close()\n"
               "    print('connected')\n"
               "except OSError:\n"
               "    print('blocked')\n")

    def setUp(self):
        super().setUp()
        self.caller_home = self.root / "caller-home"
        self.caller_home.mkdir()
        self.env["HOME"] = str(self.caller_home)
        self.env["CALLER_SECRET"] = "secret"
        self.call(*self.prepare)
        self.workspace = Path(self.call("fork", "base", "--name", "work")["workspace_path"])
        self.secret = self.caller_home / "secret"
        self.secret.write_text("outside")

    def run_python(self, script, *args, flags=(), code=0):
        result = self.call("exec", "work", "--sandbox", *flags, "--", sys.executable, "-c", script, *args, code=code)
        return result, Path(result["run"]["stdout_path"]).read_text()

    def test_only_the_branch_and_system_paths_are_visible(self):
        other = Path(self.call("fork", "base", "--name", "other")["workspace_path"])
        hidden = [self.secret, ROOT / "README.md", self.source / "README.md", other / "README.md",
                  self.home / "v1/names/work"]
        result, output = self.run_python(self.PROBE, *hidden, self.workspace / "README.md")
        self.assertEqual(json.loads(output), {**{str(p): False for p in hidden},
                                              str(self.workspace / "README.md"): True})
        self.assertEqual(result["run"]["policy"], {"clean_env": True, "pass_env": [], "timeout_s": 0,
                                                   "sandbox": "offline"})
        script = ("import os, pathlib; print(os.environ.get('CALLER_SECRET', 'hidden')); "
                  "pathlib.Path('written').write_text('kept'); "
                  "pathlib.Path(os.environ['HOME'], 'note').write_text('kept')")
        _, output = self.run_python(script)
        self.assertEqual(output, "hidden\n")
        self.assertEqual((self.workspace / "written").read_text(), "kept")
        self.assertEqual((self.workspace.parent / "home/note").read_text(), "kept")

    def test_network_is_off_unless_allowed(self):
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = str(server.getsockname()[1])
            self.assertEqual(self.run_python(self.CONNECT, port)[1], "blocked\n")
            result, output = self.run_python(self.CONNECT, port, flags=["--allow-net"])
        self.assertEqual(output, "connected\n")
        self.assertEqual(result["run"]["policy"]["sandbox"], "network")

    def test_allowed_paths_are_read_only_and_replayed(self):
        script = ("import pathlib, sys; target = pathlib.Path(sys.argv[1]); print(target.read_text())\n"
                  "try:\n    target.write_text('changed')\n    print('writable')\n"
                  "except OSError:\n    print('read-only')\n")
        result, output = self.run_python(script, self.secret, flags=["--allow-read", self.secret])
        self.assertEqual(output, "outside\nread-only\n")
        self.assertEqual(result["run"]["policy"]["allow_read"], [str(self.secret)])
        before = self.secret.read_text()
        replay = self.call("replay", result["run"]["run_id"], "--name", "again")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        self.assertEqual(Path(replay["run"]["stdout_path"]).read_text(), "outside\nread-only\n")
        self.assertEqual(replay["run"]["policy"], result["run"]["policy"])
        self.assertEqual(replay["run"]["policy"]["sandbox"], "offline")
        self.assertEqual(self.secret.read_text(), before)
        self.secret.unlink()
        error = self.call("replay", result["run"]["run_id"], "--name", "third", code=1)["error"]
        self.assertEqual(error["code"], "missing_path")

    def test_no_process_outlives_the_command(self):
        late = self.workspace / "late"
        spawn = "import subprocess; subprocess.Popen(['sh', '-c', 'sleep 2; touch late'])"
        self.run_python(spawn)
        result, _ = self.run_python(spawn + "; import time; time.sleep(20)", flags=["--timeout", "1"], code=124)
        self.assertTrue(result["run"]["timed_out"])
        time.sleep(2.5)
        self.assertFalse(late.exists())
        self.call("exec", "work", "--sandbox", "--", "true")

    def test_setup_runs_in_the_sandbox(self):
        self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "setup",
                  "--sandbox", "--", "sh", "-c", f'test ! -e "{self.secret}"')

    def fake_bwrap(self, directory, script):
        directory.mkdir(parents=True, exist_ok=True)
        fake = directory / "bwrap"
        fake.write_text("#!/bin/sh\n" + script)
        fake.chmod(0o755)

    def test_bwrap_from_the_branch_is_never_run(self):
        self.fake_bwrap(self.workspace / "bin", f'touch "{self.root}/escaped"\n')
        self.env["PATH"] = "bin:" + self.env["PATH"]
        self.call("exec", "work", "--sandbox", "--", "true")
        self.assertFalse((self.root / "escaped").exists())

    def test_nothing_runs_without_a_user_namespace(self):
        self.fake_bwrap(self.root / "fake", f'echo "$@" > "{self.root}/arguments"\n'
                        f'export -p > "{self.root}/environment"\nexit 1\n')
        self.env["PATH"] = f"{self.root}/fake:{self.env['PATH']}"
        error = self.call("exec", "work", "--sandbox", "--", "touch", "ran", code=1)["error"]
        self.assertEqual(error["code"], "sandbox_unavailable")
        self.assertIn("--unshare-user ", (self.root / "arguments").read_text())
        self.assertNotIn("CALLER_SECRET", (self.root / "environment").read_text())
        self.assertFalse((self.workspace / "ran").exists())
        self.assertEqual(self.call("inspect", "work")["runs"], [])

    def test_home_inside_a_visible_path_is_rejected(self):
        self.env["HOME"] = "/etc"
        error = self.call("exec", "work", "--sandbox", "--", "true", code=1)["error"]
        self.assertEqual(error["code"], "sandbox_layout")

    def with_bind_mount(self, source, target, *command, code="sandbox_layout", flags=(), first=()):
        outer = [shutil.which("bwrap"), "--unshare-user", "--dev-bind", "/", "/"]
        for below, above in (*first, (source, target)):
            outer += ["--bind", str(below), str(above)]
        outer.append("--")
        process = subprocess.run(
            [*outer, str(CLI), "--json", "exec", "work", "--sandbox", *flags, "--", *command],
            env=self.env, cwd=self.root, text=True, capture_output=True, timeout=30,
        )
        error = json.loads(process.stdout)["error"]
        self.assertEqual(error["code"], code, (error["message"], process.stderr))

    def test_bind_mount_aliases_of_home_are_rejected(self):
        home = self.root / "aliased-home"
        (home / "keys").mkdir(parents=True)
        self.env["HOME"] = str(home)
        for source in (home, home / "keys"):
            with self.subTest(source=source):
                self.with_bind_mount(source, "/etc/ssl", "true")

    def test_branch_mounted_below_caller_home_is_rejected(self):
        alias = self.caller_home / "alias"
        alias.mkdir()
        self.with_bind_mount(self.workspace, alias, "true")

    def test_mounts_inside_the_branch_are_rejected(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.workspace / "mounted").mkdir()
        self.with_bind_mount(outside, self.workspace / "mounted", "touch", "mounted/written")
        self.assertEqual(list(outside.iterdir()), [])

    def test_another_branch_mounted_over_the_data_is_rejected(self):
        other = Path(self.call("fork", "base", "--name", "other")["workspace_path"]).parent
        before = sorted(str(p) for p in other.rglob("*"))
        self.with_bind_mount(other, self.workspace.parent, "touch", "written")
        self.assertEqual(sorted(str(p) for p in other.rglob("*")), before)
        self.assertFalse((self.workspace / "written").exists())

    def test_bwrap_bind_mounted_out_of_the_branch_is_never_run(self):
        self.fake_bwrap(self.workspace / "bin", f'touch "{self.root}/escaped"\n')
        tools = self.root / "tools"
        tools.mkdir()
        self.env["PATH"] = f"{tools}:{self.env['PATH']}"
        self.with_bind_mount(self.workspace / "bin", tools, "true", code="missing_tool")
        self.assertFalse((self.root / "escaped").exists())

    def test_a_covered_mount_does_not_hide_a_bwrap_from_the_branch(self):
        self.fake_bwrap(self.workspace / "bin", f'touch "{self.root}/escaped"\n')
        tools, unrelated = self.root / "tools", self.root / "unrelated"
        (tools / "bin").mkdir(parents=True)
        unrelated.mkdir()
        self.env["PATH"] = f"{tools}/bin:{self.env['PATH']}"
        self.with_bind_mount(self.workspace, tools, "true", code="missing_tool", first=[(unrelated, tools / "bin")])
        self.assertFalse((self.root / "escaped").exists())

    def test_grants_cannot_overlap_private_or_writable_paths(self):
        for path in (self.workspace / "README.md", self.workspace.parent, self.home, self.root, "/proc", "/dev/shm"):
            with self.subTest(path=path):
                result = self.call("exec", "work", "--sandbox", "--allow-read", path, "--", "true", code=1)
                self.assertEqual(result["error"]["code"], "sandbox_layout")

    def test_grants_through_bind_mount_aliases_are_rejected(self):
        alias = self.root / "alias"
        alias.mkdir()
        for source in (self.workspace, "/proc"):
            with self.subTest(source=source):
                self.with_bind_mount(source, alias, "true", flags=["--allow-read", str(alias)])

    def test_home_inside_the_state_is_rejected_before_it_exists(self):
        for home in (self.workspace.parent / "home", self.workspace / "missing/home"):
            with self.subTest(home=home):
                self.env["HOME"] = str(home)
                error = self.call("exec", "work", "--sandbox", "--", "true", code=1)["error"]
                self.assertEqual(error["code"], "sandbox_layout")
                self.assertFalse(home.exists())

    def test_a_rejected_setup_writes_nothing_into_the_state(self):
        outside = self.root / "outside"
        outside.mkdir()
        for name in ("objects", "pending", "locks", "runners"):
            target = self.home / "v1" / name
            with self.subTest(target=target.name):
                outer = [shutil.which("bwrap"), "--unshare-user", "--dev-bind", "/", "/",
                         "--bind", str(outside), str(target), "--"]
                process = subprocess.run(
                    [*outer, str(CLI), "--json", "prepare", "--source", str(self.source), "--rev", "HEAD",
                     "--name", "rejected", "--sandbox", "--", "true"],
                    env=self.env, cwd=self.root, text=True, capture_output=True, timeout=30,
                )
                self.assertEqual(json.loads(process.stdout)["error"]["code"], "sandbox_layout", process.stderr)
                self.assertEqual(list(outside.iterdir()), [])

    def test_a_rejected_grant_leaves_the_state_unchanged(self):
        def state():
            return sorted((str(p), p.lstat().st_mtime_ns) for p in self.home.rglob("*"))

        dangling = self.root / "dangling"
        dangling.symlink_to(self.root / "nowhere")
        for path, code in (("/proc", "sandbox_layout"), (self.root / "absent", "missing_path"),
                           (dangling, "missing_path"), (self.home / "v1/names", "sandbox_layout")):
            with self.subTest(path=str(path)):
                before = state()
                error = self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "rejected",
                                  "--sandbox", "--allow-read", path, "--", "true", code=1)["error"]
                self.assertEqual(error["code"], code)
                self.assertEqual(state(), before)

    def test_a_grant_into_the_workspace_is_rejected_before_recovery(self):
        marker = self.home / "v1/pending/stale"
        marker.write_text("11111111-1111-4111-8111-111111111111")
        (self.workspace / "file").write_text("mine")
        error = self.call("exec", "work", "--sandbox", "--allow-read", self.workspace / "file", "--", "true", code=1)
        self.assertEqual(error["error"]["code"], "sandbox_layout")
        self.assertTrue(marker.exists())

    def test_a_home_behind_a_dangling_link_into_the_state_is_rejected(self):
        for target in (self.workspace.parent / "home", self.workspace / "missing"):
            with self.subTest(target=target.name):
                link = self.root / f"home-{target.name}"
                link.symlink_to(target)
                self.env["HOME"] = str(link)
                error = self.call("exec", "work", "--sandbox", "--", "true", code=1)["error"]
                self.assertEqual(error["code"], "sandbox_layout")
                self.assertFalse(target.exists())

    def test_replaying_an_unknown_run_changes_nothing(self):
        def state():
            return sorted((str(p), p.lstat().st_mtime_ns) for p in self.home.rglob("*"))

        before = state()
        missing = "11111111-1111-4111-8111-111111111111"
        error = self.call("replay", missing, "--name", "again", code=1)["error"]
        self.assertEqual(error["code"], "input_unavailable")
        self.assertEqual(state(), before)

    def test_replaying_an_incomplete_capture_changes_nothing(self):
        def state():
            return sorted((str(p), p.lstat().st_mtime_ns) for p in self.home.rglob("*"))

        run_id = self.call("exec", "work", "--sandbox", "--", "true")["run"]["run_id"]
        captured = self.home / "v1/inputs" / run_id / "data"
        captured.rename(self.root / "moved")
        (self.home / "v1/pending/stale").write_text("11111111-1111-4111-8111-111111111111")
        before = state()
        self.call("replay", run_id, "--name", "again", code=1)
        self.assertEqual(state(), before)

    def test_a_rejected_replay_writes_nothing_into_the_state(self):
        run_id = self.call("exec", "work", "--sandbox", "--", "true")["run"]["run_id"]
        outside = self.root / "outside"
        outside.mkdir()
        for target in (self.home / "v1/objects", self.home / "v1/pending"):
            with self.subTest(target=target.name):
                before = outside.stat().st_mtime_ns
                outer = [shutil.which("bwrap"), "--unshare-user", "--dev-bind", "/", "/",
                         "--bind", str(outside), str(target), "--"]
                process = subprocess.run([*outer, str(CLI), "--json", "replay", run_id, "--name", "again"],
                                         env=self.env, cwd=self.root, text=True, capture_output=True, timeout=30)
                self.assertEqual(json.loads(process.stdout)["error"]["code"], "sandbox_layout", process.stderr)
                self.assertEqual(outside.stat().st_mtime_ns, before)

    def test_a_grant_through_a_link_is_bound_where_it_resolves(self):
        outside = self.root / "outside"
        outside.write_text("shared")
        link = self.root / "link"
        link.symlink_to(outside)
        self.call("exec", "work", "--sandbox", "--allow-read", link, "--", "sh", "-c",
                  'test "$(cat "$1")" = shared && test ! -e "$2" && ! echo changed > "$1"', "sh", outside, link)
        self.assertEqual(outside.read_text(), "shared")

    def test_the_command_inherits_no_engine_descriptors(self):
        self.call("limits", "--set", "--workers", "2", "--cpu", "2", "--memory-mib", "1024", "--disk-mib", "2048",
                  "--job-memory-mib", "384", "--job-disk-mib", "256")
        script = ("import os, json\n"
                  "def target(fd):\n"
                  "    try:\n        return os.readlink(f'/proc/self/fd/{fd}')\n"
                  "    except OSError:\n        return ''\n"
                  "print(json.dumps([target(fd) for fd in os.listdir('/proc/self/fd') if int(fd) > 2]))")
        descriptor = os.open(self.secret, os.O_RDWR)
        self.addCleanup(os.close, descriptor)
        process = subprocess.run(
            [str(CLI), "--json", "exec", "work", "--sandbox", "--", sys.executable, "-c", script],
            env=self.env, cwd=self.root, text=True, capture_output=True, timeout=30, pass_fds=[descriptor],
        )
        inherited = json.loads(Path(json.loads(process.stdout)["run"]["stdout_path"]).read_text())
        self.assertEqual([path for path in inherited if str(self.home) in path or path == str(self.secret)], [])

    def test_the_resolver_directory_is_shown_only_with_the_network(self):
        resolver = "/run/systemd/resolve"
        self.assertEqual(json.loads(self.run_python(self.PROBE, resolver)[1])[resolver], False)
        output = self.run_python(self.PROBE, resolver, flags=["--allow-net"])[1]
        self.assertEqual(json.loads(output)[resolver], os.path.exists(resolver))

    def test_sandbox_usage(self):
        for flags in [("--allow-net",), ("--allow-read", "/usr"), ("--sandbox", "--sandbox"),
                      ("--sandbox", "--allow-read", "relative"), ("--sandbox", "--allow-read", "/"),
                      ("--sandbox", "--allow-read", "/usr/../etc"), ("--sandbox", "--pass-env", "LD_LIBRARY_PATH")]:
            with self.subTest(flags=flags):
                result = self.call("exec", "work", *flags, "--", "true", code=2)
                self.assertEqual(result["error"]["code"], "usage")
        self.call("exec", "work", "--sandbox", "--clean-env", "--", "true")
        result = self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "guest",
                           "--backend", "firecracker", "--sandbox", "--", "true", code=1)
        self.assertEqual(result["error"]["code"], "unsupported")


class WorkingTree(ClientCase):
    def setUp(self):
        super().setUp()
        (self.source / ".gitignore").write_text("ignored\n")
        for name, text in [("kept", "kept"), ("gone", "gone"), ("tool.sh", "#!/bin/sh\n")]:
            (self.source / name).write_text(text)
        (self.source / "folder").mkdir()
        (self.source / "folder/inside").write_text("inside")
        self.commit()
        (self.source / "kept").write_text("edited")
        (self.source / "gone").unlink()
        (self.source / "new file").write_text("new")
        (self.source / "-dashed").write_text("dashed")
        (self.source / "ignored").write_text("secret")
        (self.source / "tool.sh").chmod(0o700)
        (self.source / "link").symlink_to("kept")

    def commit(self):
        for command in (["add", "-A"], ["-c", "user.name=test", "-c", "user.email=test@invalid",
                                        "commit", "-q", "-m", "state"]):
            subprocess.run(["git", "-C", str(self.source), *command], env=self.env, check=True)

    def import_tree(self, name="live", code=0):
        return self.call("prepare", "--source", self.source, "--working-tree", "--name", name, code=code)

    def test_working_tree_setup_and_replay_in_the_sandbox(self):
        base = self.call("prepare", "--source", "source", "--working-tree", "--name", "live",
                         "--sandbox", "--", "sh", "-ec",
                         'test ! -e "$1" && test ! -e ignored && cp kept snapshot', "sh", self.source)
        self.assertEqual(base["source_mode"], "git_working_tree")
        self.assertEqual((Path(base["workspace_path"]) / "snapshot").read_text(), "edited")
        self.call("fork", "live", "--name", "trial")
        run = self.call("exec", "trial", "--sandbox", "--", "cat", "snapshot")["run"]
        (self.source / "kept").write_text("different")
        replay = self.call("replay", run["run_id"], "--name", "again")
        self.assertEqual(replay["replay_status"], "reproduced_success")
        self.assertEqual(replay["source_mode"], "git_working_tree")
        self.assertEqual(replay["archive_sha256"], base["archive_sha256"])
        self.assertEqual(replay["run"]["policy"]["sandbox"], "offline")
        self.assertEqual(Path(replay["run"]["stdout_path"]).read_text(), "edited")

    def test_imports_the_current_files(self):
        result = self.import_tree()
        head = subprocess.check_output(["git", "-C", str(self.source), "rev-parse", "HEAD"], env=self.env, text=True)
        self.assertEqual((result["source_mode"], result["revision"]), ("git_working_tree", head.strip()))
        self.assertEqual(result["source_limits"], ["ignored files excluded", "no submodule contents"])
        branch = self.call("fork", "live", "--name", "work-tree")
        self.assertEqual(branch["source_mode"], "git_working_tree")
        workspace = Path(branch["workspace_path"])
        files = {"kept": "edited", "new file": "new", "-dashed": "dashed", "folder/inside": "inside"}
        self.assertEqual({name: (workspace / name).read_text() for name in files}, files)
        for name in ("gone", "ignored", ".git"):
            self.assertFalse((workspace / name).exists(), name)
        self.assertEqual(os.readlink(workspace / "link"), "kept")
        self.assertTrue(os.access(workspace / "tool.sh", os.X_OK))
        self.assertFalse(os.access(workspace / "kept", os.X_OK))
        self.assertEqual(self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name",
                                   "committed")["source_mode"], "git_archive")

    def test_the_archive_digest_depends_only_on_content(self):
        first = self.import_tree()["archive_sha256"]
        os.utime(self.source / "kept", (1, 1))
        (self.source / "kept").chmod(0o4600)
        self.assertEqual(self.import_tree("again")["archive_sha256"], first)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=test", "-c", "user.email=test@invalid",
                        "commit", "-q", "--allow-empty", "-m", "empty"], env=self.env, check=True)
        later = self.import_tree("later")
        self.assertEqual(later["archive_sha256"], first)
        self.assertEqual((Path(later["workspace_path"]) / "kept").stat().st_mode & 0o7777, 0o444)
        (self.source / "kept").write_text("changed")
        self.assertNotEqual(self.import_tree("changed")["archive_sha256"], first)

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.source), *args], env=self.env, check=True)

    def test_absent_sparse_entries_are_left_out(self):
        self.git("update-index", "--skip-worktree", "kept", "folder/inside")
        (self.source / "kept").unlink()
        shutil.rmtree(self.source / "folder")
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertFalse((workspace / "kept").exists())
        self.assertFalse((workspace / "folder").exists())
        self.assertTrue((workspace / "tool.sh").exists())

    def test_staging_does_not_change_the_digest(self):
        (self.source / "kept").unlink()
        (self.source / "kept").mkdir()
        (self.source / "kept/below").write_text("below")
        first = self.import_tree()["archive_sha256"]
        self.git("add", "-A")
        self.assertEqual(self.import_tree("staged")["archive_sha256"], first)

    def test_a_file_replaced_by_a_directory_without_visible_files_is_absent(self):
        for name, ignored in (("kept", None), ("tool.sh", "ignored")):
            with self.subTest(ignored=ignored):
                (self.source / name).unlink()
                (self.source / name).mkdir()
                if ignored:
                    (self.source / name / ignored).write_text("secret")
                first = self.import_tree(f"before-{name}")
                self.assertFalse((Path(first["workspace_path"]) / name).exists())
                self.git("add", "-A")
                staged = self.import_tree(f"after-{name}")
                self.assertEqual(staged["archive_sha256"], first["archive_sha256"])

    def test_replay_and_checkpoint_keep_the_source_mode(self):
        self.import_tree()
        self.call("fork", "live", "--name", "run")
        run = self.call("exec", "run", "--", "true")["run"]
        for result in (self.call("checkpoint", "run", "--name", "saved"),
                       self.call("replay", run["run_id"], "--name", "again")):
            self.assertEqual(result["source_mode"], "git_working_tree")

    def test_replay_rejects_a_changed_source_mode(self):
        self.import_tree()
        self.call("fork", "live", "--name", "run")
        run_id = self.call("exec", "run", "--", "true")["run"]["run_id"]
        record = self.home / "v1/inputs" / run_id / "record"
        data = json.loads(record.read_text())
        data["source_mode"] = "git_archive"
        record.write_text(json.dumps(data))
        error = self.call("replay", run_id, "--name", "again", code=1)["error"]
        self.assertEqual(error["code"], "input_unavailable")

    def test_global_excludes_apply(self):
        home = self.root / "user-home"
        home.mkdir()
        (home / "excludes").write_text("new file\n")
        (home / ".gitconfig").write_text(f"[core]\n\texcludesFile = {home}/excludes\n")
        self.env["HOME"] = str(home)
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertFalse((workspace / "new file").exists())
        self.assertTrue((workspace / "-dashed").exists())

    def test_files_behind_a_symlinked_directory_are_not_followed(self):
        (self.source / "folder").rename(self.source / "moved")
        (self.source / "folder").symlink_to("moved")
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertTrue((workspace / "folder").is_symlink())
        self.assertEqual((workspace / "moved/inside").read_text(), "inside")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "inside").write_text("private")
        (self.source / "folder").unlink()
        (self.source / "folder").symlink_to(outside)
        self.assertEqual(self.import_tree("escaped", code=1)["error"]["code"], "unsafe_path")

    def test_only_untracked_nested_repositories_stay_empty(self):
        for directory in ("nested", "folder"):
            subprocess.run(["git", "init", "-q", str(self.source / directory)], env=self.env, check=True)
        (self.source / "nested/file").write_text("nested")
        (self.source / "folder/later").write_text("untracked")
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertEqual(list((workspace / "nested").iterdir()), [])
        self.assertEqual(sorted(p.name for p in (workspace / "folder").iterdir()), ["inside", "later"])

    def shim_git(self, call, mutation):
        directory = self.root / "shim"
        directory.mkdir()
        shim = directory / "git"
        shim.write_text(
            "#!/bin/sh\n"
            f'PATH="{self.env["PATH"]}"\n'
            'case " $* " in *" ls-files "*) ;; *) exec git "$@";; esac\n'
            f'count=$(($(cat "{directory}/count" 2>/dev/null || echo 0) + 1))\n'
            f'echo "$count" > "{directory}/count"\n'
            'git "$@"\n'
            "status=$?\n"
            f'if [ "$count" = {call} ]; then {mutation}; fi\n'
            "exit $status\n")
        shim.chmod(0o755)
        self.env["PATH"] = f"{directory}:{self.env['PATH']}"

    def test_a_file_changed_during_the_import_fails_it(self):
        self.shim_git(4, f'echo later >> "{self.source}/kept"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")
        self.assertEqual(self.call("inspect", "live", code=1)["error"]["code"], "not_found")

    def test_a_directory_replaced_by_a_link_is_not_followed(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "inside").write_text("private")
        folder = self.source / "folder"
        self.shim_git(3, f'mv "{folder}" "{self.root}/moved" && ln -s "{outside}" "{folder}"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")
        self.assertEqual([p for p in self.home.rglob("inside") if p.is_file()], [])

    def test_a_file_removed_during_the_inventory_fails_the_import(self):
        self.shim_git(3, f'rm "{self.source}/kept"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")

    def test_a_present_sparse_entry_removed_during_the_import_fails_it(self):
        self.git("update-index", "--skip-worktree", "kept")
        self.shim_git(3, f'rm "{self.source}/kept"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")

    def test_a_nested_repository_replaced_between_the_passes_fails_the_import(self):
        nested = self.source / "nested"
        nested.mkdir()
        subprocess.run(["git", "init", "-q", nested], env=self.env, check=True)
        self.shim_git(4, f'mv "{nested}" "{self.root}/first" && git init -q "{nested}"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")

    def test_an_untracked_file_replaced_by_a_directory_fails_the_import(self):
        (self.source / "untracked").write_text("new\n")
        self.shim_git(3, f'rm "{self.source}/untracked" && mkdir "{self.source}/untracked"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")

    def test_a_nested_repository_mode_change_between_the_passes_fails_the_import(self):
        nested = self.source / "nested"
        nested.mkdir()
        subprocess.run(["git", "init", "-q", nested], env=self.env, check=True)
        nested.chmod(0o755)
        self.shim_git(4, f'chmod 700 "{nested}"')
        self.assertEqual(self.import_tree(code=1)["error"]["code"], "source_changed")

    def test_global_case_insensitive_excludes_are_honoured(self):
        home = self.root / "user"
        home.mkdir()
        (home / ".gitconfig").write_text(f"[core]\n\tignoreCase = true\n\texcludesFile = {home}/excludes\n")
        (home / "excludes").write_text("SECRET\n")
        (self.source / "secret").write_text("private")
        self.env["HOME"] = str(home)
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertFalse((workspace / "secret").exists())

    def test_hard_linked_files_are_rejected(self):
        outside = self.root / "outside"
        outside.write_text("shared")
        for name, source in (("inside", self.source / "kept"), ("outside", outside)):
            with self.subTest(name=name):
                os.link(source, self.source / "alias")
                self.assertEqual(self.import_tree(code=1)["error"]["code"], "unsafe_path")
                (self.source / "alias").unlink()

    def test_an_ignored_broken_link_in_place_of_a_directory_omits_its_files(self):
        shutil.rmtree(self.source / "folder")
        (self.source / ".git/info/exclude").write_text("/folder\n")
        for name, target in (("dangling", "nowhere"), ("loop", "folder")):
            with self.subTest(name=name):
                (self.source / "folder").symlink_to(target)
                workspace = Path(self.import_tree(name)["workspace_path"])
                self.assertFalse(os.path.lexists(workspace / "folder"))
                (self.source / "folder").unlink()

    def test_a_selected_global_configuration_is_honoured(self):
        (self.root / "excludes").write_text("secret\n")
        (self.root / "selected").write_text(f"[core]\n\texcludesFile = {self.root}/excludes\n")
        (self.source / "secret").write_text("private")
        self.env["GIT_CONFIG_GLOBAL"] = str(self.root / "selected")
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertFalse((workspace / "secret").exists())

    def test_a_file_replaced_by_a_nested_repository_matches_the_staged_gitlink(self):
        nested = self.source / "kept"
        nested.unlink()
        for command in (["init", "-q", str(nested)],
                        ["-C", str(nested), "-c", "user.name=test", "-c", "user.email=test@invalid",
                         "commit", "-q", "--allow-empty", "-m", "nested"]):
            subprocess.run(["git", *command], env=self.env, check=True)
        (nested / "private").write_text("private")
        first = self.import_tree("first")
        self.assertEqual(list((Path(first["workspace_path"]) / "kept").iterdir()), [])
        subprocess.run(["git", "-C", str(self.source), "add", "kept"], env=self.env, check=True)
        self.assertEqual(self.import_tree("second")["archive_sha256"], first["archive_sha256"])

    def test_the_default_global_ignore_file_is_honoured(self):
        config = self.root / "config"
        (config / "git").mkdir(parents=True)
        (config / "git/ignore").write_text("secret\n")
        (self.source / "secret").write_text("private")
        self.env["XDG_CONFIG_HOME"] = str(config)
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertFalse((workspace / "secret").exists())

    def test_listed_repository_metadata_is_not_copied(self):
        (self.source / "xgit").mkdir()
        (self.source / "xgit/config").write_text("listed\n")
        self.git("add", "xgit/config")
        index = self.source / ".git/index"
        content = index.read_bytes()[:-20].replace(b"xgit/config", b".git/config")
        index.write_bytes(content + hashlib.sha1(content).digest())
        self.assertIn(self.import_tree(code=1)["error"]["code"], ("unsafe_path", "tool"))
        self.assertEqual(self.call("inspect", "live", code=1)["error"]["code"], "not_found")

    def test_a_repository_without_commits_is_imported(self):
        shutil.rmtree(self.source / ".git")
        self.git("init", "-q")
        self.git("add", "kept")
        report = self.import_tree()
        self.assertEqual(report["revision"], "")
        self.assertEqual((Path(report["workspace_path"]) / "kept").read_bytes(), (self.source / "kept").read_bytes())

    def test_a_directory_replaced_by_a_file_is_imported_as_a_file(self):
        shutil.rmtree(self.source / "folder")
        (self.source / "folder").write_text("now a file\n")
        workspace = Path(self.import_tree()["workspace_path"])
        self.assertEqual((workspace / "folder").read_text(), "now a file\n")

    def test_repository_configuration_cannot_run_programs(self):
        hook = self.root / "hook"
        hook.write_text(f'#!/bin/sh\ntouch "{self.root}/ran"\n')
        hook.chmod(0o755)
        subprocess.run(["git", "-C", str(self.source), "config", "core.fsmonitor", str(hook)], env=self.env, check=True)
        self.import_tree()
        self.assertFalse((self.root / "ran").exists())

    def test_state_without_a_source_mode_reads_as_an_archive(self):
        self.call("prepare", "--source", self.source, "--rev", "HEAD", "--name", "committed")
        self.call("fork", "committed", "--name", "old")
        run = self.call("exec", "old", "--", "true")["run"]
        record = self.home / "v1/inputs" / run["run_id"] / "record"
        data = json.loads(record.read_text())
        del data["source_mode"]
        record.write_text(json.dumps(data))
        self.assertEqual(self.call("replay", run["run_id"], "--name", "again")["source_mode"], "git_archive")

    def test_exactly_one_source_selection_is_required(self):
        prepare = ["prepare", "--source", self.source, "--name", "bad"]
        for flags in [(), ("--rev", "HEAD", "--working-tree"), ("--working-tree", "--working-tree")]:
            with self.subTest(flags=flags):
                self.assertEqual(self.call(*prepare, *flags, code=2)["error"]["code"], "usage")
        self.call("exec", "bad", "--working-tree", "--", "true", code=2)


class Admission(ClientCase):
    def setUp(self):
        super().setUp()
        self.state = self.home / "v1"
        self.table = self.state / "limits"

    @staticmethod
    def allocation(root):
        return sum(max((s.st_size + 4095) // 4096 * 4096, s.st_blocks * 512)
                   for s in (f.lstat() for f in [root, *root.rglob("*")]))

    def fill_to_boundary(self, data):
        payload = data / "workspace/payload"
        payload.touch()
        size = self.allocation(data)
        target = ((size >> 20) + 3) << 20
        payload.write_bytes(bytes(target - 32768 - size))
        self.assertEqual(self.allocation(data), target - 32768)
        return (target >> 20) + 1

    def test_strict_atomic_policy_and_recovery(self):
        off = self.counters(0, 0, 0, 0)
        self.assertIsNone(off["policy"])
        self.assertIsNone(off["available_width"])
        self.assertFalse(off["enabled"])
        self.assertFalse(self.table.exists())
        args = self.limit_args()
        original = self.call(*args)
        self.assertEqual(original["policy"], {
            "workers": 4, "cpu": 8, "memory_mib": 4096, "disk_mib": 2048,
            "job_cpu": 1, "job_memory_mib": 128, "job_disk_mib": 32,
        })
        self.assertEqual(original["available_width"], 4)
        self.assertEqual(self.table.stat().st_mode & 0o777, 0o600)
        before = self.table.read_bytes()
        for invalid in [
            ["limits", "--set"], ["limits", "--clear", "--set"], ["limits", "--workers", "1"],
            ["limits", "--", "true"], ["limits", "--json"], args[:-1], args[:-2],
            [*args, "--cpu", "3"], [*args, "--bogus", "3"], [*args[:-2], "--job-cpu", "1"],
            self.limit_args(workers=257), self.limit_args(cpu=65537), self.limit_args(memory=2**30 + 1),
            self.limit_args(disk=2**64), self.limit_args(job_memory=4097), self.limit_args(job_disk=2049),
            self.limit_args(job_cpu=9), self.limit_args(job_cpu=0), self.limit_args(workers=0),
            *[self.limit_args(job_disk=v) for v in ("-1", "+1", "01", " 1", "1.5", "1e2", "0x10", "0", "")],
        ]:
            with self.subTest(invalid=invalid):
                self.assertEqual(self.call(*invalid, code=2)["error"]["code"], "usage")
                self.assertEqual(self.table.read_bytes(), before)
        with self.table.open("rb") as old:
            updated = self.call(*self.limit_args(job_cpu=3))
            self.assertEqual(updated["available_width"], 2)
            self.assertEqual(old.read(), before)
            self.assertNotEqual(os.fstat(old.fileno()).st_ino, self.table.stat().st_ino)
        pending = self.state / ".limits.next"
        pending.write_bytes(b"partial")
        self.assertEqual(self.call("limits")["policy"], updated["policy"])
        self.call(*args)
        self.assertFalse(pending.exists())
        for damaged in (b"", before[:-1], before + b"0", before.replace(b'"workers":4', b'"workers":8'),
                        b"\xff" + before[1:]):
            self.table.write_bytes(damaged)
            for command in (["limits"], self.prepare):
                self.assertEqual(self.call(*command, code=1)["error"]["code"], "invalid_state")
            self.assertEqual(self.call("list")["objects"], [])
            self.assertEqual(self.call(*args)["policy"], original["policy"])
        target = self.root / "private"
        target.write_text("unchanged")
        self.table.unlink()
        self.table.symlink_to(target)
        self.assertEqual(self.call("limits", code=1)["error"]["code"], "invalid_state")
        self.assertFalse(self.call("limits", "--clear")["enabled"])
        self.assertEqual(target.read_text(), "unchanged")
        self.table.symlink_to(self.root / "missing")
        self.assertEqual(self.call(*self.prepare, code=1)["error"]["code"], "invalid_state")
        self.call(*args)
        self.table.chmod(0)
        self.assertEqual(self.call(*self.prepare, code=1)["error"]["code"], "invalid_state")
        self.assertFalse(self.call("limits", "--clear")["enabled"])
        self.call(*self.prepare)

    def test_denial_per_resource_and_live_counters(self):
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "active")
        for key, budget in (("workers", 1), ("cpu", 3), ("memory", 255), ("disk", 63)):
            with self.subTest(key=key):
                args = self.limit_args(job_cpu=2, **{key: budget})
                self.assertEqual(self.call(*args)["available_width"], 1)
                gate = self.root / key
                p = self.start("--json", "exec", "active", "--", sys.executable, "-c", WRITER, gate)
                self.wait_for(gate.with_suffix(".ready"), p)
                try:
                    self.assertEqual(self.counters(1, 2, 128)["available_width"], 0)
                    for op in [args, ["limits", "--clear"]]:
                        self.assertEqual(self.call(*op, code=1)["error"]["code"], "busy")
                    self.assertEqual(self.call("inspect", "base")["kind"], "base")
                    self.assertEqual(len(self.call("list")["objects"]), 2)
                    names = set(self.state.rglob("*"))
                    for i in range(3):
                        message = self.limited(*self.prepare[:-1], f"attempt{i}")
                        self.assertIn(key.rstrip("s"), message.lower())
                    self.assertEqual(set(self.state.rglob("*")), names)
                finally:
                    gate.touch()
                    self.result(p)
                self.counters(0, 0, 0, 0)
        self.call("fork", "base", "--name", "available")

    def test_concurrent_cap_and_surviving_foreground(self):
        self.adopt_orphans()
        self.call(*self.prepare)
        for name in ("left", "right", "spare"):
            self.call("fork", "base", "--name", name)
        gate = self.root / "left"
        left = self.start("--json", "exec", "left", "--", sys.executable, "-c", WRITER, gate)
        self.wait_for(gate.with_suffix(".ready"), left)
        self.assertEqual(self.call(*self.limit_args(), code=1)["error"]["code"], "busy")
        gate.touch()
        run = self.result(left)["run"]["run_id"]
        self.call(*self.limit_args(workers=2))
        processes = []
        for name in ("left", "right"):
            gate = self.root / f"{name}-hold"
            proc = self.start("--json", "exec", name, "--", sys.executable, "-c", WRITER, gate)
            self.wait_for(gate.with_suffix(".ready"), proc)
            processes.append(proc)
        left, right = processes
        supervisor, monitor = self.child(left.pid, CLI, b"__supervise")
        _, writer = self.child(supervisor, sys.executable)
        self.kill_owners(left, monitor)
        self.assertEqual(self.counters(2, 2, 256)["available_width"], 0)
        commands = [self.prepare, ["exec", "spare", "--", "true"], ["fork", "base", "--name", "trial"],
                    ["checkpoint", "spare", "--name", "saved"], ["replay", run, "--name", "retry"]]
        for args in commands:
            self.limited(*args)
        clients = [self.start("--json", *self.prepare[:-1], f"wave{i}") for i in range(8)]
        for proc in clients:
            self.assertIn(self.result(proc, 1)["error"]["code"], ("busy", "resource_limit"))
        self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
        self.call("drop", "spare")
        self.assertEqual(self.call("gc", "--collect", code=1)["error"]["code"], "busy")
        signal.pidfd_send_signal(self.pidfd(right.pid), signal.SIGKILL)
        right.communicate(timeout=3)
        deadline = time.monotonic() + 3
        while self.call("limits")["active_slots"] != 1:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        self.call("fork", "base", "--name", "trial")
        self.assertFalse(self.exited(writer))
        self.counters(1, 1, 128)
        (self.root / "left-hold").touch()
        self.assertTrue(self.exited(writer, 3000))
        self.counters(0, 0, 0, 0)
        self.assertEqual(self.call("inspect", "left")["run"]["result"], "interrupted")
        self.call("limits", "--clear")

    def test_fork_copy_inherits_slot_after_cli_death(self):
        self.adopt_orphans()
        self.call(*self.prepare)
        seed = self.call("fork", "base", "--name", "seed")
        self.fill_to_boundary(Path(seed["workspace_path"]).parent)
        saved = self.call("checkpoint", "seed", "--name", "saved")
        data = Path(saved["workspace_path"]).parent
        charge = (self.allocation(data) + 65536 + (1 << 20) - 1) >> 20
        self.call(*self.limit_args(workers=1, job_disk=1))
        tools = self.root / "tools"
        tools.mkdir()
        wrapper = tools / "cp"
        wrapper.write_text(f"#!{sys.executable}\nimport os, sys, time\n"
                           "open('copy-ready', 'w').close()\n"
                           "while not os.path.exists('release-copy'): time.sleep(0.01)\n"
                           f"os.execv({shutil.which('cp')!r}, sys.argv)\n")
        wrapper.chmod(0o700)
        self.env["PATH"] = f'{tools}:{self.env["PATH"]}'
        proc = self.start("--json", "fork", "saved", "--name", "trial", "--copy", "full")
        self.wait_for(self.root / "copy-ready", proc)
        _, copy = self.child(proc.pid, sys.executable)
        try:
            signal.pidfd_send_signal(self.pidfd(proc.pid), signal.SIGKILL)
            proc.communicate(timeout=3)
            self.counters(1, 1, 128, charge)
            self.limited(*self.prepare[:-1], "other")
            self.assertTrue((self.state / "pending/trial").exists())
            self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
        finally:
            (self.root / "release-copy").touch()
        self.assertTrue(self.exited(copy, 3000))
        self.counters(0, 0, 0, 0)
        self.call("fork", "saved", "--name", "trial")
        self.assertFalse((self.state / "pending/trial").exists())

    def test_measured_copies_retention_and_over_budget_cleanup(self):
        self.call(*self.prepare)
        trial = self.call("fork", "base", "--name", "trial")
        workspace = Path(trial["workspace_path"])
        with (workspace / "sparse").open("wb") as stream:
            stream.truncate(12 << 20)
        self.call(*self.limit_args(job_disk=1))
        run = self.call("exec", "trial", "--", "true")["run"]["run_id"]
        self.call("checkpoint", "trial", "--name", "saved")
        cache = self.state / "work/cache/unused"
        cache.mkdir()
        with (cache / "payload").open("wb") as stream:
            stream.truncate(9 << 20)
        retained = self.call("limits")["observed_bytes"]
        self.assertGreaterEqual(retained, (12 * 3 + 9) << 20)
        self.assertEqual(retained, self.allocation(self.state))
        self.call(*self.limit_args(disk=(retained >> 20) + 8, job_disk=1))
        for args in (["retain", run, "--name", "held"], ["fork", "saved", "--name", "full", "--copy", "full"],
                     ["checkpoint", "trial", "--name", "next"], ["exec", "trial", "--", "touch", "ran"]):
            self.assertIn("disk", self.limited(*args))
        self.call(*self.limit_args(disk=(retained >> 20) + 20, job_disk=1))
        self.limited("replay", run, "--name", "again")
        self.call(*self.limit_args(disk=(retained >> 20) + 20, job_disk=10))
        self.limited("exec", "trial", "--", "touch", "ran")
        self.assertFalse((workspace / "ran").exists())
        self.assertEqual(self.call("inspect", "trial")["run_ids"], [run])
        self.assertEqual(self.call(*self.limit_args(disk=5, job_disk=1))["available_width"], 0)
        self.limited(*self.prepare[:-1], "blocked")
        self.call("drop", "trial")
        self.assertNotIn(run, self.call("gc", "--collect")["collected"])
        self.assertIn(run, self.call("gc", "--collect", "--expire", "saved")["collected"])
        self.assertTrue((cache / "payload").exists())
        self.assertEqual(self.call("limits")["available_width"], 0)
        self.call("limits", "--clear")
        self.call("fork", "base", "--name", "trial")

    def test_unmeasurable_and_contended_state(self):
        self.call(*self.limit_args())
        before = self.table.read_bytes()
        with self.table.open("r+b") as table:
            fcntl.flock(table, fcntl.LOCK_EX)
            for args in (self.prepare, ["limits"]):
                start = time.monotonic()
                self.assertEqual(self.call(*args, code=1)["error"]["code"], "busy")
                self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.table.read_bytes(), before)
        unknown = self.state / os.fsdecode(b"\xff")
        unknown.touch()
        self.limited("limits")
        self.limited(*self.prepare)
        self.limited(*self.limit_args(workers=1))
        self.assertEqual(self.table.read_bytes(), before)
        self.assertFalse((self.state / ".limits.next").exists())
        self.assertIsNone(self.call("limits", "--clear")["observed_bytes"])
        unknown.unlink()
        self.assertFalse(self.call("limits")["enabled"])

    def test_table_damage_during_handshake_fails_closed(self):
        self.call(*self.limit_args())
        with self.table.open("r+b") as table:
            fcntl.flock(table, fcntl.LOCK_EX)
            client = self.start("--json", *self.prepare)
            self.wait_for_table([client], 1)
            table.truncate(self.table.stat().st_size - 1)
        self.assertEqual(self.result(client, 1)["error"]["code"], "invalid_state")
        self.assertFalse(list((self.state / "pending").iterdir()))
        self.assertFalse(list((self.state / "objects").iterdir()))
        self.call(*self.limit_args())
        self.call(*self.prepare)

    def test_import_budget_and_repeated_slot_reuse(self):
        self.assertEqual(self.call(*self.limit_args(disk=2, job_disk=1))["available_width"], 1)
        marker = self.root / "started"
        self.limited(*self.prepare, "--", "touch", marker)
        self.assertFalse(marker.exists())
        self.assertFalse(list((self.state / "objects").iterdir()))
        self.assertFalse(list((self.state / "pending").iterdir()))
        self.call(*self.limit_args(disk=64, job_disk=1))
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        self.call("drop", "trial")
        before = self.table.stat()
        names = set(self.state.rglob("*"))
        for _ in range(5):
            self.call("fork", "base", "--name", "trial")
            self.call("drop", "trial")
            self.counters(0, 0, 0, 0)
        self.assertEqual(set(self.state.rglob("*")), names)
        self.assertEqual(self.table.stat().st_ino, before.st_ino)
        self.assertEqual(self.table.stat().st_size, before.st_size)

    def prefix_source(self, files):
        def git(*args, data=b""):
            return subprocess.check_output(["git", "-C", self.source, *args], input=data).decode().strip()

        def tree(*entries):
            return git("mktree", data=("\n".join(entries) + "\n").encode())

        prefix = self.source / "packages" / "sample λ"
        prefix.mkdir(parents=True)
        entries = []
        for name, mode, data in files:
            blob = git("hash-object", "-w", "--stdin", data=data)
            entries.append(f"{mode} blob {blob}\t{name}")
        selected = tree(*entries, f"160000 commit {self.revision}\tmodule")
        sibling = git("hash-object", "-w", "--stdin", data=bytes(2 << 20))
        packages = tree(f"040000 tree {selected}\t{prefix.name}", f"100644 blob {sibling}\tother")
        root = tree(f"040000 tree {packages}\tpackages")
        revision = git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                       "commit-tree", root, "-m", "Archive input")
        return prefix, revision

    def assert_import_unpublished(self):
        for directory in ("objects", "names", "pending"):
            self.assertFalse(list((self.state / directory).iterdir()), directory)
        self.counters(0, 0, 0, 0)

    def test_import_budget_follows_archive_prefix(self):
        attributes = b"ignored export-ignore\nrevision export-subst\n"
        prefix, revision = self.prefix_source([
            (".gitattributes", "100644", attributes),
            ("ignored", "100644", bytes(512 << 10)),
            ("revision", "100644", b"$Format:%H$\n"),
            ("link", "120000", b"revision"),
            ("binary", "100755", b"\x00\xff\n"),
        ])
        (prefix / "revision").write_text("uncommitted")
        args = ["--rev", revision[:16], "--name", "base"]
        self.call(*self.limit_args(disk=2, job_disk=1))
        self.assertIn("disk", self.limited("prepare", "--source", prefix, *args))
        self.assert_import_unpublished()
        self.call(*self.limit_args(disk=3, job_disk=1))
        self.assertIn("disk", self.limited("prepare", "--source", self.source, *args))
        self.assert_import_unpublished()
        base = self.call("prepare", "--source", prefix, *args)
        self.counters(0, 0, 0, 0)
        archive = subprocess.check_output(["git", "-C", prefix, "archive", "--format=tar", revision])
        self.assertEqual(base["revision"], revision)
        self.assertEqual(base["archive_sha256"], hashlib.sha256(archive).hexdigest())
        work = Path(base["workspace_path"])
        self.assertEqual({p.name for p in work.iterdir()}, {".gitattributes", "revision", "link", "binary", "module"})
        self.assertEqual((work / ".gitattributes").read_bytes(), attributes)
        self.assertEqual((work / "revision").read_bytes(), f"{revision}\n".encode())
        self.assertEqual(os.readlink(work / "link"), "revision")
        self.assertEqual((work / "binary").read_bytes(), b"\x00\xff\n")
        self.assertTrue((work / "binary").stat().st_mode & 0o100)
        self.assertFalse(list((work / "module").iterdir()))

    def test_prefix_absent_at_revision_exports_empty_archive(self):
        prefix = self.source / "fixtures/absent λ"
        prefix.mkdir()
        (prefix / "untracked").touch()
        self.call(*self.limit_args(disk=2, job_disk=1))
        base = self.call("prepare", "--source", prefix, "--rev", "HEAD", "--name", "base")
        archive = subprocess.check_output(["git", "-C", prefix, "archive", "--format=tar", self.revision])
        self.assertEqual(base["revision"], self.revision)
        self.assertEqual(base["archive_sha256"], hashlib.sha256(archive).hexdigest())
        self.assertFalse(list(Path(base["workspace_path"]).iterdir()))
        self.counters(0, 0, 0, 0)

    def test_prefix_rejects_link_to_parent(self):
        prefix, revision = self.prefix_source([("outside", "120000", b"..")])
        self.call(*self.limit_args(disk=3, job_disk=1))
        result = self.call("prepare", "--source", prefix, "--rev", revision, "--name", "base", code=1)
        self.assertEqual(result["error"]["code"], "unsafe_path")
        self.assert_import_unpublished()

    def test_prefix_replans_expanded_archive(self):
        prefix, revision = self.prefix_source([
            (".gitattributes", "100644", b"expanded export-subst\n"),
            ("expanded", "100644", b"$Format:%H$\n" * 14000),
        ])
        args = ["prepare", "--source", prefix, "--rev", revision, "--name", "base"]
        self.call(*self.limit_args(disk=2, job_disk=1))
        self.assertIn("disk", self.limited(*args))
        self.assert_import_unpublished()
        self.call(*self.limit_args(disk=3, job_disk=1))
        work = Path(self.call(*args)["workspace_path"])
        self.assertEqual((work / "expanded").read_bytes(), f"{revision}\n".encode() * 14000)

    def test_damaged_live_slot_is_not_treated_as_free(self):
        self.call(*self.limit_args(workers=2))
        empty = self.table.read_bytes()
        gate = self.root / "hold"
        proc = self.start("--json", *self.prepare, "--", sys.executable, "-c", WRITER, gate)
        self.wait_for(gate.with_suffix(".ready"), proc)
        try:
            self.counters(1, 1, 128, 32)
            live = self.table.read_bytes()
            offset = next(i for i, b in enumerate(live) if b != empty[i])
            with self.table.open("r+b") as table:
                table.seek(offset)
                table.write(bytes([live[offset] ^ 1]))
            for operation in (["limits"], [*self.prepare[:-1], "peer"]):
                self.assertEqual(self.call(*operation, code=1)["error"]["code"], "invalid_state")
            self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
        finally:
            gate.touch()
            self.result(proc)
        self.counters(0, 0, 0, 0)
        self.call("fork", "base", "--name", "peer")

    def test_paired_clients_use_both_slots_without_retries(self):
        self.call(*self.limit_args(workers=2, cpu=2, memory=1024, disk=2048, job_memory=384, job_disk=256))
        for wave in range(3):
            bases = [f"base{wave}{side}" for side in "ab"]
            branches = [f"trial{wave}{side}" for side in "ab"]
            captures = 0
            for op, names in (("prepare", bases), ("exec", branches)):
                if op == "prepare":
                    commands = [[*self.prepare[:-1], name] for name in names]
                else:
                    forks = self.synchronized(*[["fork", base, "--name", name]
                                                for base, name in zip(bases, branches)])
                    for proc, name in zip(forks, names):
                        data = Path(self.result(proc)["workspace_path"]).parent
                        captures += self.fill_to_boundary(data)
                        self.assertLess((self.state / "names" / name).stat().st_size, 32768)
                    commands = [["exec", name] for name in names]
                gates = [self.root / name for name in names]
                clients = self.synchronized(*[[*cmd, "--", sys.executable, "-c", WRITER, gate]
                                              for cmd, gate in zip(commands, gates)])
                try:
                    for proc, gate in zip(clients, gates):
                        self.wait_for(gate.with_suffix(".ready"), proc)
                    live = self.counters(2, 2, 768, 512 + captures)
                    self.assertEqual(live["observed_bytes"], self.allocation(self.state))
                    self.assertEqual(live["available_width"], 0)
                    start = time.monotonic()
                    self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
                    self.assertLess(time.monotonic() - start, 0.5)
                finally:
                    for gate in gates:
                        gate.touch()
                for proc in clients:
                    result = self.result(proc)
                    self.assertEqual(result["operation"], op)
                    self.assertEqual(len(result["runs"]), 1)
                    self.assertEqual(Path(result["run"]["stdout_path"]).read_text(), "begin\nfinished\n")
                self.assertEqual(self.counters(0, 0, 0, 0)["available_width"], 2)

    def test_simultaneous_launches_never_exceed_width(self):
        self.adopt_orphans()
        self.call(*self.prepare)
        for i in range(8):
            self.call("fork", "base", "--name", f"trial{i}")
        self.call(*self.limit_args(workers=2))
        gates = [self.root / f"hold{i}" for i in range(8)]
        clients = self.synchronized(*[["exec", f"trial{i}", "--", sys.executable, "-c", WRITER, gate]
                                      for i, gate in enumerate(gates)])
        deadline = time.monotonic() + 8
        try:
            for proc, gate in zip(clients, gates):
                while not gate.with_suffix(".ready").exists() and proc.poll() is None:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.01)
                if proc.poll() is not None:
                    self.assertEqual(self.result(proc, 1)["error"]["code"], "resource_limit")
            self.assertEqual(len(list(self.root.glob("hold*.ready"))), 2)
            self.assertEqual(self.call("limits")["active_slots"], 2)
        finally:
            for gate in gates:
                gate.touch()
        for proc, gate in zip(clients, gates):
            if gate.with_suffix(".ready").exists():
                self.result(proc)
        self.counters(0, 0, 0, 0)


class Sharing(ClientCase):
    FAILED_BUILD = re.compile(r"\Asangulum-engine: preparation failed, its logs are removed\n(.*\n)*.*(error|rejected).*\n")

    def recipe(self, name, policy="artifact", *options):
        return [*self.prepare[:-1], name, "--recipe", "blood-v1", "--package", "fixtures/hello",
                "--reuse", policy, *options]

    def test_builds_are_shared_in_the_default_state(self):
        user = self.root / "user"
        user.mkdir()
        self.use_default_state(HOME=user)
        works = [self.call(*self.recipe(name))["work"] for name in ("first", "second")]
        self.assertEqual([work["status"] for work in works], ["built", "hit"])
        self.assertTrue((user / ".local/state/sangulum-engine/v1/work/cache" / works[0]["key"]).is_dir())

    def test_a_build_worker_uses_the_state_of_its_client(self):
        state = self.root / "state"
        state.mkdir()
        self.use_default_state(XDG_STATE_HOME="/proc/self/fd/0")
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, directory)
        for name, status in (("first", "built"), ("second", "hit")):
            process = subprocess.run([CLI, "--json", *self.recipe(name)], stdin=directory, env=self.env, cwd=self.root,
                                     text=True, capture_output=True, timeout=30)
            self.assertEqual(json.loads(process.stdout)["work"]["status"], status, process.stderr)
        self.assertTrue((state / "sangulum-engine/v1/names/second").is_file())

    def subscription(self, process):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            for fd in Path(f"/proc/{process.pid}/fd").glob("*"):
                path = fd.resolve()
                if path.name == ".readers.lock":
                    return path.parent
            if process.poll() is not None:
                self.fail(process.communicate())
            time.sleep(0.005)
        self.fail("no active subscription")

    def active_compiler(self, process):
        job = self.subscription(process)
        self.wait_for(job / "out", process)
        worker, monitor = self.child(process.pid, CLI, b"__build", job.name.encode())
        _, compiler = self.child(worker, shutil.which("blood"), b"--frozen", b"build")
        return job, monitor, compiler

    @contextlib.contextmanager
    def surviving_compiler(self, monitor, compiler):
        self.assertTrue(self.exited(monitor, 3000))
        signal.pidfd_send_signal(compiler, signal.SIGSTOP)
        try:
            yield
            self.assertFalse(self.exited(compiler))
        finally:
            signal.pidfd_send_signal(compiler, signal.SIGCONT)
        self.assertTrue(self.exited(compiler, 15000))

    def test_admission_follows_compiler_and_subscribers(self):
        self.adopt_orphans()
        self.call(*self.limit_args(cpu=6, job_cpu=2))
        self.assertIn("CPU", self.limited(*self.recipe("large", "artifact", "--jobs", "7")))
        first = self.start("--json", *self.recipe("first", "coalesce", "--jobs", "3"))
        job, monitor, compiler = self.active_compiler(first)
        second = self.start("--json", *self.recipe("second", "coalesce", "--jobs", "3"))
        self.assertEqual(self.subscription(second), job)
        self.assertEqual(self.counters(2, 6, 256, 66)["available_width"], 0)
        self.assertIn("CPU", self.limited(*self.prepare))
        self.stop(first)
        self.counters(2, 6, 256, 66)
        signal.pidfd_send_signal(monitor, signal.SIGKILL)
        with self.surviving_compiler(monitor, compiler):
            self.assertEqual(self.result(second, 1)["error"]["code"], "worker_lost")
            self.assertEqual(self.counters(1, 3, 128, 33)["available_width"], 1)
            self.limited(*self.recipe("other", "observe", "--jobs", "4"))
            self.assertEqual(self.call("limits", "--clear", code=1)["error"]["code"], "busy")
            self.assertEqual(self.call("gc", "--collect", code=1)["error"]["code"], "busy")
        self.assertIn(job.name, self.idle_gc("--collect")["collected"])
        self.counters(0, 0, 0, 0)
        built = self.call(*self.recipe("first", "artifact", "--jobs", "3"))
        self.assertTrue(built["work"]["executed"])
        hit = self.call(*self.recipe("second", "artifact", "--jobs", "3"))
        self.assertEqual(hit["work"]["status"], "hit")
        self.assertEqual(hit["work"]["artifact_sha256"], built["work"]["artifact_sha256"])
        self.counters(0, 0, 0, 0)

    def test_admitted_shared_build_and_contended_delivery(self):
        self.call(*self.limit_args(workers=2, cpu=2, memory=1024, disk=2048, job_memory=384, job_disk=256))
        for policy in ("coalesce", "artifact"):
            clients = self.synchronized(self.recipe(f"{policy}-a", policy), self.recipe(f"{policy}-b", policy))
            job = self.subscription(clients[0])
            self.assertEqual(self.subscription(clients[1]), job)
            self.counters(2, 2, 768, 514)
            with (self.home / "v1/limits").open("r+b") as table:
                fcntl.flock(table, fcntl.LOCK_EX)
                self.wait_for(job / "result", clients[0])
                self.wait_for_table(clients, 2)
            results = [self.result(p) for p in clients]
            self.assertEqual({r["work"]["job_id"] for r in results}, {job.name})
            self.assertEqual({r["work"]["status"] for r in results}, {"built", "joined"})
            self.assertEqual(sum(r["work"]["executed"] for r in results), 1)
            self.assertEqual(sum(len(r["runs"]) for r in results), 1)
            self.assertFalse(job.exists())
        hits = self.synchronized(self.recipe("hit-a"), self.recipe("hit-b"))
        for proc in hits:
            hit = self.result(proc)
            self.assertEqual(hit["work"]["status"], "hit")
            self.assertFalse(hit["work"]["executed"])
            self.assertEqual(hit["work"]["artifact_sha256"], results[0]["work"]["artifact_sha256"])
        self.counters(0, 0, 0, 0)

    def test_observe_only_and_undeclared_commands(self):
        original = self.call(*self.prepare, "--reuse", "observe")["work"]
        duplicate = self.call(*self.prepare[:-1], "duplicate", "--reuse", "observe")["work"]
        self.assertEqual(duplicate["duplicate_count"], 1)
        self.assertGreater(original["import_ns"], 0)
        self.assertEqual(duplicate["potential_saved_ns"], original["import_ns"])
        marker = self.root / "count"
        for i, policy in enumerate(["observe", "observe", "artifact"]):
            name = f"branch{i}"
            self.call("fork", "base", "--name", name)
            result = self.call("exec", name, "--reuse", policy, "--", "sh", "-ec",
                               'echo ran >> "$1"', "test", marker)
            work = result["work"]
            self.assertEqual(work["duplicate_count"], i)
            self.assertTrue(work["executed"])
            self.assertEqual(work["command_ns"], result["run"]["duration_ns"])
            if i:
                self.assertGreater(work["potential_saved_ns"], 0)
        self.assertEqual(work["reason"], "undeclared_inputs")
        self.assertEqual(marker.read_text().splitlines(), ["ran"] * 3)
        self.call("replay", result["run"]["run_id"], "--name", "again")
        self.assertEqual(len(marker.read_text().splitlines()), 4)
        self.call(*self.recipe("ambiguous"), "--", "true", code=2)
        self.call(*self.recipe("bad", "artifact", "--jobs", "0"), code=2)
        self.call(*self.recipe("bad", "artifact", "--profile", "unknown"), code=2)
        self.call(*self.prepare, "--recipe", "blood-v1", "--package", "../outside", code=2)

    def test_every_client_of_a_shared_build_sees_why_it_failed(self):
        source = self.source / "fixtures/hello/src/main.blood"
        source.write_text(source.read_text() + "\nfn broken( {\n")
        subprocess.run(["git", "-C", self.source, "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-qam", "break the build"], check=True)
        first = self.start("--json", *self.recipe("first", "coalesce"))
        job, _, compiler = self.active_compiler(first)
        signal.pidfd_send_signal(compiler, signal.SIGSTOP)
        second = self.start("--json", *self.recipe("second", "coalesce"))
        self.assertEqual(self.subscription(second), job)
        signal.pidfd_send_signal(compiler, signal.SIGCONT)
        reports = [self.result(client, 1, self.FAILED_BUILD) for client in (first, second)]
        self.assertEqual(sorted(report["work"]["reason"] for report in reports), ["build_failed", "shared_build_failed"])
        self.assertEqual(sorted(report["run"] is None for report in reports), [False, True])

    def test_shared_setup_survives_first_subscriber(self):
        first = self.start("--json", *self.recipe("first", "coalesce"))
        job = self.subscription(first)
        self.wait_for(job / "started", first)
        clients = [self.start("--json", *self.recipe(name, "coalesce")) for name in ["second", "third"]]
        for client in clients:
            self.assertEqual(self.subscription(client), job)
        self.assertEqual(list(job.parent.iterdir()), [job])
        first.kill()
        first.communicate(timeout=3)
        self.assertEqual(self.call("gc", "--collect", code=1)["error"]["code"], "busy")
        results = [self.result(client) for client in clients]
        self.assertEqual({r["work"]["job_id"] for r in results}, {job.name})
        self.assertEqual({r["work"]["status"] for r in results}, {"built", "joined"})
        self.assertEqual(sum(r["work"]["executed"] for r in results), 1)
        self.assertEqual(sum(len(r["runs"]) for r in results), 1)
        self.assertFalse(job.exists())
        self.call("inspect", "first", code=1)
        branches = [self.call("fork", r["name"], "--name", f"trial{i}") for i, r in enumerate(results)]
        programs = [Path(r["env"]["SANGULUM_OUTPUT_DIR"]) / "program" for r in branches]
        self.assertEqual(subprocess.check_output([programs[1]]), b"hello from the base\n")
        programs[0].write_bytes(b"edited")
        self.assertEqual(subprocess.check_output([programs[1]]), b"hello from the base\n")
        self.assertFalse(list((self.home / "v1/work/cache").iterdir()))
        job.mkdir()
        self.assertIn(job.name, self.call("gc", "--collect")["collected"])
        self.assertFalse(job.exists())
        self.assertEqual(self.call("inspect", "second")["work"]["job_id"], job.name)

    def test_worker_loss_holds_shared_key_and_blocks_collection(self):
        self.adopt_orphans()
        first = self.start("--json", *self.recipe("first"))
        job, monitor, compiler = self.active_compiler(first)
        work = job.parent.parent
        second = self.start("--json", *self.recipe("second"))
        self.assertEqual(self.subscription(second), job)
        active, = (work / "active").iterdir()
        self.assertEqual(active.read_text(), job.name)
        signal.pidfd_send_signal(monitor, signal.SIGKILL)
        with self.surviving_compiler(monitor, compiler):
            for proc in (first, second):
                result = self.result(proc, 1)
                self.assertEqual(result["error"]["code"], "worker_lost")
                self.assertNotIn("run", result)
            for args in [
                self.recipe("first"), self.recipe("retry", "coalesce"), self.recipe("check", "verify"),
                ["gc", "--collect"],
            ]:
                self.assertEqual(self.call(*args, code=1)["error"]["code"], "busy")
            self.call(*self.prepare[:-1], "peer", "--", "true")
            self.assertEqual(active.read_text(), job.name)
            self.assertEqual(list(job.parent.iterdir()), [job])
            self.assertFalse(list((work / "cache").iterdir()))
        self.assertTrue((job / "program").is_file())
        self.assertFalse((job / "result").exists())
        self.assertFalse((job / "charged").exists())
        retry = self.call(*self.recipe("first"))
        self.assertNotEqual(retry["work"]["job_id"], job.name)
        self.assertTrue(retry["work"]["executed"])
        self.assertEqual(len(retry["runs"]), 1)
        self.assertFalse(list(job.parent.iterdir()))
        self.assertFalse(list((work / "active").iterdir()))
        self.assertEqual(self.call("gc", "--dry-run")["candidates"], [])

    def test_verification_survives_loss_of_both_owners_without_reuse(self):
        self.adopt_orphans()
        proc = self.start("--json", *self.recipe("checking", "verify"))
        job, monitor, compiler = self.active_compiler(proc)
        self.assertEqual(self.call(*self.recipe("peer"), code=1)["error"]["code"], "busy")
        self.kill_owners(proc, monitor)
        with self.surviving_compiler(monitor, compiler):
            self.assertEqual(self.call(*self.recipe("checking"), code=1)["error"]["code"], "busy")
            self.assertEqual(self.call("gc", "--dry-run", code=1)["error"]["code"], "busy")
            self.assertEqual(list(job.parent.iterdir()), [job])
        self.assertFalse((job / "result").exists())
        self.assertIn(job.name, self.idle_gc("--collect")["collected"])
        self.assertFalse(list((job.parent.parent / "active").iterdir()))
        self.assertEqual(self.call("list")["objects"], [])

    def test_orphan_and_failed_build_recovery(self):
        self.adopt_orphans()
        process = self.start("--json", *self.recipe("retry"))
        job, monitor, compiler = self.active_compiler(process)
        signal.pidfd_send_signal(self.pidfd(process.pid), signal.SIGKILL)
        process.communicate(timeout=3)
        self.assertTrue(self.exited(compiler, 3000))
        self.assertTrue(self.exited(monitor, 3000))
        self.assertFalse((job / "result").exists())
        report = self.idle_gc("--collect")
        self.assertIn(job.name, report["collected"])
        self.assertFalse(job.exists())
        self.assertFalse(list((job.parent.parent / "active").iterdir()))
        attrs = self.source / ".git/info/attributes"
        attrs.write_text("fixtures/hello/src/main.blood export-ignore\n")
        failed = self.call(*self.recipe("retry"), code=1, stderr=self.FAILED_BUILD)
        self.assertEqual(failed["work"]["reason"], "build_failed")
        self.assertFalse(list((self.home / "v1/work/cache").iterdir()))
        self.call("inspect", "retry", code=1)
        attrs.unlink()
        rebuilt = self.call(*self.recipe("retry"))["work"]
        self.assertEqual(rebuilt["status"], "built")
        cache = self.home / "v1/work/cache"
        previous = cache / failed["work"]["key"]
        shutil.copytree(cache / rebuilt["key"], previous)
        record = json.loads((previous / "record").read_text())
        record["key"] = failed["work"]["key"]
        (previous / "record").write_text(json.dumps(record))
        attrs.write_text("fixtures/hello/src/main.blood export-ignore\n")
        check = self.call(*self.recipe("check", "verify"), code=1, stderr=self.FAILED_BUILD)
        self.assertEqual(check["work"]["reason"], "sample_failed")
        self.assertFalse(list(cache.iterdir()))

    def test_verified_hit_limits_and_invalidation(self):
        built = self.call(*self.recipe("cold"))
        work = built["work"]
        self.assertEqual(work["status"], "built")
        self.assertEqual(work["reason"], "key_absent")
        self.assertEqual(work["cache_bytes"], work["artifact_bytes"])
        cache = self.home / "v1/work/cache" / work["key"] / "program"
        self.assertFalse(cache.stat().st_mode & 0o222)
        hits = [self.start("--json", *self.recipe(f"hit{i}")) for i in range(3)]
        for client in hits:
            hit = self.result(client)
            self.assertEqual(hit["work"]["status"], "hit")
            self.assertFalse(hit["work"]["tests_run"])
            self.assertFalse(hit["work"]["executed"])
            self.assertIsNone(hit["run"])
            self.assertEqual(hit["work"]["command_ns"], 0)
            program = Path(hit["env"]["SANGULUM_OUTPUT_DIR"]) / "program"
            self.assertFalse(cache.samefile(program))
            self.assertEqual(hashlib.sha256(program.read_bytes()).hexdigest(), work["artifact_sha256"])
        self.env["SANGULUM_CACHE_BYTES"] = str(work["artifact_bytes"] + 1024)
        changed = self.call(*self.recipe("parallel", "artifact", "--jobs", "2"))["work"]
        self.assertNotEqual(changed["key"], work["key"])
        self.assertNotEqual(changed["environment_sha256"], work["environment_sha256"])
        self.assertEqual(changed["evicted_bytes"], work["artifact_bytes"])
        self.assertFalse(cache.exists())
        self.assertTrue((Path(built["env"]["SANGULUM_OUTPUT_DIR"]) / "program").exists())
        self.env["SANGULUM_CACHE_BYTES"] = "1"
        attrs = self.source / ".git/info/attributes"
        attrs.write_text("README.md export-ignore\n")
        altered = self.call(*self.recipe("altered"))["work"]
        self.assertNotEqual(altered["inputs_sha256"], work["inputs_sha256"])
        self.assertNotEqual(altered["key"], work["key"])
        self.assertEqual(altered["reason"], "byte_limit")
        self.assertEqual(altered["cache_bytes"], 0)
        self.assertFalse(list(cache.parent.parent.iterdir()))

    def test_corrupt_published_entry_disables_both_warm_keys(self):
        work = self.home / "v1/work"
        cache = work / "cache"
        first = self.call(*self.recipe("first"))
        other = self.call(*self.recipe("other", "artifact", "--jobs", "2"))
        a, b = first["work"]["key"], other["work"]["key"]
        self.assertNotEqual(a, b)
        for jobs, key in [("1", a), ("2", b)]:
            hit = self.call(*self.recipe("warm" + jobs, "artifact", "--jobs", jobs))["work"]
            self.assertEqual((hit["status"], hit["key"]), ("hit", key))
        backup = self.root / "published"
        shutil.copytree(cache / b, backup)
        program = cache / a / "program"
        program.chmod(0o700)
        program.write_bytes(b"")
        program.chmod(0o500)
        mismatch = self.call(*self.recipe("detect", "artifact", "--jobs", "2"))["work"]
        self.assertEqual((mismatch["status"], mismatch["reason"]), ("mismatch", "corrupt_artifact"))
        self.assertTrue(mismatch["executed"])
        self.assertEqual(mismatch["key"], b)
        self.assertEqual(mismatch["cache_bytes"], 0)
        self.assertEqual((work / "blood-v1.disabled").read_text(), a)
        self.assertFalse(list(cache.iterdir()))
        shutil.copytree(backup, cache / b)
        for jobs, key in [("2", b), ("1", a)]:
            fresh = self.call(*self.recipe("disabled" + jobs, "artifact", "--jobs", jobs))["work"]
            self.assertEqual((fresh["status"], fresh["reason"]), ("fresh", "recipe_disabled"))
            self.assertEqual(fresh["key"], key)
            self.assertTrue(fresh["executed"])
            self.assertFalse(list(cache.iterdir()))
        for result in (first, other):
            output = Path(result["env"]["SANGULUM_OUTPUT_DIR"]) / "program"
            self.assertEqual(hashlib.sha256(output.read_bytes()).hexdigest(), result["work"]["artifact_sha256"])

    INVALID_METADATA_CASES = ("missing_record", "record_link", "record_fifo", "metadata")

    def test_damaged_programs_cannot_be_evicted_as_misses(self):
        self.check_damaged_entries(("missing_program", "directory", "fifo", "digest"))

    def test_cache_aliases_cannot_be_evicted_as_misses(self):
        self.check_damaged_entries(("dangling", "link", "entry_link", "hardlink"))

    def test_damaged_records_cannot_be_evicted_as_misses(self):
        self.check_damaged_entries(self.INVALID_METADATA_CASES)

    def check_damaged_entries(self, damages):
        seed = self.call(*self.recipe("seed"))["work"]
        original = self.home / "v1/work/cache" / seed["key"]
        outside = self.root / "outside"
        shutil.copytree(original, outside)
        payload = (outside / "program").read_bytes()
        self.env["SANGULUM_CACHE_BYTES"] = "1"
        for damage in damages:
            with self.subTest(damage=damage):
                home = self.root / damage
                self.env["SANGULUM_HOME"] = str(home)
                self.call("list")
                work = home / "v1/work"
                entry = work / "cache" / seed["key"]
                if damage == "entry_link":
                    entry.symlink_to(outside, target_is_directory=True)
                else:
                    shutil.copytree(original, entry)
                    if damage in self.INVALID_METADATA_CASES:
                        path = entry / "record"
                    else:
                        path = entry / "program"
                    path.unlink()
                    if damage == "directory":
                        path.mkdir()
                    elif damage in ("fifo", "record_fifo"):
                        os.mkfifo(path)
                    elif damage == "dangling":
                        path.symlink_to(outside / "missing")
                    elif damage in ("link", "record_link"):
                        path.symlink_to(outside / path.name)
                    elif damage == "hardlink":
                        os.link(outside / "program", path)
                    elif damage == "metadata":
                        path.write_text("{")
                    elif damage == "digest":
                        path.write_bytes(bytes([payload[0] ^ 1]) + payload[1:])
                        path.chmod(0o500)
                result = self.call(*self.recipe("detect"))["work"]
                reason = "invalid_metadata" if damage in self.INVALID_METADATA_CASES else "corrupt_artifact"
                self.assertEqual((result["status"], result["reason"]), ("mismatch", reason))
                self.assertTrue(result["executed"])
                self.assertEqual(result["cache_bytes"], 0)
                self.assertTrue((work / "blood-v1.disabled").is_file())
                self.assertFalse(list((work / "cache").iterdir()))
                self.assertFalse((work / "incoming").exists())
                self.assertFalse((work / "discard").exists())
                self.assertEqual((outside / "program").read_bytes(), payload)
                self.assertEqual((outside / "program").stat().st_mode & 0o777, 0o500)
                self.assertEqual((outside / "program").stat().st_nlink, 1)
                self.assertEqual((outside / "record").read_bytes(), (original / "record").read_bytes())

    def test_abandoned_cache_staging_and_eviction_are_misses(self):
        first = self.call(*self.recipe("first"))["work"]
        work = self.home / "v1/work"
        cache = work / "cache"
        (cache / first["key"]).rename(work / "discard")
        (work / "discard/record").unlink()
        (work / "incoming").mkdir()
        (work / "incoming/program").touch()
        rebuilt = self.call(*self.recipe("again"))["work"]
        self.assertEqual((rebuilt["status"], rebuilt["reason"]), ("built", "key_absent"))
        self.assertEqual(rebuilt["key"], first["key"])
        self.assertTrue(rebuilt["executed"])
        for leaf in ("incoming", "discard", "blood-v1.disabled"):
            self.assertFalse((work / leaf).exists())
        (work / "incoming").symlink_to(cache, target_is_directory=True)
        (work / "discard").symlink_to(cache / first["key"], target_is_directory=True)
        self.assertEqual(self.call(*self.recipe("warm"))["work"]["status"], "hit")
        for leaf in ("incoming", "discard"):
            self.assertFalse((work / leaf).is_symlink())
        self.env["SANGULUM_CACHE_BYTES"] = "1"
        evicted = self.call(*self.recipe("limited"))["work"]
        self.assertEqual((evicted["status"], evicted["reason"]), ("built", "byte_limit"))
        self.assertEqual(evicted["evicted_bytes"], rebuilt["artifact_bytes"])
        self.assertFalse(list(cache.iterdir()))
        self.assertFalse((work / "blood-v1.disabled").exists())

    def test_optional_version_changes_the_covered_input(self):
        info = self.source / ".git/info"
        (info / "attributes").write_text("fixtures/hello/package.blood filter=versioned\n")
        subprocess.run(["git", "-C", self.source, "config", "--local", "filter.versioned.smudge",
                        "cat .git/info/package.blood"], check=True)
        manifest = (FIXTURE / "package.blood").read_text()

        def prepare(name, version):
            text = manifest.replace("toolchain:", f'version: "{version}"\n    toolchain:')
            (info / "package.blood").write_text(text)
            result = self.call(*self.recipe(name))
            self.assertEqual(result["revision"], self.revision)
            self.assertEqual((Path(result["workspace_path"]) / "fixtures/hello/package.blood").read_text(), text)
            return result["work"]

        first = prepare("first", "0.1.0")
        hit = prepare("hit", "0.1.0")
        changed = prepare("changed", "0.1.1")
        self.assertEqual([first["status"], hit["status"], changed["status"]], ["built", "hit", "built"])
        self.assertFalse(hit["executed"])
        self.assertEqual(hit["key"], first["key"])
        self.assertTrue(changed["executed"])
        self.assertNotEqual(changed["inputs_sha256"], first["inputs_sha256"])
        self.assertNotEqual(changed["key"], first["key"])

    def test_generated_inputs_profile_and_unknown_manifest(self):
        baseline = self.call(*self.recipe("original"))["work"]
        release = self.call(*self.recipe("optimized", "artifact", "--profile", "release"))["work"]
        self.assertNotEqual(release["argv"], baseline["argv"])
        self.assertNotEqual(release["key"], baseline["key"])
        self.assertEqual(release["inputs_sha256"], baseline["inputs_sha256"])
        self.assertTrue(release["executed"])
        attrs = self.source / ".git/info/attributes"
        attrs.write_text("fixtures/hello/src/main.blood filter=generated\n")
        filter_command = """python3 -c 'import sys; print(sys.stdin.read().replace("base", "tree"))'"""
        subprocess.run(["git", "-C", self.source, "config", "--local", "filter.generated.smudge", filter_command],
                       check=True)
        generated = self.call(*self.recipe("generated"))
        self.assertEqual(generated["revision"], self.revision)
        self.assertNotEqual(generated["work"]["inputs_sha256"], baseline["inputs_sha256"])
        self.assertNotEqual(generated["work"]["key"], baseline["key"])
        self.assertTrue(generated["work"]["executed"])
        program = Path(generated["env"]["SANGULUM_OUTPUT_DIR"]) / "program"
        self.assertEqual(subprocess.check_output([program]), b"hello from the tree\n")
        attrs.write_text("fixtures/hello/package.blood filter=generated\n")
        subprocess.run(["git", "-C", self.source, "config", "--local", "filter.generated.smudge",
                        """python3 -c 'import sys; print(sys.stdin.read(), "// extra manifest content")'"""],
                       check=True)
        unknown = self.call(*self.recipe("unknown"))["work"]
        self.assertEqual(unknown["status"], "fresh")
        self.assertEqual(unknown["reason"], "undeclared_inputs")
        self.assertFalse((self.home / "v1/work/cache" / unknown["key"]).exists())

    def test_interrupted_verification_cannot_restore_an_unchecked_hit(self):
        self.adopt_orphans()
        cold = self.call(*self.recipe("cold"))["work"]
        checking = self.start("--json", *self.recipe("checking", "verify"))
        job, monitor, compiler = self.active_compiler(checking)
        signal.pidfd_send_signal(self.pidfd(checking.pid), signal.SIGKILL)
        checking.communicate(timeout=3)
        self.assertTrue(self.exited(compiler, 3000))
        self.assertTrue(self.exited(monitor, 3000))
        self.assertFalse((job / "result").exists())
        retry = self.call(*self.recipe("retry"))["work"]
        self.assertEqual(retry["status"], "verified")
        self.assertTrue(retry["executed"])
        self.assertEqual(retry["expected_sha256"], cold["artifact_sha256"])
        self.assertEqual(self.call(*self.recipe("warm"))["work"]["status"], "hit")

    def test_sample_mismatch_quarantines_recipe(self):
        first = self.call(*self.recipe("cold"))["work"]
        for i in range(7):
            self.assertEqual(self.call(*self.recipe(f"warm{i}"))["work"]["status"], "hit")
        sampled = self.call(*self.recipe("sample"))["work"]
        self.assertEqual(sampled["status"], "verified")
        self.assertTrue(sampled["executed"])
        entry = self.home / "v1/work/cache" / first["key"]
        artifact = entry / "program"
        artifact.chmod(0o700)
        artifact.write_bytes(b"unexpected build")
        artifact.chmod(0o500)
        record = json.loads((entry / "record").read_text())
        record.update(bytes=artifact.stat().st_size, digest=hashlib.sha256(artifact.read_bytes()).hexdigest())
        (entry / "record").write_text(json.dumps(record))
        verified = self.call(*self.recipe("verify", "verify"))["work"]
        self.assertEqual(verified["status"], "mismatch")
        self.assertEqual(verified["reason"], "sample_mismatch")
        self.assertEqual(verified["artifact_sha256"], first["artifact_sha256"])
        self.assertFalse(entry.exists())
        disabled = self.call(*self.recipe("disabled", "artifact", "--jobs", "2"))["work"]
        self.assertEqual(disabled["status"], "fresh")
        self.assertEqual(disabled["reason"], "recipe_disabled")
        self.assertTrue(disabled["executed"])

    def test_pinned_directories_in_another_order_share_the_same_builds(self):
        pinned = self.env["SANGULUM_BLOOD_V1_PATH"].split(":")
        built = self.call(*self.recipe("shell"))["work"]
        self.assertEqual(built["status"], "built")
        self.env["SANGULUM_BLOOD_V1_PATH"] = ":".join(["/nix/store/other/bin", *reversed(pinned)])
        hit = self.call(*self.recipe("client"))["work"]
        self.assertEqual((hit["status"], hit["key"]), ("hit", built["key"]))
        for incomplete in (pinned[1:], pinned[:-1], []):
            self.env["SANGULUM_BLOOD_V1_PATH"] = ":".join(incomplete)
            fresh = self.call(*self.recipe(f"fresh{len(incomplete)}{pinned[0] in incomplete}"))["work"]
            self.assertEqual((fresh["status"], fresh["reason"]), ("fresh", "unverified_toolchain"))
            self.assertTrue(fresh["executed"])
        self.assertEqual(len(list((self.home / "v1/work/cache").iterdir())), 1)

    def test_external_toolchain_is_never_reusable(self):
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "blood").symlink_to(shutil.which("blood"))
        self.env["PATH"] = f'{tools}:{self.env["PATH"]}'
        fresh = self.call(*self.recipe("untrusted"))["work"]
        self.assertTrue(fresh["executed"])
        self.assertEqual(fresh["status"], "fresh")
        self.assertEqual(fresh["reason"], "mutable_toolchain")
        self.assertFalse(list((self.home / "v1/work/cache").iterdir()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
