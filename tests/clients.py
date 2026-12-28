"""Exercise the native CLI as independent, unprivileged Linux clients."""

import hashlib
import json
import os
from pathlib import Path
import signal
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "build/sanguis"
FIXTURE = ROOT / "fixtures/hello"
SETUP = """
cp -R "$1" sample
ln -s sample/src/main.blood source-link
cd sample
blood build --dev -o "$SANGUIS_OUTPUT_DIR/greet"
"""
CLIENT = """
from pathlib import Path
import os, subprocess, sys, time

name = sys.argv[1]
for key in ["BLOOD_DB", "BLOOD_CACHE_DIR", "BLOOD_PKG_CACHE", "TMPDIR", "XDG_CACHE_HOME", "SANGUIS_OUTPUT_DIR"]:
    root = Path(os.environ[key])
    assert root.is_absolute() and root.is_dir()
    (root / "owner").write_text(name)
source = Path("source-link")
source.write_text(source.read_text().replace("the base", name))
Path("started").touch()
while not Path("proceed").exists():
    time.sleep(0.01)
exe = Path(os.environ["SANGUIS_OUTPUT_DIR"]) / "greet"
subprocess.run(["blood", "build", "--dev", "-o", exe], cwd="sample", check=True)
subprocess.run([exe], check=True)
"""


class Clients(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="sanguis-clients-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "private state"
        self.env = dict(os.environ, SANGUIS_HOME=str(self.home))
        self.source = self.root / "source"
        subprocess.run(
            ["git", "clone", "--quiet", "--local", "--no-hardlinks", ROOT, self.source],
            check=True,
        )
        self.revision = subprocess.check_output(
            ["git", "-C", self.source, "rev-parse", "HEAD"], text=True
        ).strip()
        self.prepare = ["prepare", "--source", self.source, "--rev", "HEAD", "--name", "base"]

    def start(self, *args):
        process = subprocess.Popen(
            [CLI, *args], env=self.env, cwd=self.root, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.stop, process)
        return process

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=3)

    def result(self, process, code=0):
        out, err = process.communicate(timeout=25)
        self.assertEqual(process.returncode, code, (out[:1200], err[:1200]))
        self.assertEqual(err, "")
        data = json.loads(out)
        self.assertIs(type(data["schema_version"]), int)
        self.assertEqual(data["schema_version"], 1)
        self.assertIs(data["ok"], code == 0)
        return data

    def call(self, *args, code=0):
        return self.result(self.start("--json", *args), code)

    def wait_for(self, marker, process):
        deadline = time.monotonic() + 10
        while not marker.exists():
            if process.poll() is not None:
                self.fail(process.communicate())
            self.assertLess(time.monotonic(), deadline, marker)
            time.sleep(0.01)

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
            self.assertTrue(os.access(Path(item["env"]["SANGUIS_OUTPUT_DIR"]) / "greet", os.X_OK))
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
        self.env.pop("SANGUIS_HOME")
        self.call("inspect", "base", code=1)
        self.env["SANGUIS_HOME"] = "relative"
        self.call("inspect", "base", code=1)
        alias = self.root / "alias"
        alias.symlink_to(self.home)
        self.env["SANGUIS_HOME"] = str(alias)
        self.call("inspect", "base", code=1)
        self.env["SANGUIS_HOME"] = str(self.source / "state")
        self.call(*self.prepare, code=1)
        self.assertFalse((self.source / "state").exists())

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

    def test_archive_identity(self):
        first = self.call(*self.prepare)
        path = self.source / ".git/info/attributes"
        path.write_text(".just-shell binary export-ignore\n")
        second = self.call(*self.prepare[:-1], "filtered")
        self.assertEqual(first["revision"], second["revision"])
        self.assertNotEqual(first["archive_sha256"], second["archive_sha256"])
        archive = subprocess.check_output(["git", "-C", self.source, "archive", "HEAD"])
        self.assertEqual(second["archive_sha256"], hashlib.sha256(archive).hexdigest())
        self.assertTrue((Path(first["workspace_path"]) / ".just-shell").exists())
        self.assertFalse((Path(second["workspace_path"]) / ".just-shell").exists())
        branch = self.call("fork", "filtered", "--name", "child")
        self.assertEqual(branch["archive_sha256"], second["archive_sha256"])
        self.assertEqual(branch["source_mode"], "git_archive")
        self.assertEqual(branch["source_limits"], ["export-ignore", "export-subst", "no submodule contents"])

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
            ("output", 'printf "\\000%s" "$VALUE" > "$SANGUIS_OUTPUT_DIR/artifact"', "output_sha256", 0),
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
for root in [Path.cwd(), Path(os.environ["SANGUIS_OUTPUT_DIR"])]:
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
        cmd = 'import os; os.mkfifo(os.environ["SANGUIS_OUTPUT_DIR"] + "/pipe")'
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
        output = Path(trial["env"]["SANGUIS_OUTPUT_DIR"])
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
        self.assertEqual(argv[5], str(Path(replay["env"]["SANGUIS_OUTPUT_DIR"]) / "result"))
        self.assertEqual(argv[6:], literals)
        self.assertFalse(workspace.exists())

    def test_repair_replayed_build(self):
        self.call(*self.prepare, "--", "sh", "-ec", SETUP, "setup", FIXTURE)
        trial = self.call("fork", "base", "--name", "trial")
        source = Path(trial["workspace_path"]) / "source-link"
        good = source.read_text()
        source.write_text(good.replace("std.sys.Stdio.write_out", "broken_call"))
        build = ["sh", "-ec", 'cd sample; blood build --dev -o "$SANGUIS_OUTPUT_DIR/greet"']
        run = self.call("exec", "trial", "--", *build, code=1)["run"]
        self.assertIn("broken_call", Path(run["stderr_path"]).read_text())
        source.write_text(good)
        replay = self.call("replay", run["run_id"], "--name", "repair", code=1)
        self.assertEqual(replay["replay_status"], "reproduced_failure")
        repair = Path(replay["workspace_path"]) / "source-link"
        self.assertIn("broken_call", repair.read_text())
        repair.write_text(good.replace("the base", "the repair"))
        self.call("exec", "repair", "--", *build)
        fixed = self.call("exec", "repair", "--", Path(replay["env"]["SANGUIS_OUTPUT_DIR"]) / "greet")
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
        preview = self.call("gc", "--dry-run")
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
        for name in ["git", "tar", "cp", "chmod", "find", "sha256sum", "sh"]:
            (tools / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(tools)
        self.call(*self.prepare)
        self.call("fork", "base", "--name", "trial")
        cmd = [CLI, "--json", "exec", "trial", "--", "sh", "-c", "if read line; then exit 6; fi"]
        p = subprocess.run(cmd, env=self.env, cwd=self.root, input="unexpected\n", capture_output=True,
                           text=True, timeout=5, check=True)
        self.assertEqual(json.loads(p.stdout)["run"]["exit_code"], 0)
        (tools / "sha256sum").unlink()
        error = self.call("exec", "trial", "--", "sh", "-c", "echo accidental > ran", code=1)
        self.assertEqual(error["error"]["code"], "missing_tool")
        self.assertIn("sha256sum", error["error"]["message"])
        self.assertFalse((Path(self.call("inspect", "trial")["workspace_path"]) / "ran").exists())
        self.call("drop", "trial")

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
