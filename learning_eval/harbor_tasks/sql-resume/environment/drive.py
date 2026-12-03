"""Drive the real run_turn worker using a deterministic model at a precise crash boundary."""
from pathlib import Path
import signal
import subprocess
import sys
import time

from companion_harness.jobs import JobStore


def main():
    root = Path("/trial")
    root.mkdir()
    store = JobStore(root / "jobs.sqlite", "u")
    job = store.create("s", "p", "t", "保存一道练习", "origin")
    args = [sys.executable, "-m", "learning_eval.tests.test_resume_process",
            "--worker", str(root), job["job_id"]]
    with subprocess.Popen([*args, "kill-sql", "practice"]) as child:
        try:
            deadline = time.monotonic() + 90
            while not (root / "ready").exists():
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Worker never reached the post-commit crash boundary")
                time.sleep(.05)
        finally:
            if child.poll() is None:
                child.kill()
        if child.wait(timeout=10) != -signal.SIGKILL:
            raise RuntimeError("Expected worker death by SIGKILL")
    subprocess.run([*args, "resume", "practice"], timeout=70, check=True)


if __name__ == "__main__":
    import asyncio
    from companion_harness.graph_storage import initialize_mysql
    asyncio.run(initialize_mysql())
    main()
