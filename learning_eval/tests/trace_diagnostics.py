"""Neutral execution-trace diagnostics shared by retained learning evaluators."""

from __future__ import annotations

import json
import re
import unicodedata

from agent_core.tool_repeat import READS, READ_ACTIONS


def _sanitize_text(value: str, *, limit: int = 1200) -> str:
    """Redact common secrets and personal data before writing trace excerpts."""
    if not isinstance(value, str):
        raise TypeError("待诊断的轨迹字段必须是字符串")
    value = unicodedata.normalize("NFKC", value[: limit * 2])
    patterns = (
        r"(?i)\b(?:sk-|ghp_|gho_)[A-Za-z0-9_-]{8,}",
        r"(?i)\bBearer\s+\S+",
        r"(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b",
        r"(?i)\b[A-Z]:[\\/][^\s，。；]+",
        r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)",
        r"(?i)\"?(?:api[_ -]?key|password|secret|token)\"?\s*[:=]\s*\"?[^\s,;，；\"}]+\"?",
    )
    for pattern in patterns:
        value = re.sub(pattern, "[已隐去]", value)
    return "".join(char for char in value if ord(char) >= 32 or char in "\n\t")[:limit].strip()


def analyze_read_sequence(request_id, events):
    """Classify exact repeated reads without guessing whether they were unnecessary."""
    reads, latest, latest_target, pending = [], {}, {}, {}
    for index, event in enumerate(events):
        kind, name = event.get("event"), event.get("tool", "")
        args = event.get("arguments") if isinstance(event.get("arguments"), dict) else {}
        identifier = f"{request_id}:E{index + 1}"
        if kind == "tool_started" and (name in READS or args.get("action") in READ_ACTIONS.get(name, ())):
            key = json.dumps([name, args], ensure_ascii=False, sort_keys=True, default=str)
            prior = latest.get(key)
            target = next(
                (
                    (field, args[field])
                    for field in ("note_id", "archive_id", "document_id", "record_id")
                    if isinstance(args.get(field), str) and args[field]
                ),
                None,
            )
            row = {
                "event_id": identifier,
                "tool": name,
                "agent": event.get("agent") or "unknown",
                "arguments": _sanitize_text(
                    json.dumps(args, ensure_ascii=False, sort_keys=True, default=str), limit=700
                ),
                "tool_call_id": event.get("tool_call_id"),
                "result": "pending",
                "classification": "first_read",
                "reason": "首次观察到该精确读取请求。",
            }
            if prior:
                row["_prior"] = dict(prior)
                row["prior_event_id"] = prior["event_id"]
                row["classification"] = "unknown"
                row["reason"] = "已有相同读取；需要核对前次结果、资料版本及任务交接。"
            elif target and target in latest_target:
                row.update(
                    prior_event_id=latest_target[target]["event_id"],
                    classification="related_target",
                    reason="读取参数不同但明确指向同一编号；需要核对范围、前次结果和交接。",
                )
            reads.append(row)
            latest[key] = row
            if target:
                latest_target[target] = row
            if row["tool_call_id"]:
                pending[row["tool_call_id"]] = row
        elif kind == "tool_read_shared" and event.get("tool_call_id") in pending:
            pending[event["tool_call_id"]]["shared_inflight"] = True
        elif kind in ("tool_finished", "tool_failed", "tool_rejected") and event.get("tool_call_id") in pending:
            row = pending.pop(event["tool_call_id"])
            row["result_event_id"] = identifier
            row["result"] = (
                "rejected"
                if kind == "tool_rejected"
                else (
                    "error"
                    if kind == "tool_failed" or event.get("status") in ("error", "failed")
                    else event.get("status", "unknown")
                )
            )
            if event.get("reason_code"):
                row["reason_code"] = event["reason_code"]
            preview = event.get("result_preview")
            try:
                data = json.loads(preview) if isinstance(preview, str) else (preview or {})
            except (ValueError, TypeError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            row["version"] = data.get("version") or data.get("content_sha256")
            row["truncated"] = data.get("truncated")
            prior = row.pop("_prior", None)
            if row.get("shared_inflight"):
                row.update(
                    classification="shared_inflight",
                    reason="复用了同轮正在进行的读取，未再次执行底层读取。",
                )
            elif prior:
                if prior["result"] in ("error", "rejected"):
                    row.update(
                        classification="retry_after_failure",
                        reason="前次读取失败或被拒绝；本次是后续尝试。",
                    )
                elif prior["result"] != "success":
                    row.update(classification="unknown", reason="前次读取结果未确认，可能是并发调用。")
                elif prior.get("truncated") is True:
                    row.update(
                        classification="prior_incomplete",
                        reason="前次结果被截断，本次可能用于读取完整资料。",
                    )
                elif row.get("version") and prior.get("version") and row["version"] != prior["version"]:
                    row.update(classification="changed_data", reason="两次读取的资料版本不同。")
                elif row.get("version") and row["version"] == prior.get("version"):
                    row.update(
                        classification="suspected_duplicate",
                        reason="两次读取的目标与版本一致；需核对任务需求和交接是否包含完整资料。",
                    )
    for row in reads:
        row.pop("_prior", None)
    return reads
