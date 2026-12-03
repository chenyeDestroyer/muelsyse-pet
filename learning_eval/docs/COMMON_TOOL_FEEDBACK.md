# 共用工具错误反馈：设计与教学

## 学习目标
像不同申请表共用一个退件窗口：每个工具负责自己的参数契约，公共转换器负责把校验错误解释给调用者。理解 Schema、执行前校验、ToolMessage 三者的区别。

## 修改前后
之前已有统一入口校验和字段路径反馈，但没有统一的期望类型、实际类型与执行状态；未知异常的返回外形也不一致。
现在复用 companion_harness/document_errors.py，保留 error.code、error.fields 等兼容字段，并补充 expected、received_type。外层补充 ok、tool 和 execution_state。内部异常不会自动被认为是“工具没执行”。

## 修改文件与职责
- companion_harness/document_errors.py：共用异常转换，支持 Pydantic 自动字段提取；已知业务异常继续保留原始业务错误协议。
- agent_core/agents.py：ScopedTools 在进入执行器前后标记状态，将公共反馈作为与原 tool_call_id 对应的 error ToolMessage 返回。
- learning_eval/tests/test_common_tool_feedback.py：验证嵌套字段、缺失字段、脱敏及实际中间件执行边界。
- 本文：本批修改的课程副本与实现说明。

## 执行与数据流
用户请求 → 主 Agent 委派任务 → 原子 Agent 已有任务消息和工具 Schema → 模型生成 tool_call → ScopedTools 进行权限及 Schema 校验。

失败分支：Pydantic ValidationError → tool_error → validation_fields → 仅提取路径、固定错误说明和输入类型 → error ToolMessage（保留原调用 ID）→ 原 Agent 下一轮看到错误并决定修正。该分支不会进入工具函数、服务或数据库。

成功分支：进入 execute_tool / durable.tool → 工具函数 → 相应业务服务 → 按工具需要读写数据库 → 真实回执返回。若此时抛异常，反馈 execution_state=unknown；不能仅凭校验异常类型断言数据库没有写入。已知业务异常的版本、角色等安全恢复信息继续保留。

单 Agent 也复用 ScopedTools。主 Agent 调度工具已有调用公共转换器并提取 error 的逻辑，因此也能获得新增字段详情；调度器暂保留原有顶层协议，不强行统一所有协议外形。

## 关键概念与实现取舍
1. 契约由各工具提供；本次不修改各工具 Schema。
2. received_type 只表示 object、array 等类型，不回传原始输入。
3. expected 对常见类型给出机器可读值；复杂枚举、正则及业务约束用 see_tool_schema，模型仍需参考已经收到的 Schema，不猜造具体要求。
4. 最多回传12条字段错误，延续已有长度限制。不会复制完整任务、原始参数或全量 Schema，避免重复上下文和泄露。
5. 不增加自动重新委派、自动重试或新的全局三次限制。现有计划纠错预算仍按原规则工作。

## 验证步骤与实际结果
运行：`.venv-deepagents/Scripts/python.exe -m unittest learning_eval.tests.test_common_tool_feedback learning_eval.tests.test_tool_contracts learning_eval.tests.test_plan_parameter_repair -q`。

三个基础用例先复现缺失 received_type、ok 等字段，修改后三个均通过。三组测试共29项全部通过（2026-10-26，16.847秒），包括错误参数不进入执行器、内部校验失败不误报未执行、主调度器字段反馈、计划错误修复及既有停止边界。本次不调用真实模型，不等同于 MiniMax 实测。

受限环境的Windows事件循环曾阻塞于socketpair初始化；经正常本地权限运行上述离线测试后通过。没有修改应用事件循环或测试逻辑绕过此问题。

## 自己动手
把测试工具 ids 的输入从列表改为对象，观察 expected=array、received_type=object；再恢复列表，验证工具能执行。解释为什么工具内部抛出 ValidationError 也不能保证未发生写入。

## 当前限制
只统一异常反馈，不将所有历史工具的字符串失败结果重新解析为结构化异常。业务异常 as_tool_error 的正文由业务模块负责保持安全。复杂字段约束依赖实际 Schema；本次没有保证模型每次都能改对。
