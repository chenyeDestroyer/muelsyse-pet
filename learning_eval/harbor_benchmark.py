"""Launch one isolated Harbor/MySQL trial per paired case, then aggregate verified rows."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from .paired_metrics import ARMS, CONFIG, budget_from_calibration, finish_batch, write_json
from .paired_trial import case_ids


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "learning_eval/harbor_tasks/paired"
REPORTS = ROOT / "learning_eval/reports"


def packed_sources():
    patterns = ("*.py", "agent_core/**/*.py", "companion_harness/**/*.py", "web_api/**/*.py",
                "learning_eval/*.py", "learning_eval/paired_config.json",
                "learning_eval/cases/agent-benchmark-v1.json", "learning_eval/cases/S4-learning-diagnosis.json",
                "tools/mysql/business-schema.sql",
                "profiles/default_character.json", "skills/**/*.md", "requirements.txt", "requirements-deepagents.txt")
    return sorted({p for pattern in patterns for p in ROOT.glob(pattern)})


def fingerprint(files, *, staged=None):
    digest = hashlib.sha256()
    for path in sorted(files):
        name = path.relative_to(ROOT)
        content = path
        if staged is not None:
            content = (staged / path.relative_to(TEMPLATE) if path.is_relative_to(TEMPLATE)
                       else staged / "environment/app" / name)
        digest.update(name.as_posix().encode() + b"\0" + hashlib.sha256(content.read_bytes()).digest())
    return digest.hexdigest()


def template_files():
    return [p for p in TEMPLATE.rglob("*") if p.is_file() and "__pycache__" not in p.parts]


def runtime_settings(model_override=None):
    from settings_store import load_settings_environment
    load_settings_environment(ROOT)
    env = os.environ
    fallback = env.get("FALLBACK_MODEL", "").lower().startswith("minimax") and env.get("FALLBACK_API_KEY")
    if model_override and model_override == env.get("OPENAI_MODEL") and model_override != env.get("FALLBACK_MODEL"):
        prefix = "OPENAI"
    elif model_override and model_override == env.get("FALLBACK_MODEL"):
        prefix = "FALLBACK"
    else:
        prefix = "FALLBACK" if fallback and (not model_override or model_override.lower().startswith("minimax")) else "OPENAI"
    name = model_override or env.get(prefix + "_MODEL", "")
    key = env.get(prefix + "_API_KEY", "")
    if not model_override and (not name.lower().startswith("minimax") or not key):
        raise ValueError("请配置 MiniMax 的 FALLBACK_MODEL、FALLBACK_API_KEY 或对应 OPENAI 设置")
    if not key:
        raise ValueError(f"所选模型缺少 {prefix}_API_KEY")
    trace_key = env.get("LANGSMITH_API_KEY") or env.get("LANGCHAIN_API_KEY")
    if not trace_key:
        raise ValueError("请在项目 .env 或当前终端设置 LANGSMITH_API_KEY，再运行正式评测")
    # Reuse the runtime's provider adapter with one pinned model for both arms.
    base = env.get(prefix + "_BASE_URL")
    if not base:
        if prefix == "FALLBACK" or not model_override:
            base = "https://api.minimax.cn/v1"
        else:
            base = "https://api.openai.com/v1"
    trial_env = {"OPENAI_MODEL": "unused", "OPENAI_API_KEY": "unused", "OPENAI_BASE_URL": "http://127.0.0.1",
                 "PET_MODEL_FALLBACK_ENABLED": "true", "FALLBACK_MODEL": name, "FALLBACK_API_KEY": key,
                 "FALLBACK_BASE_URL": base,
                 "LANGSMITH_API_KEY": trace_key}
    for k in ("LANGSMITH_ENDPOINT", "LANGSMITH_WORKSPACE_ID", "FALLBACK_TIMEOUT_SECONDS"):
        if env.get(k):
            trial_env[k] = env[k]
    return name, trial_env


def calibrated_budget(explicit, source_id, model):
    files = [explicit] if explicit else sorted(REPORTS.glob("paired-calibrate-*/budget.json"), reverse=True)
    for path in files:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            cases = doc["calibration_cases"]
            if (doc.get("model") != model or doc.get("source_id") != source_id
                    or sorted(cases) != sorted(case_ids("calibrate"))):
                continue
            rows = json.loads(path.with_name("rows.json").read_text(encoding="utf-8"))
            if not all(r["tracing_mode"] == "langsmith" and r["model"] == model for r in rows):
                continue
            if budget_from_calibration(rows, cases, model, source_id) == doc:
                return path, doc["max_total_tokens"]
        except (ValueError, TypeError, KeyError, OSError) as exc:
            if explicit:
                raise ValueError(f"无法核对校准产物 {path} 及同目录 rows.json") from exc
    raise ValueError("找不到与当前源码、模型及完整校准题集匹配的 budget.json。请先运行 bench.cmd calibrate")


def stage(task, files, source_id, solution_env_names, environment):
    shutil.copytree(TEMPLATE, task, ignore=shutil.ignore_patterns("__pycache__"))
    app = task / "environment/app"
    for path in files:
        dest = app / path.relative_to(ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    if fingerprint(files + template_files(), staged=task) != source_id:
        raise ValueError("源码在制作镜像时发生变化，请重新运行")
    (app / "paired-source-id").write_text(source_id, encoding="ascii")
    # The evaluation uses synthetic text assets and the headless agent runtime.
    depends = []
    for name in ("requirements.txt", "requirements-deepagents.txt"):
        depends.extend(s for s in (app / name).read_text(encoding="utf-8").splitlines()
                       if "==" in s and not s.startswith(("#", "PySide6", "playwright")))
    (app / "runtime.txt").write_bytes(("\n".join(depends) + "\n").encode())
    image = "muelsyse-harbor-paired:" + source_id[:20]
    subprocess.run(["docker", "build", "-t", image, str(task / "environment")], check=True, env=environment)
    with (task / "task.toml").open("a", encoding="utf-8", newline="\n") as f:
        f.write(f'\ndocker_image = "{image}"\n')
        if solution_env_names:
            f.write("[solution.env]\n")
            for key in solution_env_names:
                f.write(key + ' = "${' + key + '}"\n')


def one_trial(task, out, mode, cid, model, cap, private, env, smoke):
    job = out / "jobs" / cid
    settings = {**env, **private, "PAIRED_MODE": mode, "PAIRED_CASE": cid, "PAIRED_MODEL": model,
                "PET_MYSQL_TEST_PASSWORD": uuid4().hex, "PAIRED_PROJECT": CONFIG["langsmith_project"],
                "PAIRED_BUDGET": str(cap or ""), "PAIRED_SMOKE": str(int(smoke)),
                "PAIRED_OFFLINE": "true" if smoke else "false"}
    # Separate Harbor jobs let each Compose project read its own ephemeral DB credential.
    command = ["uvx", "--python", "3.12", "--from", "harbor==0.27.0", "harbor", "run",
               "-p", str(task), "-a", "oracle", "--jobs-dir", str(job.parent), "--job-name", cid, "--yes"]
    try:
        subprocess.run(command, env=settings, check=True)
    finally:
        secrets = [settings[k].encode() for k in ("FALLBACK_API_KEY", "LANGSMITH_API_KEY", "PET_MYSQL_TEST_PASSWORD")
                   if k in settings]
        scanned = 0
        leaks = []
        for file in job.rglob("*"):
            if not file.is_file():
                continue
            data = file.read_bytes()
            clean = data
            for secret in secrets:
                clean = clean.replace(secret, b"[redacted]")
            if clean != data:
                file.write_bytes(clean)
                leaks.append(file.relative_to(job).as_posix())
            scanned += 1
        write_json(job / "artifact-secret-check.json", {"files_checked": scanned, "redacted_files": leaks})
        if leaks:
            raise ValueError(f"Harbor emitted a protected credential; artifacts redacted: {job}")
    trials = list(job.glob("*/result.json"))
    if len(trials) != 1:
        raise ValueError(f"missing or ambiguous trial at {job}")
    result = json.loads(trials[0].read_text(encoding="utf-8"))
    if result.get("exception_info") or (result.get("verifier_result") or {}).get("rewards", {}).get("reward") != 1:
        raise ValueError(f"Harbor verification failed: {trials[0]}")
    trial = trials[0].parent
    manifest = json.loads((trial / "artifacts/manifest.json").read_text(encoding="utf-8"))
    destinations = [item["destination"] for item in manifest if item["source"] == "/logs/artifacts"
                    and item["status"] == "ok"]
    if len(destinations) != 1:
        raise ValueError(f"missing Harbor evidence for {cid}")
    evidence = (trial / destinations[0]).resolve()
    if not evidence.is_relative_to((trial / "artifacts").resolve()):
        raise ValueError("unexpected artifact destination")
    return json.loads((evidence / "episode/rows.json").read_text(encoding="utf-8"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=ARMS)
    parser.add_argument("--case", action="append")
    parser.add_argument("--group", choices=("short", "long", "multi_span"))
    parser.add_argument("--concurrency", type=int, default=1, choices=range(1, 9))
    parser.add_argument("--budget-file", type=Path)
    parser.add_argument("--model", help="override the model ID for this batch using the configured provider credentials")
    parser.add_argument("--plan", action="store_true", help="list cases without running Docker or accessing credentials")
    parser.add_argument("--smoke", action="store_true", help="offline synthetic model, separate reports")
    args = parser.parse_args(argv)
    if args.model is not None and (args.smoke or not args.model.strip() or args.model != args.model.strip()):
        parser.error("--model requires a non-empty model ID and cannot be combined with --smoke")
    chosen = args.case or case_ids(args.mode)
    if len(chosen) != len(set(chosen)) or set(chosen) - set(case_ids(args.mode)):
        parser.error("unknown or duplicate case for this mode")
    if args.group:
        if args.mode != "compare":
            parser.error("--group requires compare")
        from .paired_cases import get_case
        chosen = [c for c in chosen if (get_case(c)["multi_span"] if args.group == "multi_span"
                                       else get_case(c)["group"] == args.group)]
    if not chosen or (args.budget_file and (args.mode != "compare" or args.smoke)):
        parser.error("empty case list or inapplicable budget file")
    plan = {"mode": args.mode, "cases": chosen, "arms": ARMS[args.mode], "concurrency": args.concurrency,
            "smoke": args.smoke, "project": CONFIG["langsmith_project"]}
    if args.model:
        plan["model"] = args.model
    print(json.dumps(plan, ensure_ascii=False), flush=True)
    if args.plan:
        return
    files = packed_sources()
    source_id = fingerprint(files + template_files())
    try:
        if args.smoke:
            # Exercise the same transient solution.env binding as a live provider key.
            model, private = "minimax-offline-smoke", {"FALLBACK_API_KEY": "offline-" + uuid4().hex}
        else:
            model, private = runtime_settings(args.model)
        budget_path, cap = None, None
        if args.mode == "compare":
            if args.smoke:
                cap = 1000000
            else:
                budget_path, cap = calibrated_budget(args.budget_file, source_id, model)
    except (ValueError, OSError) as exc:
        parser.exit(2, str(exc) + "\n")
    name = ("smoke-" if args.smoke else "paired-") + args.mode
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = REPORTS / f"{name}-{stamp}-{uuid4().hex[:6]}"
    write_json(out / "manifest.json", {**plan, "source_id": source_id, "model": model, "budget": cap,
                                       "budget_file": str(budget_path) if budget_path else None})
    print("Harbor report:", out, flush=True)
    keep = {"path", "pathext", "userprofile", "systemroot", "comspec", "temp", "tmp", "appdata", "localappdata",
            "home", "homedrive", "homepath", "programdata", "programfiles", "programfiles(x86)", "systemdrive",
            "docker_host", "docker_context", "docker_config", "uv_cache_dir", "uv_python_install_dir",
            "https_proxy", "http_proxy", "no_proxy"}
    env = {k: v for k, v in os.environ.items() if k.lower() in keep}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", LITELLM_LOCAL_MODEL_COST_MAP="True",
               PAIRED_SOURCE_ID=source_id)
    rows, failed = [], {}
    with TemporaryDirectory(prefix="paired-") as tmp:
        task = Path(tmp) / "paired"
        stage(task, files, source_id, private.keys(), env)
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = {pool.submit(one_trial, task, out, args.mode, c, model, cap, private, env, args.smoke): c
                       for c in chosen}
            for future in as_completed(futures):
                try:
                    rows.extend(future.result())
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    failed[futures[future]] = str(exc)
                    print(futures[future], exc, flush=True)
    write_json(out / "infrastructure-errors.json", failed)
    finish_batch(args.mode, chosen, rows, out, source_id=source_id, model=model)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
