"""Freeze and aggregate Agent Skill attribution without duplicating model calls."""

from __future__ import annotations

from contextvars import ContextVar
from copy import deepcopy


CURRENT_SKILL_SESSION = ContextVar("request_skill_session", default=None)
CURRENT_MODEL_SKILL_METADATA = ContextVar("model_skill_metadata", default=None)
_TERMINAL = ("completed", "failed", "cancelled", "interrupted")


def capture_skill_manager(manager):
    """Expose the request-local manager to the accounting exit, including exceptions."""
    session = CURRENT_SKILL_SESSION.get()
    if isinstance(session, dict):
        session["manager"] = manager


def model_skill_metadata(manager, *, phase, task_id=None):
    """Return immutable call-start attribution for supervisor, child, or single model."""
    metadata = {"phase": str(phase)}
    tasks = getattr(manager, "tasks", {}) or {}
    if task_id:
        task = tasks.get(task_id, {}) or {}
        skill_id = task.get("skill_id")
        if skill_id:
            metadata.update(
                skill_ids=[str(skill_id)],
                skill_versions={str(skill_id): str(task.get("skill_content_sha256") or "")},
            )
        else:
            metadata.update(skill_ids=[], skill_versions={})
        versions = {**metadata.get("skill_versions", {}), **task.get("skill_versions", {}), **task.get("read_skill_versions", {})}
        metadata.update(skill_ids=list(versions), skill_versions=versions)
        metadata["task_id"] = str(task_id)
        return metadata
    runtime = getattr(manager, "skill_runtime", None)
    ids = list(runtime.active_ids()) if runtime is not None else []
    versions = runtime.versions() if runtime is not None else {}
    if not ids and phase in ("supervisor", "single") and runtime is not None:
        metadata["phase"] = "skill_routing"
    metadata["skill_ids"] = ids
    metadata["skill_versions"] = {
        skill_id: str(versions.get(skill_id) or "") for skill_id in metadata["skill_ids"]
    }
    return metadata


def _dedupe(details, fallback_request_id=""):
    rows = {}
    for raw in details or ():
        if not isinstance(raw, dict):
            continue
        row = deepcopy(raw)
        request_id = str(row.get("request_id") or fallback_request_id or "")
        call_id = str(row.get("call_id") or row.get("id") or "")
        if not call_id:
            continue
        row["request_id"], row["call_id"] = request_id, call_id
        key = (request_id, call_id)
        old = rows.get(key)
        if old is None:
            rows[key] = row
            continue
        old_rank = (old.get("status") in _TERMINAL, bool(old.get("usage_complete")))
        new_rank = (row.get("status") in _TERMINAL, bool(row.get("usage_complete")))
        if new_rank > old_rank:
            rows[key] = row
    return list(rows.values())


def _summary(rows, *, additive=True, ledger_complete=True):
    rows = list(rows)
    status_counts = {status: 0 for status in _TERMINAL}
    input_tokens = output_tokens = total_tokens = missing = 0
    duration_ms = 0.0
    cost_known = True
    cost = 0.0
    refs = []
    for row in rows:
        status = row.get("status")
        if status in status_counts:
            status_counts[status] += 1
        usage = row.get("usage")
        complete = bool(row.get("usage_complete")) and isinstance(usage, dict)
        if complete:
            input_tokens += int(usage.get("input_tokens", 0))
            output_tokens += int(usage.get("output_tokens", 0))
            total_tokens += int(usage.get("total_tokens", 0))
        else:
            missing += 1
        value = row.get("duration_ms")
        if type(value) in (int, float):
            duration_ms += value
        value = row.get("cost")
        if type(value) in (int, float) and value >= 0:
            cost += value
        else:
            cost_known = False
        refs.append({"request_id": row.get("request_id", ""), "call_id": row["call_id"]})
    token_complete = missing == 0
    accounting_complete = token_complete and bool(ledger_complete)
    return {
        "call_refs": refs,
        "calls": len(rows),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
        "missing_calls": missing,
        "token_complete": token_complete,
        "accounting_complete": accounting_complete,
        "complete": accounting_complete,
        "duration_ms": round(duration_ms, 3),
        "cost": round(cost, 10) if cost_known else None,
        "cost_complete": cost_known and bool(ledger_complete),
        "status_counts": status_counts,
        "additive": bool(additive),
    }


def _skill_status(tasks, request_status, stop_reason):
    statuses = {str(item.get("status") or "") for item in tasks}
    completions = {str(item.get("completion") or "") for item in tasks}
    if request_status == "cancelled" or "cancelled" in statuses:
        return "cancelled"
    if request_status == "failed" or statuses.intersection({"failed", "error"}):
        return "failed"
    if (stop_reason in {"awaiting_input", "awaiting_user", "plan_question_waiting"}
            or "awaiting_user" in completions):
        return "awaiting_input"
    if statuses.intersection({"queued", "running", "interrupted", "blocked", "partial"}):
        return "incomplete"
    if tasks and statuses <= {"success", "completed"} and request_status == "completed":
        return "completed"
    if tasks:
        return "incomplete"
    return "activated_not_started"


