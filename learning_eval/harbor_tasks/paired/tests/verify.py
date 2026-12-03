"""Reopen each arm's business evidence after the solution process has exited."""
import json
import os
from pathlib import Path
from uuid import UUID

from learning_eval.paired_metrics import ARMS
from learning_eval.paired_trial import arm_order


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def verify():
    mode, cid = os.environ["PAIRED_MODE"], os.environ["PAIRED_CASE"]
    root = Path("/logs/artifacts/episode")
    rows = read(root / "rows.json")
    assert Path("/app/paired-source-id").read_text(encoding="ascii") == os.environ["PAIRED_SOURCE_ID"]
    assert not any(os.getenv(k) for k in ("FALLBACK_API_KEY", "OPENAI_API_KEY", "LANGSMITH_API_KEY"))
    assert [r["arm"] for r in rows] == arm_order(mode, cid)
    assert len({UUID(r["trace_id"]) for r in rows}) == len(ARMS[mode])
    for row in rows:
        arm = row["arm"]
        assert (row["case_id"], row["model"]) == (cid, os.environ["PAIRED_MODEL"])
        assert row["tracing_mode"] == ("local" if os.environ["PAIRED_SMOKE"] == "1" else "langsmith")
        if row["tracing_mode"] == "langsmith":
            assert row["trace_url"]
        if mode in ("tools", "memory"):
            from learning_eval.paired_ablations import verify_ablation_arm
            verify_ablation_arm(mode, cid, arm, root / arm, row)
            continue
        from learning_eval.paired_cases import get_case, grade
        from learning_eval.trajectory_metrics import trace_metrics
        folder = root / "pair" / arm
        result = read(folder / "result.json")
        budget = read(folder / "episode-budget.json")
        score = grade(get_case(cid), result, folder)
        assert score["checks"] and all(score["checks"].values()), score["checks"]
        assert row["checks"] == score["checks"] and row["failures"] == score["failures"]
        completed = result["status"] == "completed" and not budget["budget_overrun"]
        assert row["end_to_end"] == (score["end_to_end"] if completed else False)
        assert row["seed_hash"] == row["clone_hash"] == result["seed_hash"] == result["clone_hash"]
        assert row["trace"] == trace_metrics(result["events"])
        assert row["group"] == get_case(cid)["group"] and row["multi_span"] == get_case(cid)["multi_span"]
        assert row["model_calls"] == result["usage"]["calls"]
        assert row["usage_complete"] == (result["usage"]["complete"] and not budget["usage_incomplete"]
                                         and result["usage"]["calls"] == budget["calls"])
        assert row["budget_overrun"] == budget["budget_overrun"]
        assert row["budget_stop_reasons"] == budget["stop_reasons"]
        for field in ("total_tokens", "input_tokens", "output_tokens"):
            assert row[field] == result["usage"][field]
        assert row["budget_limit"] == (int(os.environ["PAIRED_BUDGET"]) if mode == "compare" else None)
        assert row["budget_terminated"] == (bool(budget["stop_reasons"].get("estimated_tokens")) and not completed)
    assert rows[0]["seed_hash"] == rows[1]["seed_hash"]
    if mode == "tools":
        assert rows[0]["shared_route_hash"] == rows[1]["shared_route_hash"]
        assert rows[0]["authority"] == rows[1]["authority"]
        assert [r["router_charged_here"] for r in rows] == [True, False]
        if all(r["measurement_valid"] for r in rows):
            assert rows[0]["required_schema_digest"] == rows[1]["required_schema_digest"]
    print("Verified paired trial", mode, cid)


if __name__ == "__main__":
    verify()
