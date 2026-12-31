"""Compare equivalent verified builds, including setup, delivery and storage overhead."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "build/sangulum-engine"


def measure(home, policies, parallel):
    env = dict(os.environ, SANGULUM_HOME=str(home), SANGULUM_CACHE_BYTES=str(64 << 20))

    def start(*args):
        return subprocess.Popen([CLI, "--json", *args], env=env, stdout=subprocess.PIPE)

    def finish(process):
        out, _ = process.communicate(timeout=25)
        if process.returncode:
            raise RuntimeError(out[:1024])
        return json.loads(out)

    def prepare(i):
        return start("prepare", "--source", ROOT, "--rev", "HEAD", "--name", f"base{i}",
                     "--recipe", "blood-v1", "--package", "fixtures/hello", "--reuse", policies[i])

    start_ns = time.monotonic_ns()
    if parallel:
        jobs = [prepare(i) for i in range(2)]
        bases = [finish(job) for job in jobs]
    else:
        bases = [finish(prepare(i)) for i in range(2)]
    for i, base in enumerate(bases):
        branch = finish(start("fork", base["name"], "--name", f"trial{i}"))
        checked = finish(start("exec", branch["name"], "--", "sh", "-ec", '"$SANGULUM_OUTPUT_DIR/program"'))
        if Path(checked["run"]["stdout_path"]).read_bytes() != b"hello from the base\n":
            raise RuntimeError("incorrect program output")
    wall_ns = time.monotonic_ns() - start_ns
    work = [base["work"] for base in bases]
    if work[0]["artifact_sha256"] != work[1]["artifact_sha256"]:
        raise RuntimeError("artifact mismatch")
    fields = ["status", "reason", "executed", "import_ns", "hash_ns", "wait_ns", "copy_ns",
              "storage_ns", "command_ns", "artifact_bytes", "duplicate_count", "potential_saved_ns"]
    return {
        "revision": bases[0]["revision"],
        "wall_ns": wall_ns,
        "executions": sum(item["executed"] for item in work),
        "program_checks": 2,
        "artifact_sha256": work[0]["artifact_sha256"],
        "cache_file_bytes": sum(p.stat().st_size for p in (home / "v1/work/cache").rglob("*") if p.is_file()),
        "preparations": [
            {"duration_ns": base["duration_ns"], **{key: base["work"][key] for key in fields}}
            for base in bases
        ],
    }


def main():
    with tempfile.TemporaryDirectory(prefix="sangulum-measure-") as tmp:
        root = Path(tmp).resolve()
        observed = ["observe", "observe"]
        rows = {
            "serial_baseline": measure(root / "serial", observed, False),
            "parallel_baseline": measure(root / "parallel", observed, True),
            "coalesced": measure(root / "shared", ["coalesce", "coalesce"], True),
            "cold_then_warm": measure(root / "reuse", ["artifact", "artifact"], False),
        }
        if len({item["artifact_sha256"] for item in rows.values()}) != 1:
            raise RuntimeError("inconsistent benchmark outputs")
        for case, expected in [("coalesced", ["built", "joined"]), ("cold_then_warm", ["built", "hit"])]:
            if sorted(p["status"] for p in rows[case]["preparations"]) != expected:
                raise RuntimeError("unexpected work status")
        for case, baseline in [("coalesced", "parallel_baseline"), ("cold_then_warm", "serial_baseline")]:
            if rows[case]["executions"] != 1 or rows[baseline]["executions"] != 2:
                raise RuntimeError("unexpected execution count")
            rows[case]["net_saved_ns"] = rows[baseline]["wall_ns"] - rows[case]["wall_ns"]
        print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
