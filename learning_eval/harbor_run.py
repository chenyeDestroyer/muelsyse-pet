"""Build a clean task context and run the MySQL crash/restart probe under Harbor."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4


def main():
    repo = Path(__file__).resolve().parents[1]
    output = repo / "learning_eval/reports" / ("harbor-" + uuid4().hex[:10])
    src = repo / "learning_eval/harbor_tasks/sql-resume"
    task = output / "sql-resume"
    shutil.copytree(src, task, ignore=shutil.ignore_patterns("__pycache__"))
    app = task / "environment/app"
    # Only application sources and the scripted worker go into the image.
    files = list(repo.glob("*.py"))
    for folder in ("agent_core", "companion_harness", "web_api"):
        files.extend((repo / folder).rglob("*.py"))
    files.extend([repo / "tools/mysql/business-schema.sql", repo / "profiles/default_character.json", repo / "learning_eval/__init__.py",
                  repo / "learning_eval/context_probe.py"])
    files.extend(repo / "learning_eval/tests" / name for name in (
        "__init__.py", "test_resume_process.py", "test_resume_execution.py",
        "test_practice_review.py", "test_core_ablation.py"))
    for file in files:
        dest = app / file.relative_to(repo)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)
    requirements = []
    for filename in ("requirements.txt", "requirements-deepagents.txt"):
        requirements.extend(line for line in (repo / filename).read_text(encoding="utf-8").splitlines()
                            if "==" in line and not line.startswith(("#", "PySide6", "playwright")))
    (app / "runtime.txt").write_text("\n".join(requirements) + "\n", encoding="utf-8")
    print("Harbor report:", output, flush=True)
    subprocess.run(["uvx", "--python", "3.12", "--from", "harbor==0.27.0", "harbor", "run",
                    "-p", str(task), "-a", "oracle", "--jobs-dir", str(output / "jobs"),
                    "--job-name", "sql-resume", "--force-build"], check=True,
                   env={**os.environ, 'PET_MYSQL_TEST_PASSWORD':uuid4().hex, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                        "LITELLM_LOCAL_MODEL_COST_MAP": "True"})
    results = list((output / "jobs/sql-resume").glob("*/result.json"))
    if len(results) != 1:
        raise RuntimeError("Harbor did not return one trial")
    trial = json.loads(results[0].read_text(encoding="utf-8"))
    if trial.get("exception_info") or (trial.get("verifier_result") or {}).get("rewards", {}).get("reward") != 1:
        raise SystemExit(f"Harbor trial did not pass: {results[0]}")


if __name__ == "__main__":
    main()
