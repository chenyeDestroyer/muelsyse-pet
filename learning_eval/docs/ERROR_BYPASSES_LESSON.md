# 工具错误反馈旁路统一

## 学习目标

把工具想成办事窗口：材料不合格、窗口无权限、系统故障，都需要一张能看懂的回执。不能有的窗口返回表格，有的只说一句“失败了”。本课学习如何统一回执，同时不把“可能已经办理”误写成“肯定还没办理”。代码已实现不代表你已掌握，请完成末尾练习。

## 修改前后

之前已有 `tool_error` 处理异常，但以下路径绕过它：用户禁止写入返回纯文本；角色无权限自建字典；主调度自建错误；旧搜索空查询和次数上限返回字符串；工具直接返回 unavailable 不抛异常。

现在这些路径通过共用 `error_feedback` 统一包装。已知业务条件使用明确业务异常，未知底层异常通过 `tool_error` 脱敏。模型收到 `ToolMessage(status='error')`；不会仅因错误回执送达就把工具判为成功。

基本格式：

```json
{
  "ok": false,
  "tool": "document_read",
  "execution_state": "not_started",
  "error": {
    "code": "invalid_parameters",
    "field": "filename",
    "related_fields": ["file_ref"],
    "message": "filename与file_ref只能提供一个，不能同时传入或都省略"
  }
}
```

字段和修正提示只在程序确实知道原因时提供，不为未知故障编造字段。主调度暂时保留顶层旧 code/message/recovery_id 等字段，同时增加统一 error 对象，以兼容已有恢复逻辑。

## 文件与职责

路径均相对于 `E:\LangChain\muelsyse-pet`。

| 文件 | 本批修改 |
|---|---|
| companion_harness/document_errors.py | 新增统一包装函数；业务异常可明确声明执行状态；未知异常仍脱敏 |
| agent_core/agents.py | 权限/只读拦截结构化；统一处理直接返回 failed/unavailable 的结果，保留查询范围等信息 |
| agent_core/runtime.py | 主调度统一错误对象、执行状态和消息状态；保留恢复字段；预算、修复上限、JobConflict继续上抛 |
| web_search_service.py | 空查询、工具名错误、次数上限结构化；提前校验；未知后端异常及UI错误回调脱敏；终止信号不上交模型重试 |
| companion_harness/tools.py | 已知工具条件由普通ValueError改为明确业务异常；附件两个入口互斥错误给出具体字段 |
| agent_core/tools.py | 已知工具条件使用明确业务异常；学习线索拒绝通过共用入口返回 |
| learning_observations.py | 程序写定的参数拒绝改成业务异常，保留具体原话证据、主题、状态规则说明；不把未知数据库异常冒充参数错误 |
| learning_eval/tests/test_error_bypasses.py | 新增权限、调度恢复、附件冲突、搜索拒绝、直接不可用、未知异常脱敏和预算终止测试 |
| 本文 | 教学副本，同步到指定Obsidian目录 |

## 数据流

修改前：用户请求 → 主模型理解意图/委派 → 子模型生成工具调用 → 入口检查 → 有的返回纯文本、有的抛异常、有的返回不可用字典 → 模型面对不同格式猜原因。

修改后：

```text
用户请求
→ 主模型理解意图，必要时调用start_task
→ 调度工具参数检查；失败返回统一回执，保留recovery_id
→ 子任务收到角色工具
→ 模型生成tool_call
→ ScopedTools检查用户限制与角色权限
   ├─ 禁止写入/无工具能力 → error_feedback → not_started
   └─ 允许 → Pydantic结构校验
       ├─ 参数不合格 → tool_error → not_started
       └─ 进入执行器、工具函数、业务服务
           ├─ 明确业务拒绝 → 业务异常 → tool_error
           ├─ 未知异常 → 脱敏，execution_state=unknown
           ├─ 直接返回unavailable/failed → 共用包装，保留来源范围
           └─ 成功 → 保持原保存/查询回执
→ 错误ToolMessage交回模型
→ 原恢复机制依据同一操作和真实成功回执解除匹配错误
→ 交卷/主模型回复
```

附件冲突发生在 `workspace.asset` 访问之前，不读取文件、不进入仓库，所以可以确定标记 not_started。

学习线索则由 `learning_records → LearningObservations.observe → 当前用户项目的记录库` 处理。类型正确之后仍须校验引用来自真实用户原话、主题归属和状态规则。规则拒绝保留明确说明；未知数据库故障不能仅因为抛出ValueError就认定“没写过”。

## 三个关键区别

1. **未开始不等于自动允许重试。** 参数错可以修；用户禁止写入必须遵守，不能换工具绕过。
2. **unknown不等于一定写入。** 它表示程序不能证明没有副作用，模型应先核对状态；本批没有新增自动重试。
3. **终止信号不是普通工具错误。** 取消、预算耗尽、修复次数上限、执行冲突仍应进入原终止链路，不能鼓励模型再调用。

`DocumentError` 虽保留历史名称，现在也是明确业务错误的载体；本批没有为每个工具新造一套错误系统。它是ValueError子类，兼容原来捕获ValueError的调用者。

## 验证与结果

使用 `.venv-deepagents`，脚本模型与临时数据，不调用真实MiniMax。

- 先运行4项新测试，观察到3项缺字段错误和1项业务错误不明确的失败。
- 初批相关回归99项通过。
- 再补“直接返回不可用”的测试，先观察缺少ok字段的失败，再接入统一包装。
- 扩展相关回归156项通过，报告为 `learning_eval/reports/error-bypasses-regression.txt`。
- 脱敏与终止专项8项通过；最终主调度字段兼容复核保存在 `learning_eval/reports/error-bypasses-focused.txt`。这些测试与扩展回归重合，不能简单相加当成独立案例数。

复现专项：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_error_bypasses -q
```

## 动手练习

1. 同时传filename和file_ref，观察error.field和execution_state，解释为何没读文件。
2. 对照用户禁止写入和参数错误，说明两者为什么都未开始，但只有后者能直接纠参。
3. 模拟后端抛出带SECRET的OSError，检查模型反馈和UI回调都不含SECRET。
4. 阅读主调度回执，找出新的error对象与保留的recovery_id，解释兼容字段为什么暂时不能删。

## 当前限制

本批统一的是已识别的工具执行链路旁路，不是把应用所有HTTP、UI、数据库内部异常改成同一种格式。未知底层故障仍保守报告unknown；服务中尚未定义业务异常的故障不会凭空给出精准修复建议。未开展真实模型对照，因此没有“模型错误率降低多少”的结论。
