# Agent Skills Progressive Loading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不替换现有主子 Agent、权限、任务依赖、恢复和 usage 账本的前提下，加入三个兼容 Agent Skills 标准的渐进式能力包，并用同模型开关 pilot 验证触发、业务结果和成本。

**Architecture:** 项目注册表只扫描固定 `skills/` 目录的标准 frontmatter；每轮 `SkillRuntime` 把短目录交给自定义 Supervisor，模型调用 `activate_skill` 后才取得正文，并把 `skill_id` 绑定到现有 `start_task`。子 Agent 使用 Deep Agents 0.7.25 的 `skills=`、`StateBackend`、invoke `files`/`pinned_skills`，但业务权限仍取现有 `tool_scope` 交集。用量在模型调用开始时冻结 `skill_ids` 与哈希，最终请求出口统一聚合失败、取消和中断尝试。

**Tech Stack:** Python 3.11、LangChain/LangGraph、Deep Agents 0.7.25、Pydantic、PyYAML、unittest、现有 `learning_eval` 与 MiniMax/OpenAI-compatible 配置。

---

## 文件结构与职责

- `skills/*/SKILL.md`：三个标准能力入口，仅保留命中条件、关键流程和安全边界。
- `skills/material-ingestion/references/quality-rules.md`：只在资料质量核验时读取的细则。
- `agent_core/skill_registry.py`：扫描、frontmatter 校验、资源边界、角色/工具声明和稳定哈希。
- `agent_core/skill_runtime.py`：每轮候选、0～2 个激活、资源读取、任务绑定验证和恢复快照。
- `agent_core/skill_metrics.py`：把唯一物理模型调用投影为 routing、exclusive、shared 和 unattributed 用量。
- `agent_core/coordination.py`：只增加 Skill 控制工具和 `start_task.skill_id`，不重写依赖调度器。
- `agent_core/agents.py`：绑定 Skill 的子 Agent 注入一个虚拟 Skill 包。
- `agent_core/single.py`：单 Agent 注入全部已校验元数据，正文仍由 `read_file` 按需加载。
- `agent_core/delivery.py`、`agent_core/usage.py`：模型调用开始时冻结 Skill 归因。
- `companion_harness/request_pipeline.py`、`companion_harness/request_accounting.py`：创建运行期、公开事件、恢复 schema 和所有出口的最终聚合。
- `learning_eval/skill_pilot.py`：同模型、同预算、Skill 开关的最小真实 pilot。
- `learning_eval/tests/test_agent_skills*.py`：注册、运行时、Deep Agents、成本和恢复回归。
- `learning_eval/docs/tutorial.md`：测试完成后，用有证据的 Agent Skills 条目替换“轨迹驱动策略自进化”简历建议。
- `docs/lessons/lesson 238 Agent Skills渐进式能力加载设计.md`：同一批修改继续更新实际实现、测试结果和限制。

## Task 1：标准 Skill 包、注册表与每轮激活

**Files:**
- Create: `skills/material-ingestion/SKILL.md`
- Create: `skills/material-ingestion/references/quality-rules.md`
- Create: `skills/learning-plan/SKILL.md`
- Create: `skills/practice-feedback-loop/SKILL.md`
- Create: `agent_core/skill_registry.py`
- Create: `agent_core/skill_runtime.py`
- Create: `learning_eval/tests/test_agent_skills.py`

- [ ] **Step 1：先写注册与激活的失败测试**

测试必须直接表达期望 API：

```python
class AgentSkillRegistryTests(unittest.TestCase):
    def test_catalog_does_not_disclose_body_before_activation(self):
        registry = SkillRegistry(SKILLS_ROOT)
        catalog = registry.catalog()
        self.assertEqual({item["skill_id"] for item in catalog}, {
            "material-ingestion", "learning-plan", "practice-feedback-loop"
        })
        self.assertNotIn("instructions", catalog[0])

    def test_activation_is_idempotent_and_limited_to_two(self):
        runtime = SkillRuntime(SkillRegistry(SKILLS_ROOT))
        first = runtime.activate("learning-plan", "用户明确要求制定计划")
        again = runtime.activate("learning-plan", "重复调用")
        self.assertEqual(first["content_sha256"], again["content_sha256"])
        runtime.activate("practice-feedback-loop", "用户还要求阶段练习")
        with self.assertRaisesRegex(SkillActivationError, "最多激活两个"):
            runtime.activate("material-ingestion", "第三个")

    def test_resource_read_blocks_escape_and_requires_activation(self):
        runtime = SkillRuntime(SkillRegistry(SKILLS_ROOT))
        with self.assertRaises(SkillActivationError):
            runtime.read_resource("material-ingestion", "references/quality-rules.md")
        runtime.activate("material-ingestion", "检查资料质量")
        with self.assertRaises(SkillResourceError):
            runtime.read_resource("material-ingestion", "../learning-plan/SKILL.md")
```

