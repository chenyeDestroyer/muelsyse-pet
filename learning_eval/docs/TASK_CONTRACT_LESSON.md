# 本课：让每次委派明确“做什么”和“交付什么”

## 1. 学习目标与生活例子

你请同事“找资料”，请另一位同事“根据资料保存学习计划”。第一位找到资料后，不能因为自己不会保存计划就说找资料失败。也不能只找到了标题，就把要求的正文阅读说成完成。

本课把这件事变成一份明确的委派约定：task 表示做什么，expected_output 表示交付什么。用户完整请求继续保留，但它是理解背景与授权范围的依据，不是每个子 Agent 都要独自执行的任务清单。

本课只实现第一层。没有新增自动角色转交，没有恢复固定流程图，也没有实现语义自动验收器。

## 2. 修改前后

修改前：start_task 只有自由文本 task；目标和交付要求容易混在整轮用户请求中。子 Agent 系统提示里还同时出现“只完成当前委派”和“当前用户目标尚未完成就报告缺口”，存在范围歧义。

修改后：主模型每次动态填写 task 与 expected_output。子模型收到单独的结构化当前委派消息，完成状态针对这两项。原始用户请求、计划快照与前置成果仍保留，但不扩大当前委派。

“读取并保存学习计划”的整轮要求不会消失：research 的交卷完成只表示资料交付完成；后续 learning 是否保存，仍由主 Agent 负责协调和核对。

## 3. 主模型实际填写的参数

下面是示意，不是本次真实付费模型日志：

```json
{
  "agent": "research",
  "task": "读取与 Python self 相关的笔记",
  "expected_output": "返回实际读到的正文、来源编号及资料不足之处",
  "key": "read-self-notes-1",
  "tool_scope": [
    {"name": "search_notes", "actions": []},
    {"name": "read_note", "actions": []}
  ]
}
```

工具参数继续使用原来的 task 名称，避免把同一个意思做成两个输入字段；传给子 Agent 时，程序把 task 表达为 objective。这不是又调用一次模型改写任务，只是 Python 组装字典。

expected_output 是主 Agent 根据本轮任务生成的。它不要求提前列出全部步骤；主 Agent 可以得到资料后再决定下一次委派。

## 4. 逐文件职责

| 文件 | 本轮改动 |
| --- | --- |
| `agent_core/runtime.py` | start_task 对模型增加必填 expected_output；TaskManager.start 校验、保存并写入 task_started 日志；同键重试比较交付要求；主提示要求动态声明本委派的交付范围 |
| `agent_core/task_contract.py` | 新增轻量工具函数：校验交付文本、兼容旧任务、组装当前委派 HumanMessage；前置成果单独放在参考字段 |
| `agent_core/agents.py` | 子 Agent 使用结构化委派消息；将模糊的“当前用户目标”改成当前 objective 与 expected_output；背景快照仍单独传入 |
| `agent_core/task_gaps.py` | submit_task_result 的工具说明按当前委派交付要求交卷，不把别的角色的工作列为自己的缺口 |
| `agent_core/tool_contracts.py` | 向模型和参数校验器暴露 expected_output 的非空、最多 2000 字符约束 |
| `learning_eval/tests/test_task_contract.py` | 新增 9 项离线回归，检查契约、持久化、并发隔离、真实子图输入和保留真实缺口 |
| 既有评测脚本与测试夹具 | 为写死的 start_task 参数补充 expected_output；完整列表见报告目录 fixture-updates.txt，另含 test_task_dependencies.py、test_task_gaps.py、test_task_handoff.py |

没有改笔记数据库结构、保存计划的服务实现、角色权限表或依赖成功才能运行的规则。新增字段随任务 JSON 存档，不是写进学习计划数据库。

## 5. 从用户输入到子任务返回的数据流

```text
用户：读笔记，然后制定并保存学习计划
  ↓ 原网页/后端入口
主 Agent 获得用户原文、项目上下文、角色工具目录
  ↓ 模型填写工具参数（这一步才是 AI 决策）
start_task(task=读取笔记, expected_output=正文+来源+限制)
  ↓ 工具 Schema 校验必填项、类型和长度
TaskManager.start
  ├─ 校验角色、权限范围、去重键和依赖（沿用原规则）
  ├─ tasks[task_id] 保存 task 和 expected_output
  ├─ persist 保存 tasks.json；耐久执行时也保存检查点
  ├─ task_started 日志带 expected_output 与 contract_origin
  └─ asyncio.create_task 启动后台任务，立即返回 task_id
        ↓ _execute 等待依赖和并发槽
        ↓ make_runner 创建的 execute
        ├─ 第一条背景：原始用户问题、当前计划等冻结事实
        └─ 当前委派消息：objective + expected_output + completion_scope
              前置成功成果/待补缺口另放 handoff_reference_only
        ↓ 子 Agent 自己的模型—工具循环
        模型提出 search_notes/read_note
        ↓ 原有校验与工具执行
        Workspace / NotesRepository 读取绑定项目的笔记文件
        ↓ ToolMessage 将真实工具结果交回子模型
        子模型对照本次交付要求，调用 submit_task_result
        ↓ 程序继续核验实际操作、回执和错误
        _finish 把结果放进任务完成事件队列
  ↓ wait_tasks 或主循环读取完成事件
主 Agent 看到 research 的成果与缺口
  ↓ 如资料已足够且用户已授权，继续决定委派 learning
learning 保存计划后返回真实回执，主 Agent 再核对整轮要求
```

