# 全部 Agent 工具契约收紧：让模型填明确的表格

## 学习目标

可以把工具调用想成提交报名表。模型负责填表，Pydantic 是检查表格的程序：年龄必须是整数，材料必须是列表，不能自己加一栏。表格合格后，工作人员仍要查身份和资料真实性。后半段对应权限、数据库归属、版本和业务规则校验。

学完这课，希望你能解释：Schema 给谁看、参数何时检查、类型正确为什么不代表业务正确，以及模型如何收到字段错误。文件已经写好不代表你已经掌握，要亲自完成末尾练习。

本批是“收紧全部工具契约”的第一步，已实现代码与离线验证，没有进行本批真实 MiniMax 测试，没有改角色架构。

## 修改前与修改后

| 场景 | 修改前 | 修改后 |
|---|---|---|
| 整数参数收到 `"1"`、布尔参数收到 `"false"` | 一些工具会自动转换 | 严格类型，拒绝不匹配的输入 |
| 传入未声明字段 | 部分入口忽略 | 顶层与固定嵌套对象禁止额外字段 |
| 分页、分数、长文本 | 多处到函数内甚至服务才检查 | 已覆盖的静态范围出现在 Schema，并在函数执行前检查 |
| `list_notes` 收到多余参数 | LangChain 无参数快捷路径跳过解析 | 快捷路径前检查整个对象 |
| 模型看到的工具 Schema | LangChain 子模型转换可能丢掉顶层 extra 配置 | 明确保留 `additionalProperties: false` |
| 子 Agent 参数校验错误 | 主要只有计划工具有统一的安全前置校验 | 所有已注册业务工具及交卷工具使用字段路径反馈 |
| 主 Agent 参数错误 | 泛化为调度失败 | 返回 `invalid_parameters` 和字段路径 |
| 练习主题过长后修正 | 原恢复逻辑认识业务层旧错误码 | 兼容提前出现的参数错误，仍须同题同键及真实保存回执 |

未做“自动把所有错参数修成对的参数”。例如 `{"item":["a"]}` 仍拒绝，由模型按反馈改为 `["a"]`，避免程序猜用户意图。

## 覆盖清单

共 38 个不同工具名称；旧聊天搜索入口另有一个同名 `web_search` 定义，也接入相同契约，因此当前源码共有 39 处工具定义。

| 类别 | 数量 | 工具 |
|---|---:|---|
| 核心业务 | 13 | search_notes、list_notes、read_note、write_note、save_practice_note、web_search、read_attachment、inspect_image、practice_records、learning_records、record_search、study_plan、learning_progress |
| 工作区扩展 | 10 | knowledge_search、knowledge_read、document_read、document_write、knowledge_manage、memory_profile、project_report、knowledge_graph、note_delete、task_board |
| PDF/资料 | 8 | document_catalog、document_prepare、document_outline、document_read_sections、document_analysis_submit、document_analysis_read、document_page_source、document_formula_read |
| 主 Agent 调度 | 6 | start_task、check_task、cancel_task、wait_tasks、deliver_stage、resolve_task_gap |
| 子 Agent 交卷 | 1 | submit_task_result |

唯一保留动态结构的业务说明字段是 `ReportedGap.arguments`：它是尚未执行、可能不完整的工具参数建议。现在明确为 `dict[str, JsonValue]`，只允许 JSON 值、最多 50 个顶层字段。它不代表调用已通过目标工具校验，更不能直接执行；真正调用目标工具时仍重新检查。

## 修改文件与职责

以下路径相对于 `E:\LangChain\muelsyse-pet`。