- [ ] **Step 2：运行红测并确认因模块尚不存在失败**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_agent_skills
```

Expected: `ModuleNotFoundError: No module named 'agent_core.skill_registry'`。

- [ ] **Step 3：实现最小注册表**

公开接口固定为：

```python
@dataclass(frozen=True)
class SkillDefinition:
    skill_id: str
    description: str
    version: str
    roles: tuple[str, ...]
    allowed_tools: tuple[str, ...]
    body: str
    root: Path
    content_sha256: str

class SkillRegistry:
    def __init__(self, root: Path): ...
    def catalog(self) -> list[dict]: ...
    def get(self, skill_id: str) -> SkillDefinition: ...
    def read_resource(self, skill_id: str, relative_path: str) -> str: ...
    def virtual_files(self, skill_ids: Sequence[str]) -> dict[str, dict]: ...
    def signature(self) -> dict[str, str]: ...
```

校验要求：目录名等于 `name`；名称匹配 `^[a-z0-9]+(?:-[a-z0-9]+)*$`；`description` 非空；`metadata` 所有键值为字符串；`muelsyse.roles` 只含 `ROLE_SPECS`；`allowed-tools` 只接受空格分隔名称；资源只能位于本 Skill 根目录；计算 `SKILL.md` 和引用资源的稳定 SHA-256。

- [ ] **Step 4：实现每轮运行期**

```python
class SkillRuntime:
    MAX_ACTIVE = 2

    def catalog_prompt(self) -> str: ...
    def activate(self, skill_id: str, reason: str) -> dict: ...
    def read_resource(self, skill_id: str, path: str) -> dict: ...
    def validate_task_binding(self, skill_id, role, tool_scope) -> dict | None: ...
    def snapshot(self) -> dict: ...
    def restore_and_verify(self, snapshot: dict) -> None: ...
    def active_ids(self) -> list[str]: ...
    def versions(self) -> dict[str, str]: ...
```

`validate_task_binding` 只验证 Skill 已激活、角色允许、声明工具包含本次 `tool_scope`；它绝不能替代后续角色工具表和用户原文权限校验。

- [ ] **Step 5：编写三个短 Skill 和一个按需 reference**

每个 `SKILL.md` 使用标准头：

```yaml
---
name: learning-plan
description: 当用户明确要求制定、补充、确认、修改、跳转或推进学习计划时使用；普通学习建议不创建计划。
license: Proprietary
compatibility: Designed for muelsyse-pet learning companion runtime.
metadata:
  muelsyse.version: "1"
  muelsyse.roles: "learning,research"
allowed-tools: study_plan document_prepare document_outline document_read_sections document_analysis_submit document_analysis_read
---
```

正文只保留影响决策的流程、依赖和禁止事项；资料质量细则链接到 `references/quality-rules.md`，普通入库不加载它。

- [ ] **Step 6：运行绿测和标准快速校验**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_agent_skills
python C:\Users\16596\.codex\skills\.system\skill-creator\scripts\quick_validate.py skills\material-ingestion
python C:\Users\16596\.codex\skills\.system\skill-creator\scripts\quick_validate.py skills\learning-plan
python C:\Users\16596\.codex\skills\.system\skill-creator\scripts\quick_validate.py skills\practice-feedback-loop
```

Expected: 全部通过，无未完成 scaffold。

- [ ] **Step 7：只提交 Task 1 文件**

```powershell
git add -- agent_core/skill_registry.py agent_core/skill_runtime.py skills learning_eval/tests/test_agent_skills.py
git commit -m "feat: add project skill registry"
```

