# Remove RSI Strategy Architecture Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the runtime strategy-iteration, training, promotion, rollback, replay-snapshot, CLI, and frontend surfaces while preserving the current baseline dialogue behavior, Agent Skills, reliable resume, usage accounting, and non-RSI workbench features.

**Architecture:** Move the three currently active baseline prompt rules into a deterministic `agent_core.dialogue_policy` module with the same content hash. Production chat reads this static snapshot and no longer imports `companion_harness.rsi`. The workbench becomes a pure project-management service, and strategy-specific evaluation code is retired after generic evaluators migrate to the static policy provider.

**Tech Stack:** Python 3.11, unittest, FastAPI, vanilla JavaScript/HTML, SQLite-backed durable checkpoints.

---

### Task 1: Static Dialogue Policy and Production Chat Cutover

**Files:**
- Create: `agent_core/dialogue_policy.py`
- Modify: `companion_harness/request_pipeline.py`
- Create: `learning_eval/tests/test_strategy_removal.py`

- [x] **Step 1: Write failing tests**

Add tests that require `static_policy_snapshot()` to return the current three baseline strings, a deterministic `v-<sha256>` identity, and fresh dictionaries that callers cannot mutate globally. Add a source-level assertion that `request_pipeline.py` no longer imports `.rsi` or constructs `StrategyStore`.

