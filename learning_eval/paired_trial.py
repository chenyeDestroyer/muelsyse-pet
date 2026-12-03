"""Entry point inside a Harbor trial. The host launches it once per paired case."""
import argparse
import asyncio
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from contextlib import asynccontextmanager

from .paired_metrics import ARMS, CONFIG, write_json


def case_ids(mode):
    if mode in ("compare", "calibrate"):
        from .paired_cases import case_ids as cases
    else:
        from .paired_ablations import ablation_ids as cases
    return list(cases(mode))


def arm_order(mode, cid):
    arms = list(ARMS[mode])
    if hashlib.sha256(f"paired-v1/{cid}".encode()).digest()[0] % 2:
        arms.reverse()
    return arms


async def confirm_cloud_trace(client, identifier, expect_usage):
    from langsmith.utils import LangSmithNotFoundError
    await asyncio.to_thread(client.flush)
    for attempt in range(6):
        try:
            root = await asyncio.to_thread(client.read_run, identifier)
            if root.id != identifier or not root.url:
                raise RuntimeError("LangSmith trace identity mismatch")
            if not expect_usage:
                return root
            def has_model_tokens():
                leaves = client.list_runs(trace_id=identifier, run_type="llm",
                                          select=["id","total_tokens","prompt_tokens"])
                return any((r.total_tokens or r.prompt_tokens or 0) > 0 for r in leaves)
            if await asyncio.to_thread(has_model_tokens):
                return root
        except LangSmithNotFoundError:
            pass
        if attempt < 5:
            await asyncio.sleep(attempt + 1)
    raise RuntimeError("LangSmith 尚未确认题目轨迹及实际模型用量，请检查本题采集记录")


@asynccontextmanager
async def trial_model(smoke, mode, case_id):
    from agent_core.model_lifecycle import model_client_scope
    from agent_core.agents import load_model
    if smoke:
        # The same SDK and runtime are exercised over an in-memory HTTP transport.
        import json
        import httpx
        from agent_core.model_fallback import MiniMaxChatOpenAI
        from agent_core.usage import UsageCallback
        name = "minimax-offline-smoke"
        def reply(request):
            if mode in ("tools", "memory"):
                from .paired_probe import scripted_probe_reply
                return scripted_probe_reply(case_id, request, wrong_first=mode == "tools")
            payload = {"id":"smoke", "model":name, "created":1,
                       "usage":{"prompt_tokens":100, "completion_tokens":10, "total_tokens":110}}
            message = {"role":"assistant", "content":"这是沙箱连通性测试的固定回答。"}
            if json.loads(request.content).get("stream"):
                chunks = [{**payload, "object":"chat.completion.chunk",
                           "choices":[{"index":0, "delta":message,"finish_reason":"stop"}]},
                          {**payload, "object":"chat.completion.chunk","choices":[]}]
                chunks[0].pop("usage")
                for_chunk = "\n\n".join("data: "+json.dumps(x) for x in chunks)
                return httpx.Response(200, headers={"content-type":"text/event-stream"},
                                      text=for_chunk+"\n\ndata: [DONE]\n\n")
            return httpx.Response(200, json={**payload, "object":"chat.completion",
                                  "choices":[{"index":0,"message":message,"finish_reason":"stop"}]})
        transport = httpx.MockTransport(reply)
        with httpx.Client(transport=transport) as sync:
            async with httpx.AsyncClient(transport=transport) as asynchronous:
                yield MiniMaxChatOpenAI(model=name, api_key="offline", base_url="https://fixture.invalid/v1",
                        callbacks=[UsageCallback(model=name,provider="offline")], stream_usage=True,
                        http_client=sync, http_async_client=asynchronous, max_retries=0)
        return
    async with model_client_scope():
        primary = load_model()
        expected = os.environ.get("PAIRED_MODEL")
        model = next((m for m in (getattr(primary, "fallback_model", None), primary)
                      if m and (m.model_name == expected if expected else "minimax" in m.model_name.lower())), None)
        if model is None:
            raise ValueError("容器模型配置与这批评测指定的模型不一致")
        if getattr(model, "fallback_model", None) is not None:
            model = model.model_copy(update={"fallback_model": None})
        yield model