## Task 2：Supervisor 激活、任务绑定与可靠恢复

**Files:**
- Modify: `agent_core/coordination.py`
- Modify: `agent_core/tool_contracts.py`
- Modify: `agent_core/results.py`
- Modify: `companion_harness/request_pipeline.py`
- Create: `learning_eval/tests/test_skill_task_binding.py`
- Modify: `learning_eval/tests/test_resume_execution.py`

- [ ] **Step 1：写任务绑定和恢复红测**

```python
class SkillTaskBindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_task_requires_active_skill_and_keeps_old_path(self):
        manager = make_manager_with_skills()
        manager.start("research", "普通读取", "legacy", tool_scope=[])
        with self.assertRaisesRegex(ValueError, "尚未激活"):
            manager.start("learning", "制定计划", "plan", skill_id="learning-plan",
                          tool_scope=[{"name": "study_plan", "actions": ["current"]}])

    async def test_same_key_cannot_change_skill(self):
        manager = make_manager_with_skills(active=["learning-plan"])
        manager.start("learning", "读取计划", "same", skill_id="learning-plan",
                      tool_scope=[{"name": "study_plan", "actions": ["current"]}])
        with self.assertRaisesRegex(ValueError, "去重键"):
            manager.start("learning", "读取计划", "same", skill_id=None,
                          tool_scope=[{"name": "study_plan", "actions": ["current"]}])

    async def test_restore_rejects_changed_active_skill_hash(self):
        saved = runtime_snapshot_for("learning-plan")
        mutate_skill_copy("learning-plan")
        with self.assertRaises(JobConflict):
            restored_runtime.restore_and_verify(saved)
```

- [ ] **Step 2：运行红测并确认缺少 schema/校验失败**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_task_binding
```

Expected: `start()` 不接受 `skill_id` 或恢复没有核验哈希。

- [ ] **Step 3：把 Skill 控制工具加入 Supervisor**

`manager_tools()` 在存在 `manager.skill_runtime` 时额外返回：

```python
@tool
async def activate_skill(skill_id: str, reason: str) -> dict:
    result = manager.skill_runtime.activate(skill_id, reason)
    manager.log("skill_activated", **public_activation(result))
    return result

@tool
async def read_skill_resource(skill_id: str, path: str) -> dict:
    result = manager.skill_runtime.read_resource(skill_id, path)
    manager.log("skill_resource_read", skill_id=skill_id, path=path,
                content_sha256=result["content_sha256"])
    return result
```

系统提示只追加 metadata catalog，并明确“匹配时先激活、最多两个、普通问答不激活、Skill 不是授权”。

- [ ] **Step 4：给 `start_task` 和 TaskManager 增加可选绑定**

```python
async def start_task(..., depends_on: list[str] | None = None,
                     skill_id: str | None = None) -> dict:
    return manager.start(..., depends_on=depends_on, skill_id=skill_id)
```

`TaskManager.start()` 在现有 `task_tools()` 校验后调用 `validate_task_binding`，把 `skill_id` 与 `skill_version` 存入任务、去重比较、日志和 `task_outcomes()`。`skill_id=None` 保持完全兼容。

- [ ] **Step 5：把运行期快照纳入 manager durable 状态**

`persist()` 保存：

```python
"skills": self.skill_runtime.snapshot() if self.skill_runtime else {}
```

`restore_durable()` 必须在重新创建任何后台 task 前执行 `restore_and_verify()`。`DurableContext.configure()` 的全局签名只增加 `skills_enabled` 与 `skill_runtime_schema=1`；真正激活 Skill 的哈希由 manager 快照核对，避免未激活 Skill 改动错误阻止恢复。

- [ ] **Step 6：绿测并回归原任务依赖**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_task_binding learning_eval.tests.test_resume_execution learning_eval.tests.test_task_dependencies
```

Expected: 新增测试通过；原 `depends_on`、取消和恢复测试无退化。

- [ ] **Step 7：提交 Task 2**

```powershell
git add -- agent_core/coordination.py agent_core/tool_contracts.py agent_core/results.py companion_harness/request_pipeline.py learning_eval/tests/test_skill_task_binding.py learning_eval/tests/test_resume_execution.py
git commit -m "feat: bind skills to durable tasks"
```