| 文件 | 本批职责变化 |
|---|---|
| `agent_core/tool_contracts.py` | 新的统一注册入口；保留函数签名与说明，生成严格 Pydantic 输入模型；按工具补充静态边界；补齐无参数校验和公开 Schema 配置 |
| `agent_core/tools.py` | 核心工具切换到统一 `tool` 装饰器；已有 PlanStage/StagePatch 继续复用 |
| `companion_harness/tools.py` | 工作区工具切换统一入口 |
| `companion_harness/document_tools.py` | 资料工具切换统一入口；Finding、Exclusion 的嵌套对象启用严格模式 |
| `agent_core/task_gaps.py` | 交卷工具切换入口；ReportedGap 严格、禁止多余字段，动态建议限制为 JSON |
| `agent_core/agents.py` | 所有业务工具前置校验；交卷工具动态加入校验目录；保持原角色限制；连接练习主题错误的恢复逻辑 |
| `agent_core/runtime.py` | 调度工具切换入口；主模型收到字段错误；错误参数是对象时也能安全建立错误身份，不因不可哈希而二次崩溃 |
| `companion_harness/document_errors.py` | 增加枚举、有限数值、矩形等固定安全说明；不回显原始输入、异常堆栈 |
| `web_search_service.py` | 旧搜索入口同样校验完整参数，不能先丢掉未知字段再调用；反馈使用安全结构 |
| `learning_eval/tests/test_tool_contracts.py` | 覆盖全部目录、真实公开 Schema、嵌套对象、类型/边界、主子循环反馈、旧搜索入口 |
| `learning_eval/tests/test_plan_agent_flow.py` | 旧脚本模型补上现行 submit_task_result 交卷协议；关闭新增契约的对照中，原来的两个计划测试也失败，不能把它们当成新增契约回归 |
| `learning_eval/tool_contract_audit.py` | 在临时工作区导出38份实际公开Schema，不读取真实业务数据、不调用模型 |
| 本文 | 本批教学副本；另同步到用户指定 Obsidian 目录 |

没有为每个工具再手抄一套 JSON Schema。简单字段来自函数签名，嵌套对象来自已有 Pydantic 模型，额外的范围在 `BOUNDS` 按工具集中声明。这些输入一起生成工具的 Pydantic 模型，向模型导出和实际校验使用这一份定义。`BOUNDS` 写了签名不存在的字段会在装配时立即报错。

## 实际数据流

### 修改前

```text
用户请求
→ engine 装配本轮上下文和执行器
→ 主模型理解意图，必要时调用 start_task 委派
→ 专业角色收到任务及其工具目录
→ 模型生成 tool_calls(name, args)
→ ScopedTools 检查角色/权限；主要为 study_plan 做明确前置参数校验
→ LangChain 解析参数（部分类型自动转换、零参数快捷跳过检查）
→ 工具函数
→ 原服务检查业务条件
→ 仓库读写
→ 保存/查询回执；校验异常有时成为泛化失败或框架文本
→ 模型尝试修正；执行器记录未恢复错误
```

### 修改后：以“保存练习”为例

```text
用户明确要求保存一道练习
→ engine 装配上下文，主模型理解请求
→ start_task 的严格输入模型检查 agent/task/key 等参数
→ TaskManager 创建 practice 子任务
→ build_tools 构造 practice_records
   函数签名 + BOUNDS → 严格 Pydantic 模型
   → tool_call_schema → 模型实际收到的 JSON Schema
→ 子模型生成 practice_records(action=create, topic, question, operation_key…)
→ ScopedTools 检查角色边界并用对应 Pydantic 模型校验
   ├─ topic 超过200字符 / score是NaN / 多余字段
   │  → ValidationError → tool_error → error ToolMessage
   │  → 返回字段路径、错误类型及安全说明
   │  → 不调用本次业务函数，不进入本次练习创建写库
   └─ 结构正确
      → 原工具策略/持久化执行路径
      → ContractTool.invoke/ainvoke 再守住直接工具调用入口
      → practice_records 函数
      → PracticeWorkflow.create
      → 检查用户授权、operation_key、题目/主题、练习模式等业务条件
      → PracticeRepository 在当前用户/会话范围内读写 SQLite
      → practice_archives 等实际记录及保存回执
      → ScopedTools 收集 saved/archive_id 等真实证据
      → 若是同键同题的主题修正，解除匹配的旧失败，不抹掉其他题失败
      → 子 Agent 调用 submit_task_result 交卷
      → 主 Agent 根据真实结果回复用户
```

查询笔记走的是另一条存储链：`search_notes → retriever → notes repository`；`read_note → workspace.read_note → notes.read → Markdown 文件`。不能把所有工具都画成“读 SQLite”。资料工具也要由 document store 检查实际文件、章节和版本。

