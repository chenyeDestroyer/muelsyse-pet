"""Prespecified accounting for the paired Harbor benchmark (one row per case and arm)."""
import json
from decimal import Decimal, ROUND_CEILING
from pathlib import Path


ARMS = {"calibrate": ("single", "multi"), "compare": ("single", "multi"),
        "tools": ("one", "all25"), "memory": ("two_stage", "event_only")}
CONFIG = json.loads(Path(__file__).with_name("paired_config.json").read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def fraction(n, d):
    return {"numerator": n, "denominator": d, "value": n / d if d else None}


def calibration_exclusions(row):
    reasons = []
    if row.get("end_to_end") is not True:
        reasons.append("not_passed")
    if not row.get("usage_complete") or type(row.get("total_tokens")) is not int or row["total_tokens"] <= 0:
        reasons.append("usage_missing")
    trace = row.get("trace", {})
    for key in ("repeated_calls", "invalid_calls", "known_unparseable_tool_proposals",
                "dispatch_errors", "no_progress_events", "repeated_failed_calls",
                "same_write_arguments_new_key", "unsuccessful_calls"):
        if trace.get(key) != 0:
            reasons.append(key)
    if not trace.get("attempts"):
        reasons.append("no_tool_evidence")
    return reasons


def budget_from_calibration(rows, cases, model, source_id):
    index = {(r["case_id"], r["arm"]): r for r in rows}
    if len(index) != len(rows) or set(index) != {(c,a) for c in cases for a in ARMS["calibrate"]}:
        raise ValueError("共同预算需要完整的双臂长任务校准记录")
    included, excluded = [], []
    for (cid, arm), row in index.items():
        why = calibration_exclusions(row)
        entry = {"case_id": cid, "arm": arm, "total_tokens": row.get("total_tokens")}
        if why:
            excluded.append({**entry, "reasons": why})
        else:
            included.append(entry)
    if {r["arm"] for r in included} != set(ARMS["calibrate"]):
        raise ValueError("至少一个架构缺少通过验收且轨迹干净的长任务，无法产生共同预算")
    maximum = max(r["total_tokens"] for r in included)
    multiplier = Decimal(CONFIG["calibration_multiplier"])
    return {"model": model, "source_id": source_id, "calibration_cases": list(cases),
            "max_clean_tokens": maximum, "multiplier": str(multiplier),
            "max_total_tokens": int((maximum * multiplier).to_integral_value(rounding=ROUND_CEILING)),
            "included": included, "excluded": excluded}


def finish_batch(mode, case_ids, rows, out_dir, *, source_id, model):
    """Keep missing trials in planned denominators. Refuse duplicate/foreign rows."""
    cases = list(case_ids)
    out = Path(out_dir)
    arms = ARMS[mode]
    expected = {(cid, a) for cid in cases for a in arms}
    indexed = {(r["case_id"], r["arm"]): r for r in rows}
    if len(indexed) != len(rows) or set(indexed) - expected or len(set(cases)) != len(cases):
        raise ValueError("unexpected or duplicate paired trial")
    report = {"mode": mode, "model": model, "source_id": source_id, "planned": len(expected),
              "returned": len(rows), "missing": sorted(expected-set(indexed)), "groups": {}}
    if mode in ("compare", "calibrate"):
        from .paired_cases import get_case
        groups = {"short": [c for c in cases if get_case(c)["group"] == "short"],
                  "long": [c for c in cases if get_case(c)["group"] == "long"],
                  "multi_span": [c for c in cases if get_case(c)["multi_span"]]}
    else:
        groups = {mode: cases}
    for group, members in groups.items():
        if not members:
            continue
        results = report["groups"][group] = {}
        matched = [c for c in members if all(indexed.get((c, a), {}).get("measurement_valid") is True
                                              for a in arms)] if mode in ("tools", "memory") else []
        for arm in arms:
            sample = [indexed.get((c, arm), {}) for c in members]
            results[arm] = {
                "end_to_end": fraction(sum(r.get("end_to_end") is True for r in sample), len(sample)),
                "budget_terminated": fraction(sum(r.get("budget_terminated") is True for r in sample), len(sample)),
                "unknown": sum(r.get("end_to_end") is None for r in sample),
            }
            if mode in ("tools","memory"):
                results[arm].update(ablation_metrics(mode, sample))
                results[arm]["paired_only"] = ablation_metrics(mode, [indexed[(c,arm)] for c in matched])
    write_json(out / "summary.json", report)
    write_json(out / "rows.json", rows)
    write_readable_report(out, report)
    if mode == "calibrate":
        from .paired_cases import case_ids as catalog
        if set(cases) == set(catalog("calibrate")):
            write_json(out / "budget.json", budget_from_calibration(rows, cases, model, source_id))
    return report


def write_readable_report(out, report):
    def pct(stat):
        if stat["value"] is None:
            return "—"
        return f'{stat["value"]:.1%} ({stat["numerator"]}/{stat["denominator"]})'
    lines = ["# Harbor 配对评测", "",
             f'实验 `{report["mode"]}` · 模型 `{report["model"]}` · 已核验 {report["returned"]}/{report["planned"]} 次', ""]
    if report["mode"] in ("calibrate", "compare"):
        lines += ["| 场景 | 架构 | 端到端成功率 | 预算终止率 | 无法判定数 |",
                  "|---|---|---:|---:|---:|"]
        labels = {"short":"短任务", "long":"长任务", "multi_span":"跨跨度（长任务子集）"}
        for group, arms in report["groups"].items():
            for arm, row in arms.items():
                name = "ReAct" if arm == "single" else "Supervisor–Worker"
                lines.append(f'| {labels[group]} | {name} | {pct(row["end_to_end"])} | {pct(row["budget_terminated"])} | {row["unknown"]} |')
    else:
        tools = report["mode"] == "tools"
        measure, key = ("工具选错率", "wrong_tool_rate") if tools else ("原始事实找回率", "evidence_recall")
        lines += [f"| 实验臂 | 两边均可测/计划题 | 平均每次模型输入 Token | {measure} |",
                  "|---|---:|---:|---:|"]
        for arm, row in report["groups"][report["mode"]].items():
            paired = row["paired_only"]
            mean = paired["mean_prompt_tokens"]["value"]
            lines.append(f'| {arm} | {paired["valid_cases"]}/{row["planned_cases"]} | '
                         + ("—" if mean is None else f"{mean:,.1f}") + f' | {pct(paired[key])} |')
        if report["mode"] == "memory":
            lines += ["","| 压缩策略 | 平均每题总 Token（含摘要） | 平均回读次数 |","|---|---:|---:|"]
            for arm, row in report["groups"]["memory"].items():
                values = [row["paired_only"][k]["value"] for k in ("mean_total_tokens_per_case","mean_readbacks")]
                lines.append("| " + arm + " | " + " | ".join("—" if v is None else f"{v:,.1f}" for v in values) + " |")
    lines += ["", "逐题的模型轨迹链接在同目录 rows.json 的 trace_url。基础设施错误见 infrastructure-errors.json。"]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def ablation_metrics(mode, rows):
    valid = [r for r in rows if r.get("measurement_valid") is True]
    def pooled(numerator, denominator):
        return fraction(sum(r[numerator] for r in valid), sum(r[denominator] for r in valid))
    result = {"valid_cases": len(valid), "planned_cases": len(rows)}
    if mode == "tools":
        result.update(mean_prompt_tokens=pooled("prompt_tokens", "model_calls"),
                      wrong_tool_rate=pooled("wrong_tools", "tool_selections"))
    else:
        result.update(evidence_recall=pooled("facts_recovered", "facts_required"),
                      mean_prompt_tokens=pooled("prompt_tokens", "model_calls"),
                      mean_total_tokens_per_case=fraction(sum(r["total_tokens"] for r in valid), len(valid)),
                      mean_readbacks=fraction(sum(r["readbacks"] for r in valid), len(valid)),
                      summarizer_tokens=sum(r["summary_usage"]["prompt_tokens"] + r["summary_usage"]["output_tokens"] for r in valid))
    return result