## Task 3：Deep Agents 虚拟 Skill 文件接入

**Files:**
- Modify: `agent_core/agents.py`
- Modify: `agent_core/single.py`
- Create: `learning_eval/tests/test_agent_skills_deepagents.py`

- [ ] **Step 1：写 Deep Agents 参数与隔离红测**

```python
class DeepAgentSkillTests(unittest.IsolatedAsyncioTestCase):
    async def test_bound_child_gets_only_bound_skill(self):
        call = await capture_child_graph(task_skill="learning-plan")
        self.assertEqual(call.factory_kwargs["skills"], ["/skills/project/"])
        self.assertNotIn("pinned_skills", call.factory_kwargs)
        self.assertEqual(call.invoke_state["pinned_skills"], ["learning-plan"])
        self.assertEqual(set(call.invoke_state["files"]), {
            "/skills/project/learning-plan/SKILL.md"
        })

    async def test_unbound_child_has_no_skill_files(self):
        call = await capture_child_graph(task_skill=None)
        self.assertNotIn("skills", call.factory_kwargs)
        self.assertNotIn("files", call.invoke_state)
```

- [ ] **Step 2：运行红测并确认图尚未收到 Skill 状态**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_agent_skills_deepagents
```

Expected: `skills`、`files` 或 `pinned_skills` 缺失。

- [ ] **Step 3：绑定子 Agent 的 StateBackend**

仅当任务有 `skill_id` 时：

```python
from deepagents.backends import StateBackend

graph_options.update(skills=["/skills/project/"], backend=StateBackend())
initial = {
    "messages": task_messages,
    "files": runtime.virtual_files([skill_id]),
    "pinned_skills": [skill_id],
}
```

同一个 `initial` 同时用于 durable `graph_run` 和普通 `ainvoke`。只允许内置 `read_file` 读取 StateBackend；不开放 `write_file`、`edit_file`、`execute` 或宿主目录。

- [ ] **Step 4：单 Agent 使用全部 metadata、正文按需读取**

单 Agent 开启 Skills 时传：

```python
graph_options.update(skills=["/skills/project/"], backend=StateBackend())
initial.update(files=runtime.virtual_files(runtime.catalog_ids()))
```

不传 `pinned_skills`，让原生 SkillsMiddleware 只展示目录，模型需要时通过虚拟 `read_file` 加载正文。Skills 关闭时保持现有“默认文件工具不可用”行为。

- [ ] **Step 5：绿测与旧单/多 Agent 隔离回归**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_agent_skills_deepagents learning_eval.tests.test_core_ablation learning_eval.tests.test_executor_switch
```

Expected: Skill 文件只存在 StateBackend；宿主路径和写文件仍不可用。

- [ ] **Step 6：提交 Task 3**

```powershell
git add -- agent_core/agents.py agent_core/single.py learning_eval/tests/test_agent_skills_deepagents.py
git commit -m "feat: load skills into deep agents"
```

## Task 4：每个 Skill 的模型调用、Token 和失败成本

**Files:**
- Modify: `agent_core/usage.py`
- Modify: `agent_core/delivery.py`
- Create: `agent_core/skill_metrics.py`
- Modify: `companion_harness/request_accounting.py`
- Create: `learning_eval/tests/test_skill_accounting.py`

- [ ] **Step 1：写唯一物理调用守恒红测**

```python
class SkillAccountingTests(unittest.TestCase):
    def test_routing_exclusive_and_shared_do_not_duplicate_request_total(self):
        usage = fixture_usage([
            call("route", 10, phase="skill_routing", skill_ids=[]),
            call("plan", 20, skill_ids=["learning-plan"]),
            call("shared", 30, skill_ids=["learning-plan", "practice-feedback-loop"]),
        ])
        report = build_skill_accounting(usage, fixture_skills(), fixture_tasks(), "completed", "completed")
        self.assertEqual(usage["total_tokens"], 60)
        self.assertEqual(report["skill_usage"]["shared_usage"]["total_tokens"], 30)
        self.assertEqual(report["skill_runs"][0]["exclusive_usage"]["total_tokens"], 20)
        self.assertEqual(sum_unique_tokens(report), 60)

    def test_failed_cancelled_and_interrupted_calls_remain(self):
        report = build_skill_accounting(failure_fixture(), fixture_skills(), fixture_tasks(), "failed", "execution_error")
        self.assertEqual(report["skill_runs"][0]["all_attempt_usage"]["status_counts"], {
            "completed": 1, "failed": 1, "cancelled": 1, "interrupted": 1
        })
```

