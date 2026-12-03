"""Scripted OpenAI-compatible responses for container plumbing tests; no provider or quality measurement."""
import json
import re

import httpx

from .paired_ablations import _code, _tool_case


def scripted_probe_reply(case_id, request, *, wrong_first=False, multigrants=False):
    """Return an httpx mock response. Exercise both successful and denied selections through real middleware."""
    payload = json.loads(request.content)
    tools = [t["function"]["name"] for t in payload.get("tools", [])]
    messages = payload["messages"]
    content, name, args = "", None, {}
    if tools == ["start_task"]:
        name = "start_task"
        required, question = _tool_case(case_id)
        grant = dict(name=required, actions=[] if required == "read_note" else ["read"])
        args = dict(agent="research" if required == "read_note" else "learning", key="read", task=question,
                    expected_output="给出审核后的样本码", tool_scope=[grant] * (2 if multigrants else 1))
    elif case_id.startswith("M"):
        # Read facts from messages visible to this model call, including earlier summaries.
        text = "\n".join(m["content"] or "" for m in messages)
        facts = dict(re.findall(r"([甲乙])组最终审核通过的样本码：([0-9A-F]{9})", text))
        if not tools:
            content = "。".join(k + "组最终审核通过的样本码：" + v for k, v in facts.items()) or "已审阅日常归档记录。"
        else:
            content = json.dumps(facts, ensure_ascii=False)
    else:
        required, _ = _tool_case(case_id)
        if wrong_first and len(tools) == 25 and not any(m["role"] == "tool" for m in messages):
            name, args = "write_note", dict(action="create", title="invalid", content="bad", operation_key="not-authorized")
        elif not any(m["role"] == "tool" and _code(case_id, "final") in m["content"] for m in messages):
            name = required
            args = {"note_id": "paired-" + case_id} if required == "read_note" else {"action": "read", "record_id": 1}
        else:
            content = _code(case_id, "final")
    msg = {"role": "assistant", "content": content}
    if name:
        msg["tool_calls"] = [dict(id=f"c-{len(messages)}", type="function",
            function=dict(name=name, arguments=json.dumps(args, ensure_ascii=False)))]
    return httpx.Response(200, json=dict(id="fixture", object="chat.completion", created=1, model=payload["model"],
        choices=[dict(index=0, message=msg, finish_reason="tool_calls" if name else "stop")],
        usage=dict(prompt_tokens=111, completion_tokens=9, total_tokens=120)))