同样，契约合格的 `note_id="不存在的编号"` 仍然会在仓库被拒绝。Pydantic 不会查询数据库判断编号真假。服务入口保留原来的权限、版本、内容与来源检查，本批没有将所有服务的直调入口统一替换成工具参数模型。

## 关键概念和少量代码

```python
ConfigDict(strict=True, extra='forbid', allow_inf_nan=False)
```

- `strict=True`：字符串数字不会被悄悄变为整数；列表必须按列表传。浮点字段允许整数这样的合理数值输入，不能理解成所有 Python 类型必须逐字相同。
- `extra='forbid'`：只能填写声明过的字段。
- `allow_inf_nan=False`：数值不能是 NaN 或无穷大。
- `Field(ge=1, le=100)`：例如分页大小只接受1至100；上限会公开在 Schema。
- `PlanStage`、`Finding`、`ReportedGap`：有具体内部字段的对象模型，不能再用宽泛 `dict` 替代。

注意：这里的严格校验在本地 Python 中执行，不等于启用了供应商的约束解码，也不保证 MiniMax 每次生成都符合 Schema。Schema 负责说明，运行时负责把关。

业务条件仍由服务判断，例如 create 所需字段、当前计划是否激活、是否有写入授权、版本是否过期。没有把所有 action 拆成几十个新工具，也没有新增 Agent。

## 验证与实际结果

使用项目 `.venv-deepagents` 环境。最初误用旧 `.venv`，其缺少 deepagents 且 Python 3.10 不支持现有 asyncio.timeout，不能把该轮当成业务回归结果；随后换回项目环境。

1. 先写测试，确认旧行为确有漏洞：多余参数未被拒绝、字符串布尔值被转换、部分错误已经进入业务函数。
2. 专项测试检查38个工具的运行时严格配置、模型实际收到的Schema、参数拦截和反馈。
3. 相关回归覆盖计划、练习保存恢复、主子调度、编号恢复、业务查询、资料库、笔记复制等。
4. Schema 审计导出38个名称及角色/完整公开定义。

本批验证汇总见同目录工程报告：

- `learning_eval/reports/tool-contracts-regression.txt`：224项离线相关回归通过。
- `learning_eval/reports/tool-contracts-focused.txt`：专项测试结果；与上述回归有重合，不能简单相加当作独立案例数。
- `learning_eval/reports/tool-contracts-relaxed-control.txt`：关闭新增严格包装的对照，用于定位旧计划脚本缺少交卷动作的问题。
- `learning_eval/reports/tool-contracts-schema.json`：38个工具的实际Schema清单。

运行：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_tool_contracts -q
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.tool_contract_audit
```

这些测试使用真实本地工具与临时存储，部分流程使用脚本模型；没有本批真实模型调用，没有实际参数错误率的前后对比数据。

## 你自己动手

1. 打开 Schema 报告找到 `practice_records.limit`，指出 minimum/maximum。
2. 把整数 `20` 改成字符串 `"20"`，先预测错误发生在工具函数前还是数据库之后，再运行对应测试。
3. 比较 `source_note_ids: ["a"]` 与 `source_note_ids: {"item": ["a"]}`，解释后者为什么不自动拆开。
4. 新增一个临时的小工具，使用统一装饰器，验证未知字段会被拒绝；练习结束删除临时代码。
5. 思考：为什么合法的字符串编号仍需要仓库查验，为什么成功保存另一道题不能解除本题的错误。

## 当前限制

- 能阻止本批定义的非法结构进入工具函数，不能保证模型不再输出非法结构，也不能保证业务语义正确。
- 静态类型和边界已统一加强；随 action 变化的业务必填、来源、权限、幂等和数据库约束仍保留在原服务，未进行全面的服务层参数重构。
- 直接调用工具的 `.func` 是绕过工具协议的 Python 调用，不能当作受该契约保护的外部入口。
- 不同供应商对 JSON Schema 细节的支持需要真实模型验证。本批不声称上线后的成功率已经提高到某个数字。
- 新工具应使用 `agent_core.tool_contracts.tool`，固定嵌套对象应定义严格模型；不要恢复成裸 `dict` 或从 LangChain 直接导入装饰器。