- [ ] **Step 2：运行红测并确认聚合入口不存在**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_accounting
```

Expected: `ModuleNotFoundError: agent_core.skill_metrics`。

- [ ] **Step 3：在调用开始时冻结 Skill 元数据**

`UsageLedger.start()` 规范化并保存：

```python
skill_ids = sorted(set(metadata.get("skill_ids") or []))[:2]
skill_versions = {key: str((metadata.get("skill_versions") or {}).get(key, ""))
                  for key in skill_ids}
```

子 Agent config 从 `task.skill_id` 写入单个 Skill。`stream_supervisor()` config：首次目录可用但尚未激活时 `phase=skill_routing`；之后写当前所有激活 Skill。单 Agent 每次调用读取当时的运行期快照。不能在请求结束后倒推或回填早期调用。

- [ ] **Step 4：实现唯一调用聚合**

```python
def build_skill_accounting(usage_snapshot, skill_snapshot, task_outcomes,
                           request_status, stop_reason) -> dict:
    """按 (request_id, call_id) 去重；shared 只进顶层一次。"""
```

每个 summary 包含 `call_refs/calls/input_tokens/output_tokens/total_tokens/missing_calls/complete/status_counts`。Skill 状态由绑定任务、真实回执、请求状态与 `awaiting_plan_answer` 推导，不接受模型文字自报。

- [ ] **Step 5：在所有请求出口统一生成 `skill_runs`**

`request_accounting.account_request` 在 `ledger.close()` 后、`result.json` 原子写入前调用聚合器。运行时把 skill snapshot 和 task outcomes 放在 result 的内部字段中供出口使用，聚合后删除内部字段。这样正常、早退、异常、取消都走同一个出口。

- [ ] **Step 6：运行绿测及 usage 恢复回归**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_accounting learning_eval.tests.test_tool_protocol learning_eval.tests.test_budget learning_eval.tests.test_delivery
```

Expected: 物理调用总量守恒；缺 Token 保持 `complete=false`；旧 usage 回执结构兼容。

- [ ] **Step 7：提交 Task 4**

```powershell
git add -- agent_core/usage.py agent_core/delivery.py agent_core/skill_metrics.py companion_harness/request_accounting.py learning_eval/tests/test_skill_accounting.py
git commit -m "feat: attribute usage to skills"
```

## Task 5：开关 pilot、简历替换和课程实测结果

**Files:**
- Create: `learning_eval/skill_pilot.py`
- Create: `learning_eval/cases/agent-skills-pilot-v1.json`
- Create: `learning_eval/tests/test_skill_pilot.py`
- Modify: `learning_eval/__main__.py`
- Modify: `learning_eval/docs/tutorial.md`
- Modify: `docs/lessons/lesson 238 Agent Skills渐进式能力加载设计.md`
- External update after evidence: `E:/Obsidian资料库/测试资料库/项目2 桌宠学习陪伴/lesson 238 Agent Skills渐进式能力加载设计.md`
- External resume candidate after evidence: `C:/Users/16596/Desktop/李承叶_Agent开发实习生_优化版.docx`

- [ ] **Step 1：写 pilot 评分红测**

```python
class SkillPilotTests(unittest.TestCase):
    def test_negative_case_exact_match_requires_no_activation(self):
        scored = score_selection(expected=[], observed=[])
        self.assertTrue(scored["exact_match"])
        self.assertEqual(scored["false_activations"], 0)

    def test_baseline_arm_selection_is_not_applicable(self):
        scored = score_arm("skills_off", expected=["learning-plan"], observed=[])
        self.assertEqual(scored["selection_status"], "not_applicable")

    def test_cost_per_success_counts_failed_attempt_cost(self):
        self.assertEqual(cost_per_success([{"cost": 1, "success": False},
                                           {"cost": 2, "success": True}]), 3)
```