async def run(args):
    from langsmith import Client, traceable, tracing_context
    from langsmith.run_helpers import get_current_run_tree
    from agent_core.budget import BudgetConfig, EpisodeBudget, budget_scope
    from agent_core.dialogue_policy import static_policy_snapshot
    from character_profile import get_character
    from .live_experiment import delegation_events
    from .resume_controls import install_controls
    from .trajectory_metrics import trace_metrics

    mode, cid, out = args.mode, args.case, args.output
    if cid not in case_ids(mode):
        raise ValueError("unknown case for selected experiment")
    if (mode == "compare") != (args.budget is not None) or (args.budget is not None and args.budget <= 0):
        raise ValueError("only the architecture comparison takes a positive calibrated budget")
    out.mkdir(parents=True, exist_ok=True)
    if (out / "rows.json").exists():
        raise FileExistsError("trial output already exists")
    is_architecture = mode in ("compare", "calibrate")
    if is_architecture:
        from . import paired_cases as cases
        contract = cases.get_case(cid)
        strategy = static_policy_snapshot()
        signature = {"strategy": strategy.get("sha256") or strategy.get("id"), "character": "muelsyse",
                     "protocol": 1, "skill_runtime_schema": 1, "skills_enabled": True}
        pair = out / "pair"
        character = get_character(character_id="muelsyse")
        digest = await cases.prepare(pair, contract, signature)
    if not args.smoke and not os.getenv("LANGSMITH_API_KEY"):
        raise ValueError("LangSmith credentials missing in trial")
    client = None if args.smoke else Client()
    rows = []
    async with trial_model(args.smoke, mode, cid) as model:

        async def execute(case_id, arm):
            root = (SimpleNamespace(id=identifier, add_event=lambda event: None)
                    if args.smoke else get_current_run_tree())
            if is_architecture:
                # Same per-call output setting and wall-time guard in calibration and comparison.
                # The per-case ledger spans every turn and is inherited by parallel workers.
                ledger = EpisodeBudget(BudgetConfig(max_total_tokens=args.budget,
                    max_output_tokens_per_call=CONFIG["max_output_tokens_per_call"],
                    max_elapsed_seconds=CONFIG["max_elapsed_seconds_per_arm"]))
                event = delegation_events(out / f"{arm}-delegations.jsonl", root)
                with install_controls(), budget_scope(ledger):
                    result, folder = await cases.episode(arm, pair, contract, model, character, strategy,
                                                         digest, signature, trace_event=event)
                score = cases.grade(contract, result, folder)
                accounting = ledger.snapshot()
                write_json(folder / "episode-budget.json", accounting)
                limit_hit = bool(accounting["stop_reasons"].get("estimated_tokens"))
                complete = result["status"] == "completed" and not accounting["budget_overrun"]
                usage = result["usage"]
                row = {**score, "end_to_end": False if not complete else score["end_to_end"],
                       "budget_terminated": limit_hit and not complete, "budget_limit": args.budget,
                       "budget_overrun": accounting["budget_overrun"], "budget_stop_reasons": accounting["stop_reasons"],
                       "total_tokens": usage["total_tokens"], "input_tokens": usage["input_tokens"],
                       "output_tokens": usage["output_tokens"], "model_calls": usage["calls"],
                       "usage_complete": usage["complete"] and not accounting["usage_incomplete"]
                                         and usage["calls"] == accounting["calls"],
                       "trace": trace_metrics(result["events"]), "stop_reason": result["stop_reason"],
                       "group": contract["group"], "multi_span": contract["multi_span"],
                       "seed_hash": digest, "clone_hash": result["clone_hash"]}
            else:
                from .paired_ablations import run_ablation_arm
                row = await run_ablation_arm(mode, case_id, arm, model, out / arm)
            row.update(case_id=case_id, arm=arm, trace_id=str(root.id), model=model.model_name)
            root.add_event({"name":"assessment", "kwargs":{"case_id":case_id, "arm":arm,
                                                           "end_to_end":row["end_to_end"]}})
            return row

        traced_execute = traceable(name="paired_episode")(execute)
        for arm in arm_order(mode, cid):
            identifier = uuid4()
            meta = {"case_id": cid, "arm": arm, "mode": mode, "model": model.model_name,
                    "thread_id": str(identifier), "budget_tokens": args.budget}
            with tracing_context(enabled=not args.smoke, client=client, project_name=args.project, metadata=meta):
                row = (await execute(cid, arm) if args.smoke else
                       await traced_execute(cid, arm, langsmith_extra={"run_id": identifier}))
            row["tracing_mode"] = "local" if args.smoke else "langsmith"
            if args.smoke:
                rows.append(row)
                write_json(out / "rows.json", rows)
                continue
            # Do not label an unuploaded run as a successful trace collection.
            expected = row.get("total_tokens", 0) > 0 or (
                row.get("router_charged_here") and row.get("router_usage", {}).get("prompt_tokens", 0) > 0)
            cloud = await confirm_cloud_trace(client, identifier, expected)
            row["trace_url"] = cloud.url
            rows.append(row)
            write_json(out / "rows.json", rows)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=ARMS, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--project", default=CONFIG["langsmith_project"])
    parser.add_argument("--smoke", action="store_true", help="use the offline synthetic model and local tracing")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
