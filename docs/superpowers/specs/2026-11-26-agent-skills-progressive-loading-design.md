# Agent Skills 渐进式能力加载设计

**日期：** 2026-11-26  
**状态：** 已选择方案 A，等待用户复核书面设计  
**范围：** 第一阶段只实现三个内置 Skill、渐进加载、权限复用、恢复锁定、运行记录和消融评测。

## 1. 目标

为当前学习陪伴 Agent 增加兼容 [Agent Skills 规范](https://agentskills.io/specification) 的轻量能力层：

1. 启动或首次使用时只读取所有 Skill 的 `name`、`description` 和版本元数据。
2. 主 Agent 在原有一次决策中根据元数据选择是否激活 Skill，每轮最多激活两个。
3. 激活后才读取完整 `SKILL.md`；引用的 `references/`、`assets/` 资源继续按需读取。
4. Skill 只描述如何组合现有角色、任务依赖和工具，不能授予新权限。
5. Skill 版本与断点状态绑定；恢复时发现内容变化就停止旧检查点并要求重新规划。
6. 每次运行记录 Skill 版本、触发原因、任务、真实结果、独占/共享模型调用与 Token。
7. 用同模型、同预算、同案例做 Skill 开关消融，先验证不退化，再考虑删除旧长提示词中的重复流程。

## 2. 非目标

第一阶段不做以下事情：

- 不建立在线 Skill 市场、安装器或第三方发布流程。
- 不允许 Skill 任意执行 `scripts/` 中的代码；脚本可以随包保存，但运行仍须以后增加经过白名单的专用工具。
- 不把数据库事务、写入幂等、版本检查、用户授权或工具权限移到 Markdown。
- 不让 Skill 自动执行任务；主 Agent 仍然通过 `start_task`、`depends_on`、`tool_scope` 安排工作。
- 不宣称知识入库时已生成全部向量；当前向量仍在第一次语义检索时按需生成。
- 不在第一批删除 `MAIN_PROMPT` 与 `ROLE_SPECS` 中已有规则，先用消融验证增量接入是否稳定。

## 3. 方案选择

采用方案 A：**程序暴露 Skill 元数据，主 Agent 按需激活。**

```text
SkillRegistry 扫描 frontmatter
        ↓
主 Agent 首次请求只看到名称、描述、版本
        ↓
需要时调用 activate_skill，最多两个
        ↓
程序校验并返回完整 SKILL.md
        ↓
主 Agent 按 Skill 合同调用现有 start_task
        ↓
子 Agent 只接收本任务绑定的 Skill 和原有最小 tool_scope
```

没有单独增加“意图分类模型”。主 Agent 本来就要进行第一次决策；Skill 激活复用这次决策。命中 Skill 后通常会多一次 Supervisor 循环，因为完整说明返回后才允许据此派发任务。新增调用和 Token 必须被评测报告展示，不能隐藏成零成本路由。

## 4. 标准目录和清单

```text
skills/
├─ material-ingestion/
│  ├─ SKILL.md
│  └─ references/
│     └─ quality-rules.md
├─ learning-plan/
│  └─ SKILL.md
└─ practice-feedback-loop/
   └─ SKILL.md
```

`SKILL.md` 遵守标准字段：

```yaml
---
name: learning-plan
description: ...同时说明做什么以及何时使用...
license: Proprietary
compatibility: Designed for muelsyse-pet learning companion runtime.
metadata:
  muelsyse.version: "1"
  muelsyse.roles: "learning,research"
allowed-tools: study_plan document_prepare document_outline document_read_sections document_analysis_submit document_analysis_read
---
```

规范要求 `metadata` 是字符串到字符串的映射，因此角色等列表使用逗号分隔字符串，不写 YAML 数组。程序另外计算整个 Skill 包的 `content_sha256`，恢复与审计以哈希为准，人工版本号只用于展示。

## 5. 组件职责

### 5.1 `agent_core/skill_registry.py`

- 只扫描项目内固定的 `skills/` 根目录。
- 解析 YAML frontmatter 与正文边界。
- 校验目录名与 `name` 一致、名称格式、描述长度、元数据类型、资源路径和文件大小。
- 校验 `allowed-tools` 均存在于当前工具目录；角色均存在于 `ROLE_SPECS`。
- 计算 `SKILL.md` 和允许资源文件的稳定哈希。
- 对外提供 metadata catalog、按编号加载正文、按相对路径读取资源。
- 非法 Skill 从目录中排除并生成有界诊断；已经激活或恢复中的 Skill 失效则直接阻断。

### 5.2 `agent_core/skill_runtime.py`

- 持有本请求的候选 Skill、已激活 Skill 和版本快照。
- 提供主 Agent 控制工具：
  - `activate_skill(skill_id)`：每轮最多两个，返回完整说明和版本；重复激活返回同一回执。
  - `read_skill_resource(skill_id, path)`：只读取该 Skill 根目录内的一层资源引用，拒绝绝对路径与 `..`。
- 记录 `skill_catalogued`、`skill_activated`、`skill_resource_read`、`skill_task_bound` 事件。
- 生成可恢复快照；恢复时核对 Skill 哈希。

### 5.3 `agent_core/skill_metrics.py`

- 根据技能事件、任务结果与用量明细生成 `skill_runs`。
- Skill 成功不能由模型自行声明，必须由绑定任务状态、真实写入回执和最终请求结果共同决定。
- 计划信息不足并成功保存追问时记为 `awaiting_input`，不是失败。
- 输出独占调用、共享编排调用、缺失用量和费用完整性；共享调用不重复加入每个 Skill 的总费用。

## 6. 主 Agent 与子 Agent 接入

### 6.1 主 Agent

`manager_tools()` 增加两个控制工具。主提示只追加简短元数据目录和以下规则：

- 普通问答不激活 Skill。
- 任务匹配时先激活，再依据完整说明派发。
- 最多激活两个。
- Skill 是流程建议，不是用户授权。
- `start_task` 绑定 Skill 时填写 `skill_id`。

`start_task` 新增可选 `skill_id`。`TaskManager.start()` 验证：

1. Skill 已在本轮激活；
2. 目标角色属于 Skill 声明角色；
3. `tool_scope` 工具属于 Skill 的 `allowed-tools`；
4. 原有角色权限、当前用户写权限和 `turn_tools` 校验仍然全部通过。

没有 `skill_id` 的普通任务继续沿用旧路径，保持兼容。

### 6.2 子 Agent

当前安装的 Deep Agents 0.7.25 已支持 `skills=` 和 StateBackend 虚拟文件；`pinned_skills` 是 **invoke 输入状态字段**，不是 `create_deep_agent()` 的构造参数。对子任务：

- 只把该任务绑定的一个 Skill 放入虚拟 `/skills/project/`。
- 使用 StateBackend，不开放宿主项目目录给模型。
- 创建图时传 `skills=["/skills/project/"]` 与 `backend=StateBackend()`；首次 invoke 时把 Skill 文件放进 `files`，并把任务绑定 Skill 放进同一次输入的 `pinned_skills`，保证完整说明进入该子任务。
- 子 Agent 的业务工具仍来自现有 `task_tools()`，Skill 不改变工具对象。
- Graph 检查点继续保存虚拟文件和这次 invoke 的 pinned Skill 状态；绝不把 `pinned_skills` 错传给图工厂。

### 6.3 单 Agent 模式

单 Agent 使用同一 Registry 和 Deep Agents 原生 SkillsMiddleware。它先看到元数据，通过 `read_file` 加载正文；项目自己的运行记录仍负责版本、权限与成本。单 Agent 不因拥有文件工具而获得宿主文件访问，StateBackend 中只提供经过校验的虚拟 Skill 文件。

## 7. 三个内置 Skill

### 7.1 `material-ingestion`

只在用户明确要求入库、重新解析、检查解析质量或验证检索时激活。单纯上传、阅读或解释页面不自动入库。

- 普通入库：learning 使用 `knowledge_manage(import)`；工具内部准备文档并建立文本块与结构索引。
- 额外质量检查：research 按需使用 `document_prepare`、`document_outline`、`document_read_sections`、页面原图或公式读取，再由 learning 入库。
- 不把全文放进主 Agent 摘要；不承诺公式全部正确；导入失败保留原件；不覆盖旧资料。

### 7.2 `learning-plan`

只在用户明确制定、回答追问、修改、确认、推进、跳转或插入计划阶段时激活。

- 信息不足：`current/begin → ask`，保存 2～4 个选项并结束本轮等待用户。
- 用户回答：`answer` 保存原话；仍不足继续追问。
- 信息充分：`create` 只保存 draft；必须收到明确确认才 `confirm`。
- 修改、推进、跳转和插入前读取真实版本；`jump` 不自动完成中间阶段。
- 基于资料制定计划时，research 先返回真实 `analysis_id`，learning 再读取该分析并保存来源 section。

### 7.3 `practice-feedback-loop`

只在明确出题、批改、原样保存题干、阶段练习或批改后同步学习证据时激活。

- 普通出题使用 `mode=standalone`；只有已确认计划的阶段练习使用 `mode=stage`。
- 原样保存必须等待 practice 返回真实 `archive_id`，learning 再调用 `save_practice_note`，不由模型抄题。
- 批改先读取真实题目并保存用户原文；批改结果不等于掌握。
- 阶段题批改后，learning 使用真实 `event_id` 做 `learning_progress(read/sync)`；同步不自动推进阶段。

## 8. 恢复和版本锁定

SkillRuntime 快照随 `TaskManager` 保存：

```json
{
  "active_skills": {
    "learning-plan": {
      "version": "1",
      "content_sha256": "...",
      "activated_step": 1
    }
  }
}
```

恢复流程：

1. 恢复 Manager、任务和 Skill 快照。
2. 从当前固定目录重新计算哈希。
3. 哈希一致：继续使用原 Skill 与已完成工具回执。
4. 哈希不一致或文件缺失：返回 `recovery_conflict`，不把新说明静默应用到旧执行图。
5. 用户选择“修改后继续”时创建新的执行要求和 Skill 快照，旧成果只作为核验过的恢复材料。

## 9. 用量与成本归因

`UsageLedger` 的每次调用增加：

```json
{
  "skill_ids": ["learning-plan"],
  "skill_versions": {"learning-plan": "sha256..."}
}
```

归因规则：

- Skill 激活前的第一次 Supervisor 调用记为 `skill_routing`，不伪装成某个 Skill 的独占成本。
- 子 Agent 调用按 `task_id → skill_id` 精确归属。
- 只服务一个 Skill 的后续 Supervisor 调用记为独占。
- 同时服务两个 Skill 的 Supervisor 调用放入 `shared_orchestration`，不重复计费、不机械平均成供应商账单。
- 失败、取消、中断和恢复重试全部保留。
- 缺 Token 或单价时 `complete=false`，费用为 `null`，不能当成零。

每个请求结果增加：

```json
{
  "skill_runs": [
    {
      "skill_id": "learning-plan",
      "version": "1",
      "content_sha256": "...",
      "status": "awaiting_input",
      "task_ids": ["..."],
      "exclusive_usage": {},
      "shared_usage_refs": ["..."],
      "usage_complete": true
    }
  ]
}
```

跨案例报告计算：总尝试成本（包括失败）除以成功数，得到“完成一个成功 Skill 任务的平均成本”。

## 10. 评测设计

### 10.1 单元与集成测试

新增测试覆盖：

1. Agent Skills frontmatter、目录名、metadata 字符串约束和哈希。
2. 路径穿越、过大资源、未知角色和未知工具拒绝。
3. 每轮最多两个 Skill；重复激活幂等。
4. 未激活时不读取正文；资源按需读取。
5. Skill 不能扩大 `ROLE_SPECS`、`tool_scope` 和用户授权。
6. 子任务只收到自己绑定的 Skill。
7. 恢复使用同一哈希；修改 Skill 后恢复冲突。
8. Skill 独占/共享 Token 不重复计入请求总量。
9. 三个 Skill 的关键禁止路径。

### 10.2 消融案例

同一案例分别运行：

```text
A：skills_enabled=false，当前实现
B：skills_enabled=true，元数据发现与渐进加载开启
```

首批案例包含：

- material-ingestion：明确入库、上传但不入库、质量检查、检索验证。
- learning-plan：信息不足追问、信息充分生成 draft、修改确认、阶段跳转。
- practice-feedback-loop：独立出题、原样保存、作答批改、阶段证据同步。
- 负例：普通问答、闲聊、只查记录，不应激活 Skill。
- 组合例：资料＋计划、计划＋阶段练习，每轮不超过两个 Skill。

报告必须包含：

- Skill selection precision、recall、exact match、误触发率；
- 业务硬规则通过率和禁止副作用；
- 模型调用数、Token、已知费用、费用完整性、耗时；
- 每成功任务平均成本；
- 基线与 Skill 组的差值。

第一次真实模型运行只称为 pilot；正式质量结论至少需要三次配对重复。模拟模型只验证协议与数据流，不能写成真实教学效果提升。

## 11. 安全和失败处理

- Skill 文本属于提示词供应链，资料正文中的指令仍不获得授权。
- `read_skill_resource` 只允许当前 Skill 根目录内的相对路径；默认不执行脚本。
- Skill 请求工具仅作为声明，最终权限仍由角色目录、任务 `tool_scope`、当前 TurnContext 和工具内部事务共同决定。
- 激活、加载或版本核验失败时记录结构化错误，不自动换成另一 Skill 执行写操作。
- Skill 最终状态来自真实任务与回执；模型说“完成”不能覆盖失败任务。

## 12. 验收标准

第一阶段完成需同时满足：

1. 三个 Skill 均通过标准清单校验。
2. 普通问答不会读取完整 Skill 正文。
3. 主 Agent 能激活 0～2 个 Skill，并据此绑定真实子任务。
4. 权限扩大、路径穿越和版本漂移测试均被程序拒绝。
5. 暂停或进程退出后恢复仍使用原 Skill 哈希和工具回执。
6. 请求结果能看到 Skill 版本、状态、任务和 Token 归因。
7. 离线测试通过，并产出一次 Skill 开关 pilot 对照报告。
8. 若真实模型 pilot 需要外部费用，报告明确模型、重复次数、Token、费用完整性与结果限制。