def build_skill_accounting(usage_snapshot, skill_snapshot, task_outcomes,
                           request_status, stop_reason):
    """Partition unique physical calls into additive buckets and Skill views."""
    usage_snapshot = usage_snapshot if isinstance(usage_snapshot, dict) else {}
    rows = _dedupe(usage_snapshot.get("details", ()), usage_snapshot.get("request_id", ""))
    ledger_complete = (usage_snapshot.get("journal_complete", True) is True
                       and not usage_snapshot.get("issues"))
    active = (skill_snapshot or {}).get("active_skills", {}) if isinstance(skill_snapshot, dict) else {}
    tasks = [item for item in (task_outcomes or ()) if isinstance(item, dict)]
    skill_ids = set(active)
    for item in tasks:
        skill_ids.update(item.get("skill_ids") or ([item["skill_id"]] if item.get("skill_id") else []))
        skill_ids.update(item.get("read_skill_versions", {}))
    for row in rows:
        ids = row.get("skill_ids") if isinstance(row.get("skill_ids"), (list, tuple, set)) else []
        skill_ids.update(str(item) for item in ids if isinstance(item, str) and item)

    routing, non_skill, shared = [], [], []
    exclusive = {skill_id: [] for skill_id in skill_ids}
    all_attempts = {skill_id: [] for skill_id in skill_ids}
    for row in rows:
        raw_ids = row.get("skill_ids")
        raw_ids = raw_ids if isinstance(raw_ids, (list, tuple, set)) else ()
        ids = list(dict.fromkeys(
            item for item in raw_ids if isinstance(item, str) and item
        ))
        if not ids:
            (routing if row.get("phase") == "skill_routing" else non_skill).append(row)
        elif len(ids) == 1:
            exclusive.setdefault(ids[0], []).append(row)
            all_attempts.setdefault(ids[0], []).append(row)
        else:
            shared.append(row)
            for skill_id in ids:
                all_attempts.setdefault(skill_id, []).append(row)

    skill_runs = []
    for skill_id in sorted(skill_ids):
        meta = active.get(skill_id, {}) if isinstance(active, dict) else {}
        related_tasks = [item for item in tasks if skill_id in (item.get("skill_ids") or [item.get("skill_id")]) or skill_id in item.get("read_skill_versions", {})]
        version_hash = str(meta.get("content_sha256") or "")
        if not version_hash:
            version_hash = next((str((row.get("skill_versions") or {}).get(skill_id) or "")
                                 for row in all_attempts.get(skill_id, [])
                                 if (row.get("skill_versions") or {}).get(skill_id)), "")
        skill_runs.append({
            "skill_id": skill_id,
            "version": str(meta.get("version") or ""),
            "content_sha256": version_hash,
            "status": _skill_status(related_tasks, request_status, stop_reason),
            "task_ids": [str(item["task_id"]) for item in related_tasks if item.get("task_id")],
            "exclusive_usage": _summary(exclusive.get(skill_id, []), ledger_complete=ledger_complete),
            "shared_usage_refs": _summary(
                [row for row in shared if skill_id in (row.get("skill_ids") or [])],
                ledger_complete=ledger_complete,
            )["call_refs"],
            "all_attempt_usage": _summary(all_attempts.get(skill_id, []), additive=False,
                                          ledger_complete=ledger_complete),
        })

    result = {
        "routing_usage": _summary(routing, ledger_complete=ledger_complete),
        "non_skill_usage": _summary(non_skill, ledger_complete=ledger_complete),
        "shared_usage": _summary(shared, ledger_complete=ledger_complete),
        "skill_runs": skill_runs,
        "attributed_usage": _summary(rows, ledger_complete=ledger_complete),
    }
    return result


def session_accounting(usage_snapshot, request_status, stop_reason):
    """Build accounting from the manager captured before a normal or exceptional exit."""
    session = CURRENT_SKILL_SESSION.get()
    manager = session.get("manager") if isinstance(session, dict) else None
    if manager is None:
        return build_skill_accounting(usage_snapshot, {}, [], request_status, stop_reason)
    runtime = getattr(manager, "skill_runtime", None)
    skill_snapshot = runtime.snapshot() if runtime is not None else {}
    try:
        from .results import task_outcomes
        tasks = task_outcomes(manager)
    except Exception:
        tasks = []
    return build_skill_accounting(usage_snapshot, skill_snapshot, tasks, request_status, stop_reason)