- [ ] **Step 2：运行红测**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_pilot
```

Expected: pilot 模块尚不存在。

- [ ] **Step 3：实现最小同模型开关 runner**

案例文件至少包含：

```json
[
  {
    "id": "SK00",
    "text": "请只解释马尔可夫性质，不保存、不制定计划、不出题。",
    "expected_skill_ids": [],
    "expected_statuses": ["completed"]
  },
  {
    "id": "SK02",
    "text": "请帮我制定一个学习随机过程的计划；如果信息不足先问我，不要替我确认。",
    "expected_skill_ids": ["learning-plan"],
    "expected_statuses": ["completed", "incomplete"]
  }
]
```

runner 为每个 arm 建独立临时 `ProjectWorkspace`，调用同一个 `load_model()` 配置、同预算和 `learn_memory=False/refresh_summary=False`。`skills_off` 传 `skills_enabled=False`，`skills_on` 传 `True`。报告保存原始 request result、Skill 选择、任务状态、Token、已知费用、费用完整性、耗时和每成功任务平均费用。

- [ ] **Step 4：运行离线绿测**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_skill_pilot
```

Expected: 选择评分和成本公式通过。

- [ ] **Step 5：跑一次真实 MiniMax 正负例 pilot**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval skills-pilot --case SK00 --repeat 1 --live
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval skills-pilot --case SK02 --repeat 1 --live
```

Expected: 产出两份配对报告；只称 pilot，不把单次结果写成稳定提升。若 provider usage 或价格缺失，费用标记不完整，不能填 0。

- [ ] **Step 6：根据真实结果替换简历建议行**

只有实际结果支持后，才把 `learning_eval/docs/tutorial.md` 中“轨迹驱动策略自进化”替换为：

```html
<li><b>Agent Skills 渐进式能力加载</b>　兼容 Agent Skills 标准，启动时仅暴露能力元数据，任务命中后按需加载指令与资源；将 Skill 绑定现有角色、工具权限、任务依赖、断点恢复和成本账本，并用同模型开关试验统计触发准确性、业务结果与 Token 成本。</li>
```

若真实 pilot 没有完成业务验收，删去“试验结果提升”等结论，只写已经验证的机制和实际限制。随后在修改桌面优化版 DOCX 前先核对其中确有目标段落，保留原文件并另存一份带 Agent Skills 的版本，不覆盖用户原件。

- [ ] **Step 7：更新 lesson 238 并同步 Obsidian**

补充真实修改文件、逐节点数据流、红绿测试记录、MiniMax pilot 的调用数/Token/状态/限制。清楚区分：离线协议测试、真实模型 pilot、尚未进行的三次正式重复。

- [ ] **Step 8：跑完整相关验证**

Run:

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest -v learning_eval.tests.test_agent_skills learning_eval.tests.test_skill_task_binding learning_eval.tests.test_agent_skills_deepagents learning_eval.tests.test_skill_accounting learning_eval.tests.test_skill_pilot
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m compileall -q agent_core companion_harness learning_eval
```

Expected: 0 failures、0 syntax errors；真实 pilot 报告路径和每次 request 的 `result.json/usage.jsonl` 可追溯。

- [ ] **Step 9：最终提交**

```powershell
git add -- learning_eval/skill_pilot.py learning_eval/cases/agent-skills-pilot-v1.json learning_eval/tests/test_skill_pilot.py learning_eval/__main__.py learning_eval/docs/tutorial.md "docs/lessons/lesson 238 Agent Skills渐进式能力加载设计.md" docs/superpowers/specs/2026-11-26-agent-skills-progressive-loading-design.md docs/superpowers/plans/2026-11-26-agent-skills-progressive-loading.md
git commit -m "test: compare progressive agent skills"
```

## 自检结论

- 规范中的三项 Skill、0～2 激活、渐进加载、权限交集、恢复哈希、失败成本和 A/B pilot 均有对应任务。
- Deep Agents 0.7.25 的真实 API 已修正：`pinned_skills` 放 invoke state，不是工厂参数。
- 所有新增生产函数都有先失败的行为测试；配置/Markdown 由标准 validator 和运行时加载测试验证。
- 第一阶段不执行 Skill 脚本、不删除旧长提示词、不宣称单次 pilot 是稳定收益。
