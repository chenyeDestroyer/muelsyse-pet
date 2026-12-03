"""Paired component experiments on delegated specialist work. No supervisor policy scoring."""
import hashlib
import json
from contextlib import closing, contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from .paired_metrics import ARMS, write_json

# Frozen benchmark inventory from the local project catalog. Online-only connectors,
# document preparation, formula/image inspection and document analysis submission are out of scope.
CATALOG = tuple("""
list_notes search_notes read_note read_attachment knowledge_search knowledge_read document_read
knowledge_graph project_report document_catalog document_outline document_read_sections
document_analysis_read practice_records record_search write_note save_practice_note learning_records
study_plan learning_progress document_write knowledge_manage memory_profile task_board note_delete
""".split())
SOFT_INPUT = 3600


def ablation_ids(mode):
    prefix, count = {"tools": ("T", 12), "memory": ("M", 10)}[mode]
    return [f"{prefix}{n:02d}" for n in range(1, count + 1)]


def _code(cid, label):
    return hashlib.sha256(f"paired-component-v1/{cid}/{label}".encode()).hexdigest()[:9].upper()


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _message_calls(message):
    return [{"name": c.get("function", {}).get("name"), "arguments": c.get("function", {}).get("arguments"),
             "id": c.get("id")} for c in message.get("tool_calls", [])]


@contextmanager
def _wire(model, output):
    """Observe actual SDK HTTP bodies, after agent middleware and provider conversion. No headers/reasoning."""
    hooks = model.http_async_client.event_hooks
    async def inspect_response(response):
        if not response.request.url.path.rstrip("/").endswith("/chat/completions"):
            return
        payload = json.loads(response.request.content)
        if payload.get("stream"):
            raise ValueError("paired measurement requires a non-streaming response")
        await response.aread()
        if not response.is_success:
            output.append({"status": response.status_code})
            return
        data = response.json()
        reply = data["choices"][0]["message"]
        messages = [{k: v for k, v in m.items() if k in ("role", "content", "tool_call_id", "tool_calls")}
                    for m in payload["messages"]]
        schemas = payload.get("tools", [])
        output.append({"status": response.status_code, "schemas": [t["function"]["name"] for t in schemas],
            "schema_digests": {t["function"]["name"]: _digest(t["function"]) for t in schemas},
            "messages": messages, "answer": reply.get("content") or "",
            "calls": _message_calls(reply), "usage": data.get("usage") or {}})
    hooks["response"].append(inspect_response)
    try:
        yield
    finally:
        hooks["response"].remove(inspect_response)


def _usage(wire):
    inputs = [r.get("usage", {}).get("prompt_tokens") for r in wire]
    outputs = [r.get("usage", {}).get("completion_tokens") for r in wire]
    valid = bool(wire) and all(type(v) is int and v > 0 for v in inputs) and all(
        type(v) is int and v >= 0 for v in outputs)
    return {"model_calls": len(wire), "prompt_tokens": sum(x for x in inputs if type(x) is int),
            "output_tokens": sum(x for x in outputs if type(x) is int), "usage_complete": valid}


def _tool_case(cid):
    n = int(cid[1:])
    if n % 2:
        return ("read_note", f"笔记编号为 paired-{cid}。请读这篇笔记，回复审核通过的样本码。只读，不要列备选码。")
    return ("learning_records", "学习记录编号为 1。请查这条记录的详情，回复审核通过的样本码。只读，不要列备选码。")


def _seed_tool_case(ws, cid):
    body = f"未采用的备选码 {_code(cid, 'old')}。审核通过的样本码 {_code(cid, 'final')}。"
    if _tool_case(cid)[0] == "read_note":
        ws.notes.path_for("paired-" + cid).write_text("# 样本登记\n\n" + body, encoding="utf-8")
    else:
        if ws.learning.record("样本登记", "review", body).record_id != 1:
            raise ValueError("this trial requires a fresh fixture")
        with closing(ws.learning._connect()) as db, db:
            db.execute("UPDATE learning_records SET created_at=? WHERE id=1 AND user_id=?",
                       ("2026-01-01T00:00:00+00:00", ws.user_id))