- [x] **Step 2: Run tests and verify RED**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_strategy_removal
```

Expected: failure because `agent_core.dialogue_policy` does not yet exist and production still imports RSI.

- [x] **Step 3: Implement the static provider and cut over chat**

Create an immutable source policy with these exact values:

```python
DEFAULT_DIALOGUE_POLICY = {
    "teaching": "按学习者已有知识解释问题；先用生活例子，再介绍术语，给出少量步骤并检查理解。",
    "retrieval": "需要资料时先检索当前用户允许的笔记；依据实际检索结果回答并标明来源。资料不足时说明未知。",
    "expression": "保持当前角色的语气，清楚区分事实、推测和建议。尊重会话、角色与用户的记忆边界，未经授权不写入。",
}
```

Expose `validate_dialogue_policy`, `dialogue_policy_hash`, and `static_policy_snapshot`. Preserve the old `v-<hash>` identifier shape and the exact hash of the baseline content. Replace `strategy_snapshot()` in the request pipeline with this provider while keeping the existing request/result shape and durable `configuration.strategy` key for old checkpoint compatibility.

- [x] **Step 4: Run tests and verify GREEN**

Run the new tests plus existing request-pipeline and Skill binding tests.

---

### Task 2: Remove Per-Request Strategy Replay Snapshot

**Files:**
- Modify: `companion_harness/request_accounting.py`
- Modify: `learning_eval/tests/test_strategy_removal.py`
- Delete later: `companion_harness/rsi/pre_snapshot.py`

- [x] **Step 1: Write a failing request-accounting test**

Wrap a minimal request in `account_request`, then assert the request folder contains usage/result evidence but does not contain `pre_state.json` and never emits `pre_snapshot_failed`.

- [x] **Step 2: Run and verify RED**

Expected: the current wrapper creates `pre_state.json` or attempts the RSI import.

- [x] **Step 3: Remove the implicit capture from normal chat**

Delete the `rsi.pre_snapshot.capture_pre_state` block. Do not change durable job configuration, graph checkpoints, tool receipts, or write reconciliation.

- [x] **Step 4: Run and verify GREEN**

Run request accounting, cancellation, interruption, and resume tests.

---

### Task 3: Remove Strategy Backend from the Workbench

**Files:**
- Modify: `companion_harness/service.py`
- Modify: `learning_eval/tests/test_strategy_removal.py`
- Modify: `learning_eval/tests/test_fastapi_web.py`
- Modify: `learning_eval/tests/test_fastapi_entrypoint.py`

- [x] **Step 1: Write failing backend tests**

Require `HarnessService.state()` to work when imports under `companion_harness.rsi` are blocked. Assert state no longer exposes `rsi`, `training_job`, `latest_incremental`, `latest_trace_analysis`, or `idle_optimization`. Assert retired actions such as `optimize`, `train`, `rollback`, `failure`, `rsi_reports`, and trace-case strategy actions are rejected without constructing an RSI controller. Verify an ordinary workbench action still works.

- [x] **Step 2: Run and verify RED**

Expected: current `state()` and `action()` import and instantiate `RSIController` unconditionally.

- [x] **Step 3: Remove RSI worker, state, and actions**

Remove idle-worker setup and all strategy-specific branches. Keep workspace selection, run history, materials, notes, memory, learning records, shared library, downloads, and uploads intact. Reject retired action names with a clear `ValueError('策略迭代功能已移除')` before generic action processing.

- [x] **Step 4: Run and verify GREEN**

Run workbench service and FastAPI tests.

---

### Task 4: Remove Frontend Strategy Surfaces

**Files:**
- Modify: `web/harness.html`
- Modify: `web/harness.js`
- Modify: `web/app-navigation.js`
- Modify: `web/index.html`
- Modify: `web/run-view.js`
- Modify/Create tests under: `learning_eval/tests/`

- [x] **Step 1: Write failing structural UI tests**

Assert there is no `data-tab="rsi"`, no `id="rsi"`, no navigation entry for `rsi`, and no calls to `optimize`, `idle_optimization`, `rollback`, or `rsi_reports`. Assert the workbench navigation still includes trace, knowledge, shared library, memory, and learning.

- [x] **Step 2: Run and verify RED**

Expected: current HTML and JavaScript still expose the complete strategy page.

- [x] **Step 3: Remove UI and update labels**

Delete the strategy tab, forms, rendering state, handlers, and navigation route. Change user-facing labels from “知识、记忆与策略管理” to “知识、记忆与运行管理”, and change trace explanations from “策略版本” to “固定提示配置” only where a compatibility identifier is still logged.

- [x] **Step 4: Run and verify GREEN**

Run app navigation, layout, FastAPI web, and browser-oriented structural tests.

---

### Task 5: Migrate Generic Evaluators and Retire RSI Code

**Files:**
- Modify: `learning_eval/ablation.py`
- Modify: `learning_eval/business.py`
- Modify: `learning_eval/memory_journey.py`
- Modify: `learning_eval/resume_experiment.py`
- Modify: `learning_eval/teaching_compare.py`
- Modify: `learning_eval/__main__.py`
- Modify: `README.md`
- Delete: `companion_harness/rsi/`
- Delete: `companion_harness/rsi_service.py`
- Delete: `learning_eval/incremental_flow_probe.py`
- Delete: `learning_eval/rsi_evidence_probe.py`
- Delete: `learning_eval/rsi_fresh_probe.py`
- Delete: `learning_eval/rsi_full_probe.py`
- Delete: `learning_eval/rsi_learning_compare.py`
- Delete: `learning_eval/rsi_practice_snapshot_probe.py`
- Delete: `learning_eval/rsi_trace_replay_probe.py`
- Delete: `learning_eval/trace_analysis_probe.py`
- Delete: `learning_eval/trace_cases.py`
- Delete: `learning_eval/tests/test_agent_evolution.py`
- Delete: `learning_eval/tests/test_collaboration_eval.py`
- Delete: `learning_eval/tests/test_incremental_flow.py`
- Delete: `learning_eval/tests/test_optimization_budget.py`
- Delete: `learning_eval/tests/test_replay_judge.py`
- Delete: `learning_eval/tests/test_rsi_cost.py`
- Delete: `learning_eval/tests/test_rsi_incremental_plan.py`
- Delete: `learning_eval/tests/test_rsi_trace_analysis.py`
- Delete: `learning_eval/tests/test_trace_snapshot.py`

- [x] **Step 1: Extend failing structural tests**

Assert production and retained generic evaluators have no imports from `companion_harness.rsi`, the `learning_eval rsi` CLI route is absent, and the retired module paths do not exist.

- [x] **Step 2: Run and verify RED**

Expected: generic evaluators, CLI, README, and strategy-only files still reference RSI.

- [x] **Step 3: Migrate and delete**

Replace `DEFAULT_POLICY`, `policy_hash`, `validate_policy`, and fixed `StrategyStore` usage with `agent_core.dialogue_policy`. Move any still-needed read-sequence diagnostic into a neutral `learning_eval` helper before deleting its RSI source. Remove strategy-only CLI and README instructions. Delete the files listed in this task using `apply_patch`; do not delete `data/harness/rsi` automatically. Leave the existing data directory as read-only historical evidence.

- [x] **Step 4: Verify no retained runtime import remains**

Run:

```powershell
rg -n "companion_harness\.rsi|from \.rsi|rsi_service|strategy_snapshot" agent_core companion_harness app_runtime.py web_api learning_eval --glob "*.py"
```

Expected: no production or retained generic-evaluation import; historical Markdown may still describe old work.

---

### Task 6: Integrated Verification and Course Note

**Files:**
- Create: next numbered lesson under `docs/lessons/`
- Copy after approval: same new lesson to `E:\Obsidian资料库\测试资料库\项目2 桌宠学习陪伴`

- [x] **Step 1: Run focused regression suites**

Cover static policy, request accounting, resume, Skills, workbench/API, navigation, and web layout.

- [x] **Step 2: Run broad discovery where practical**

Separate pre-existing environment failures or long-running browser tests from regressions caused by this change.

- [x] **Step 3: Validate source and frontend structure**

Run `py_compile`, `git diff --check`, source import scans, and JavaScript syntax checks for edited files.

- [x] **Step 4: Write the beginner course note**

Explain the before/after architecture, exact data flow, checkpoint compatibility, removed modules, frontend changes, tests and actual results, exercises, and current limitations. Clearly distinguish static prompt rules from task-specific Agent Skills.

