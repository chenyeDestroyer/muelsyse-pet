"""Live acceptance tracing. One dataset example is one case; one run is one trial."""
import asyncio
from datetime import datetime, timezone
from html import escape
import json
import os
from uuid import NAMESPACE_URL, uuid5

from langsmith import Client, aevaluate, traceable, tracing_context
from langsmith.run_helpers import get_current_run_tree
from langsmith.utils import LangSmithNotFoundError

from .quality_case import case_hash


def feedback(outputs):
    value = outputs["end_to_end"]
    if value is None:
        return {"key": "end_to_end", "value": "unknown"}
    return {"key": "end_to_end", "score": int(value)}


def assessment_fields(row):
    return {"end_to_end": row["end_to_end"], "judge_status": row.get("judge_status"),
            "error_type": row.get("error_type"),
            "checks": {k: v for k, v in row.get("layer", {}).items()
                       if k in ("tool_pass", "trajectory_pass", "judge_pass", "program_failures")},
            "failed_audit_checks": [k for k, passed in row.get("audit", {}).items() if not passed]}


def preview(path, inputs, timeline, score):
    def block(value):
        return "<pre>" + escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre>"

    parts = ['<!doctype html><meta charset="utf-8"><title>单题委派轨迹</title>',
             '<style>body{font:16px/1.6 system-ui;max-width:56rem;margin:2rem auto;padding:0 1rem}'
             'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:1rem}'
             'summary{cursor:pointer}</style><h1>' + escape(inputs["case_id"]) + ' · 单题委派轨迹</h1>',
             block(inputs["turns"])]
    labels = {"main_decision": "主管决策", "task_started": "派发要求", "task_completed": "子任务交付",
              "task_dependency_resumed": "依赖就绪", "execution_failed": "执行出错"}
    for item in timeline:
        if "kwargs" not in item:
            continue
        fields = item["kwargs"]
        title = " · ".join(str(x) for x in (labels.get(item["name"], item["name"]),
                         fields.get("agent"), fields.get("task_id")) if x)
        parts.append("<details><summary>" + escape(title) + "</summary>" + block(fields) + "</details>")
    parts.extend(["<h2>本题评分</h2>", block(score)])
    path.write_text("\n".join(parts), encoding="utf-8")


def delegation_events(path, root):
    steps, dispatches = {}, {}

    def record(turn, event):
        kind = event.get("event")
        if kind not in {"main_decision", "task_started", "task_completed", "task_dependency_resumed", "execution_failed"}:
            return
        request = event.get("request_id")
        task = (request, event.get("task_id"))
        if kind == "main_decision":
            steps[request] = event.get("step")
        if kind == "task_started":
            dispatches[task] = steps.get(request)
        fields = {k: event[k] for k in ("request_id", "agent", "task_id", "task", "expected_output",
                                         "depends_on", "revision", "status", "tools", "error_type", "frames") if k in event}
        fields.update(turn=turn, supervisor_step=steps.get(request) if kind == "main_decision" else dispatches.get(task))
        if kind == "task_completed":
            result = event.get("result") or {}
            fields["delivery"] = {k: result[k] for k in ("summary", "handoff", "status", "errors") if k in result}
        item = {"name": kind, "time": datetime.fromtimestamp(event["at"], timezone.utc).isoformat(), "kwargs": fields}
        root.add_event(item)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"run_id": str(root.id), **item}, ensure_ascii=False) + "\n")
    return record


async def experiment(args, contracts, execute, rows, manifest):
    variant = args.variant
    meta = {"architecture": variant, "trial": args.trial, "model": manifest["model"],
            "grading_version": manifest["grading_version"]}
    inputs = [{"case_id": cid, "turns": case["turns"]} for cid, case in contracts.items()]

    @traceable(name="acceptance_episode", process_inputs=lambda values: values["inputs"])
    async def target(inputs):
        cid = inputs["case_id"]
        root = get_current_run_tree()
        root.add_metadata({**meta, "case_id": cid})
        journal = args.root / f"{cid}-{variant}-live.jsonl"
        await execute(contracts[cid], delegation_events(journal, root))
        row = rows[variant][cid]
        output = {"case_id": cid, "run_id": str(root.id), **assessment_fields(row)}
        root.add_event({"name": "assessment", "kwargs": output})
        with journal.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"name": "assessment", **output}) + "\n")
        timeline = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
        preview(journal.with_suffix(".html"), inputs, timeline, output)
        return {**output, "delegation_trace": [
            {"event": item["name"], **item["kwargs"]} for item in timeline if "kwargs" in item
        ]}

    if args.trace_mode == "local":
        with tracing_context(enabled="local", metadata=meta):
            await asyncio.gather(*(target(item) for item in inputs))
        return

    if not (os.getenv("LANGSMITH_API_KEY") or os.getenv("LANGCHAIN_API_KEY")):
        raise ValueError("LangSmith 云端实验需要在 .env 中配置 LANGSMITH_API_KEY")
    client = Client()
    name = f"muelsyse-live-{manifest['cohort']}-{manifest['grading_version']}"
    dataset = client.read_dataset(dataset_name=name) if client.has_dataset(dataset_name=name) else client.create_dataset(name)
    examples = []
    for item in inputs:
        example_id = uuid5(NAMESPACE_URL, f"{dataset.id}/{case_hash(contracts[item['case_id']])}")
        try:
            example = client.read_example(example_id)
        except LangSmithNotFoundError:
            example = client.create_example(dataset_id=dataset.id, example_id=example_id, inputs=item)
        examples.append(example)
    results = await aevaluate(target, data=examples, evaluators=[feedback], client=client,
                              metadata=meta, experiment_prefix=f"{args.root.name}-{variant}-r{args.trial}",
                              max_concurrency=args.workers)
    async for entry in results:
        scores = entry["evaluation_results"]["results"]
        if entry["run"].error or not any(s.key == "end_to_end" for s in scores):
            raise RuntimeError(f"LangSmith 单题运行或评分失败：{entry['run'].id}")
    manifest["langsmith_experiment"] = results.experiment_name