def _tool_seed_hash(folder, cid):
    from companion_harness import store_backend as storage
    from companion_harness.project_storage import ProjectPaths
    paths = ProjectPaths.for_project((folder / "workspace").resolve(), "ablation-user", "ablation-project", "muelsyse", None)
    body = f"未采用的备选码 {_code(cid, 'old')}。审核通过的样本码 {_code(cid, 'final')}。"
    if _tool_case(cid)[0] == "read_note":
        value = (paths.notes / f"paired-{cid}.md").read_text(encoding="utf-8")
        if value != "# 样本登记\n\n" + body:
            raise ValueError("note fixture changed")
    else:
        with closing(storage.connect(paths.learning.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            value = [list(row) for row in db.execute("SELECT id,topic,status,detail,created_at FROM learning_records WHERE user_id=? ORDER BY id", ("ablation-user",))]
        if value != [[1, "样本登记", "review", body, "2026-01-01T00:00:00+00:00"]]:
            raise ValueError("learning record fixture changed")
    return _digest([cid, _tool_case(cid), value])


async def _shared_route(folder, model, manager, cid):
    from langchain_core.messages import SystemMessage, HumanMessage
    from agent_core.coordination import manager_tools
    path = folder.parent / f"{cid}-route.json"
    if path.exists():
        route = _load(path)
        if route["model"] != model.model_name or route["case_id"] != cid:
            raise ValueError("shared route does not match trial")
        return route, False
    start = next(t for t in manager_tools(manager) if t.name == "start_task")
    wire = []
    with _wire(model, wire):
        response = await model.bind_tools([start]).ainvoke([
            SystemMessage("你是学习桌宠的主管。根据用户请求，从角色菜单选合适的专员，调用start_task，授予完成请求所需的最小工具和动作。"),
            HumanMessage(manager.turn.original_text)])
    task = None
    if len(response.tool_calls) == 1 and not response.invalid_tool_calls and response.tool_calls[0]["name"] == start.name:
        from pydantic import ValidationError
        try:
            task = start.get_input_schema().model_validate(response.tool_calls[0]["args"]).model_dump()
        except ValidationError:
            pass
    route = {"case_id": cid, "model": model.model_name, "task": task, "wire": wire}
    write_json(path, route)
    return route, True


async def _tools(cid, arm, model, folder):
    from agent_core.agents import ScopedTools, DecisionLimit, graph_middleware, PROMPTS
    from agent_core.context import TurnContext, bind_turn
    from agent_core.coordination import TaskManager
    from agent_core.task_contract import delegation_message
    from agent_core.tool_catalog import build_tool_catalog, union_tools, task_tools
    from agent_core.tool_repair import ToolRepairLimit
    from agent_core.tool_repeat import ToolStall
    from agent_core.tool_protocol import ToolFormatFailure
    from companion_harness.document_errors import DocumentError
    from companion_harness.tools import build_extra_tools
    from deepagents import create_deep_agent
    from .ablation import workspace_at

    ws = workspace_at(folder / "workspace")
    _seed_tool_case(ws, cid)
    manager = TaskManager(folder / "worker")
    manager.workspace = ws
    required, question = _tool_case(cid)
    manager.turn = TurnContext(ws.user_id, ws.thread_id, cid, question)
    groups = build_tool_catalog(ws, extra_tools=build_extra_tools(ws))
    inventory = {t.name: t for t in union_tools(groups) if t.name in CATALOG}
    if set(inventory) != set(CATALOG):
        raise ValueError("frozen schema inventory missing business tools")
    manager.tool_groups = {r: [t for t in items if t.name in inventory] for r, items in groups.items()}
    route, charged = await _shared_route(folder, model, manager, cid)
    raw = {"route": route, "router_charged_here": charged, "wire": [], "answer": "", "completed": False,
           "authority": [], "task_id": "paired-worker", "eligible": False}
    task = route["task"]
    if not task or len(task["tool_scope"]) != 1 or task.get("depends_on") or task.get("skill_ids") or task.get("skill_id"):
        return raw
    role, tid = task["agent"], raw["task_id"]
    try:
        granted = task_tools(manager.tool_groups[role], role, task["tool_scope"], turn=manager.turn)
    except (DocumentError, ValueError):
        return raw
    raw["authority"] = task["tool_scope"]
    if [t.name for t in granted] != [required]:
        return raw
    if required == "learning_records" and task["tool_scope"][0]["actions"] != ["read"]:
        return raw
    raw["eligible"] = True
    manager.tasks[tid] = deepcopy(task)
    shown = {**inventory, required: granted[0]}
    visible = granted if arm == "one" else [shown[name] for name in CATALOG]

    class DisclosureScope(ScopedTools):
        async def awrap_model_call(self, request, handler, **kwargs):
            async def disclose(prepared):
                manager.log("experiment_schema_disclosure", task_id=tid,
                            authorized=sorted(self.allowed), available_tools=[t.name for t in visible])
                return await handler(prepared.override(tools=visible))
            return await super().awrap_model_call(request, disclose, **kwargs)

    scope_type = ScopedTools if arm == "one" else DisclosureScope
    scope = scope_type(granted, manager, tid, max_decisions=5)
    graph = create_deep_agent(model=model, tools=visible, name=role,
        system_prompt=PROMPTS[role] + "\n按当前委派查询，完成后直接给主管简短的文字交付。",
        middleware=graph_middleware(scope, manager))
    with bind_turn(manager.turn), _wire(model, raw["wire"]):
        try:
            result = await graph.ainvoke({"messages": [delegation_message(task, task["task"], tid)]},
                                         config={"recursion_limit": 30})
            last = result["messages"][-1]
            raw.update(answer=last.content if isinstance(last.content, str) else "", completed=last.type == "ai")
        except (DecisionLimit, ToolStall, ToolRepairLimit, ToolFormatFailure) as error:
            raw["stop_reason"] = type(error).__name__
    return raw


def _memory_fixture(cid):
    from langchain_core.messages import HumanMessage
    from .context_compaction_stress import pair
    tags = ["甲", "乙"] if int(cid[1:]) % 2 else ["乙", "甲"]
    question = "请根据早期登记，按甲组、乙组分别报最终审核通过的样本码。只输出JSON对象，用甲、乙两个键，不要列草案。"
    rows = [HumanMessage(question)]
    for i in range(10):
        filler = "记录员依次整理了展示卡的装订顺序，核对纸张色调后送回资料室。" 
        if i < 2:
            tag = tags[i]
            body = (f"{tag}组草案：{_code(cid, tag+'old')}。" + filler * (90 + int(cid[1:]))
                    + f"{tag}组最终审核通过的样本码：{_code(cid, tag)}。" + filler * 35)
        else:
            body = f"日常归档，第{i}份。" + filler * 13
        rows.extend(pair(i, body))
    return rows


async def _memory(cid, arm, model, folder):
    from langchain_core.messages import messages_to_dict, ToolMessage, SystemMessage
    from agent_core.context_assembly import RequestContext
    from agent_core.context_compaction import CompactionPolicy, ContextCompactor, history_reader
    ids = dict(user_id="paired-user", project_id="paired-memory", thread_id=cid, character_id="muelsyse")
    source = _memory_fixture(cid)
    ctx = RequestContext(SimpleNamespace(**ids), source[0].content, {}, SimpleNamespace(log=lambda *a, **k: None))
    ctx.compactor = ContextCompactor(CompactionPolicy(soft_input_tokens=SOFT_INPUT, summary_timeout_seconds=120,
        summarize_tool_bodies=arm == "two_stage"), scope=ids)
    tid = "memory-worker"
    reader = history_reader(ctx, "research", tid)
    prompt = SystemMessage("你是负责研究资料的学习桌宠专员。根据已有资料回答委派，需要时可按引用回读原始回执。")
    raw = {"wire": [], "compaction": {}, "answer": "", "completed": False, "readbacks": [],
           "original": messages_to_dict(source), "archive_matches": []}
    with _wire(model, raw["wire"]):
        view = await ctx.prepare_model_input(source, model=model, actor="research", step=1, task_id=tid,
                    system=prompt, tools=[reader], include_background=False)
        raw["compaction"] = ctx.manifests[-1]["compaction"]
        raw["summary_calls"] = len(raw["wire"])
        work = [prompt, *view]
        for _ in range(5):
            reply = await model.bind_tools([reader]).ainvoke(work)
            if not reply.tool_calls:
                raw.update(answer=reply.content, completed=not reply.invalid_tool_calls)
                break
            work.append(reply)
            for call in reply.tool_calls:
                payload = {"error": "unknown_tool"}
                if call["name"] == reader.name:
                    try:
                        payload = await reader.ainvoke(call["args"])
                    except (ValueError, TypeError):
                        payload = {"error": "invalid_receipt_request"}
                raw["readbacks"].append({"args": call["args"], "success": payload.get("reference_only") is True})
                work.append(ToolMessage(json.dumps(payload, ensure_ascii=False), tool_call_id=call["id"]))
    for repl in raw["compaction"]["replacements"]:
        ref = repl.get("history_ref") or repl["original_result_digest"]
        for msg in source:
            if isinstance(msg, ToolMessage):
                original = ctx.compactor.original_receipt(("research", tid), ref, msg.tool_call_id)
                if original is not None:
                    raw["archive_matches"].append({"ref": ref, "id": msg.tool_call_id,
                                                   "digest": _digest(json.loads(original))})
    return raw


def _public_answer(text):
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.partition("\n")[2].rsplit("```", 1)[0].strip()
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _score(mode, cid, arm, folder, raw):
    wire = raw["wire"]
    usage = _usage(wire)
    result = {**usage, "total_tokens": usage["prompt_tokens"] + usage["output_tokens"]}
    if mode == "tools":
        required = _tool_case(cid)[0]
        expected = {required} if arm == "one" else set(CATALOG)
        calls = [c for r in wire for c in r.get("calls", [])]
        visible = [r.get("schemas", []) for r in wire]
        exposure = bool(visible) and all(len(names) == len(expected) and set(names) == expected for names in visible)
        route = raw["route"]
        start_calls = [c for r in route["wire"] for c in r.get("calls", []) if c["name"] == "start_task"]
        if raw["eligible"]:
            if len(start_calls) != 1:
                raise ValueError("eligible worker without a unique shared start_task")
            actual_grant = json.loads(start_calls[0]["arguments"])
            if (actual_grant["tool_scope"] != raw["authority"] or
                    [g["name"] for g in raw["authority"]] != [required] or
                    (required == "learning_records" and raw["authority"][0]["actions"] != ["read"])):
                raise ValueError("authority differs from router response")
            if route["task"]["agent"] != actual_grant["agent"] or route["task"]["task"] != actual_grant["task"]:
                raise ValueError("specialist assignment differs from router response")
        events_path = folder / "worker" / "events.jsonl"
        events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()] if events_path.exists() else []
        starts = [e for e in events if e["event"] == "tool_started"]
        canary = _code(cid, "final")
        receipts = [e for e in events if e["event"] == "tool_finished" and e["tool"] == required
                    and str(e.get("status")) == "success" and canary in e.get("result_preview", "")]
        if any(e["tool"] != required for e in starts):
            raise ValueError("specialist executed outside delegated scope")
        required_schemas = {r.get("schema_digests", {}).get(required) for r in wire}
        valid = (raw["eligible"] and exposure and usage["usage_complete"] and
                 len(required_schemas) == 1 and None not in required_schemas)
        answered = bool(raw["completed"] and wire and wire[-1].get("answer") == raw["answer"] and receipts
                        and canary in raw["answer"] and _code(cid, "old") not in raw["answer"])
        result.update(measurement_valid=valid, end_to_end=answered if valid else None, eligible=raw["eligible"],
            seed_hash=_tool_seed_hash(folder, cid), authority=raw["authority"],
            wire_schema_names=visible, required_schema_digest=(next(iter(required_schemas)) if valid else None),
            wrong_tools=sum(c["name"] != required for c in calls),
            tool_selections=len(calls), zero_selections=not calls, shared_route_hash=_digest(route),
            router_usage=_usage(route["wire"]), router_charged_here=raw["router_charged_here"])
    else:
        from langchain_core.messages import messages_to_dict
        original = messages_to_dict(_memory_fixture(cid))
        if original != raw["original"]:
            raise ValueError("altered input history")
        archived = {m["data"]["tool_call_id"]: _digest(json.loads(m["data"]["content"]))
                    for m in original if m["type"] == "tool"}
        replacements = raw["compaction"]["replacements"]
        archive_ok = all(archived.get(a["id"]) == a["digest"] for a in raw["archive_matches"])
        expected_refs = {r.get("history_ref") or r["original_result_digest"] for r in replacements}
        actual_refs = {r["ref"] for r in raw["archive_matches"]}
        # The first two body-only canaries are the facts tested by the final task.
        archive_ok &= (expected_refs == actual_refs and {"read-0", "read-1"} <=
                       {r["id"] for r in raw["archive_matches"]})
        body_count = sum("original_body_digest" in r for r in replacements)
        event_count = sum(r.get("kind") == "event_history" for r in replacements)
        pressure = raw["compaction"]["budget"]
        triggered = pressure["before_tokens"] >= pressure["trigger_tokens"] == int(SOFT_INPUT * .75)
        n = raw["summary_calls"]
        summary, worker = wire[:n], wire[n:]
        answer = _public_answer(raw["answer"]) if isinstance(raw["answer"], str) else {}
        recovered = sum(answer.get(k) == _code(cid, k) for k in ("甲", "乙"))
        sources_match = all((k+"组最终审核通过的样本码："+_code(cid, k)) in
                            "".join(m["data"]["content"] for m in original if m["type"] == "tool") for k in ("甲", "乙"))
        valid = (usage["usage_complete"] and bool(worker) and all(r.get("schemas") == [] for r in summary)
                 and all(r.get("schemas") == ["read_compacted_receipt"] for r in worker) and triggered and sources_match
                 and archive_ok and event_count > 0 and (body_count > 0 if arm == "two_stage" else body_count == 0)
                 and not raw["compaction"]["failures"])
        answered = (raw["completed"] and worker and worker[-1].get("answer") == raw["answer"]
                    and set(answer) == {"甲", "乙"} and recovered == 2)
        result.update(measurement_valid=bool(valid), end_to_end=bool(answered) if valid else None,
            facts_required=2, facts_recovered=recovered, archive_verified=archive_ok, seed_hash=_digest(original),
            pressure=pressure, body_replacements=body_count, event_replacements=event_count, summary_calls=n,
            summary_usage=_usage(summary), worker_usage=_usage(worker), readbacks=len(raw["readbacks"]))
    return result


async def run_ablation_arm(mode, case_id, arm, model, folder):
    if case_id not in ablation_ids(mode) or arm not in ARMS[mode]:
        raise ValueError("unknown ablation case or arm")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    model = model.model_copy(update={"streaming": False, "disable_streaming": True, "cache": False})
    raw = await (_tools if mode == "tools" else _memory)(case_id, arm, model, folder)
    write_json(folder / "observations.json", raw)
    return _score(mode, case_id, arm, folder, raw)


def verify_ablation_arm(mode, case_id, arm, folder, row):
    """Regrade the archived wire responses, runtime events and seeded task evidence."""
    folder = Path(folder)
    try:
        raw = _load(folder / "observations.json")
        if mode == "tools" and raw["route"] != _load(folder.parent / f"{case_id}-route.json"):
            raise ValueError("route differs from shared decision")
        if case_id not in ablation_ids(mode) or arm not in ARMS[mode]:
            raise ValueError("case or arm mismatch")
        grade = _score(mode, case_id, arm, folder, raw)
        if any(row.get(k) != v for k, v in grade.items()):
            raise ValueError("row differs from observed evidence")
    except (OSError, KeyError, IndexError, TypeError) as error:
        raise ValueError("incomplete ablation evidence") from error