最后两步是已有主循环负责的后续决策；本课的新增测试没有执行真实付费模型保存计划全链路。

## 6. 子 Agent 看到什么

背景消息仍包含 original_user_text，所以不会丢掉“用户禁止写入”等约束。当前委派消息大致如下：

```json
{
  "task_id": "任务编号",
  "objective": "读取与 Python self 相关的笔记",
  "expected_output": "返回实际读到的正文、来源编号及资料不足之处",
  "contract_origin": "explicit",
  "completion_scope": "只判断当前委派；完整用户请求用于理解背景和约束授权"
}
```

contract_origin=explicit 表示调用方明确填写。legacy_default 表示旧 Python 调用或历史任务没有新字段，程序使用通用的当前委派交付说明；不能把这个默认值称为模型自主生成。

如果有前置结果，程序把它们放进 handoff_reference_only，保持为参考资料。前置结果可能提供真实来源编号，但不因此变成新的保存授权或交付要求。

## 7. 哪些由代码保证，哪些仍由模型判断

代码保证：

- 新的模型 start_task 调用必须提供 expected_output；缺字段、空白、错误类型、超过 2000 字符会收到参数反馈。
- 内部 TaskManager.start 再检查非空与长度，未通过不会启动后台任务。
- 相同去重键不允许悄悄更换交付要求；旧耐久续接机制仍可按原规则明确创建新尝试。
- 任务存档与并发上下文各自保留交付要求，日志可见。
- 已有权限、写入回执、真实错误、依赖检查没有被绕过。

仍由模型判断：

- 任务拆分是否合理；交付要求是否写得正确完整。
- 读到的内容是否足够回答问题。
- 缺口是否真正影响当前交付；是否需要补查或询问。

因此这次是减少歧义，并非让程序具备理解所有自然语言任务的能力。不能声称“以后再不会误报缺口”。

## 8. 兼容说明

工具对模型的新接口要求 expected_output。旧的固定工具调用脚本需要补齐；本轮已更新相关评测夹具。真实模型会看到新 Schema；漏填时应根据原有 invalid_parameters 反馈修正，程序不替模型猜具体交付要求。

直接调用 manager.start 的旧 Python 代码，以及没有新字段的历史存档，使用通用默认交付说明。正在运行的进程仍然加载旧 Python 代码，需要在当前任务完成后重启后端。已经运行中的任务不会被本次修改自动重写。

## 9. 实际验证结果

本轮没有付费模型请求。模型回复来自脚本，但子 Agent 图循环、调度器、参数校验与笔记读取工具实际执行。

- 75 项相关回归全部通过，包含新增的 9 项测试。
- 另做 106 项兼容检查：105 项通过，1 项单 Agent 状态断言失败，完整保留日志。
- 该失败是旧测试要求只读写入拒绝导致 incomplete，而当前单 Agent 运行结果为 completed；隔离检查证实它没有调用本次的 manager_tools、normalize_output、delegation_message、report_tool 四个委派入口。这只是调用路径核对，不是完整历史版本对照。
- 没有修改单 Agent 状态规则或放宽断言来隐藏失败。

新增测试覆盖：必填 Schema 和边界、存档与去重、旧任务兼容标记、内部无效参数不派发、前置资料不覆盖目标、耐久恢复、两任务交付要求隔离、research 真实子图的背景/委派分离、真实当前交付缺口仍保留。

其中，research 读取测试笔记并结构化交卷时，任务 success、gaps 为空、保留一次真实 read_note 证据，没有写入回执。另一例要求两篇而只读一篇，脚本提交缺口后仍为 incomplete，已经读到的成果保留。测试验证信息通路与状态机制，不证明真实模型必定做出同样判断。

相关记录在 `learning_eval/reports/task-contract-20261027/`。不要将两个套件的运行次数相加当成独立评测题数，部分测试类存在继承复用。

## 10. 自己动手测试

在项目根目录执行离线新增回归：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_task_contract -v
```

网页手测前，结束当前请求并重启后端。发送：

> 请先查找并读取有关 Python self 的笔记，把正文要点和来源告诉我，再根据资料帮我制定学习计划；信息不足就问我。

不要期待日志中的文字逐字一致。重点观察：

1. supervisor 的 start_task 参数有 task 与 expected_output；research 的交付范围围绕读取资料。
2. task_started 里能看到同一份交付要求。
3. research 的输入仍有原始用户背景，但另有当前委派 JSON。
4. research 不应仅因没有 study_plan 保存能力而报告未完成；若正文确实没读到，应如实报告资料限制。
5. 主 Agent 不能把 research 完成当作整轮计划已经保存，必须继续核对用户要求或询问信息。

可尝试在 Python 测试中用相同 key 更改 expected_output，观察为何报错；再用新 key 明确发出新委派，理解“重试”和“新任务”的区别。

## 11. 当前限制与下一步

未新增逐项 requirement_id、语义评分器、基于单个成果可用性的依赖放行，也未自动丢弃子模型报告的错误。这些属于下一层设计。

下一步应先观察真实模型日志：它能否按当前委派交卷、主 Agent 能否继续完成用户其余要求，再决定是否需要更细的缺口结构。不能因为字段已经加入，就宣称真实任务成功率提高或多 Agent 更优秀。
