# 主 Agent 工具格式修复实施计划

目标：损坏的工具参数在执行前被整批拒绝，允许一次模型修复，失败时明确报告；接入现有 LangChain strict 工具约束。

架构：新增 agent_core/tool_protocol.py 负责格式检查、合法纠错消息与 strict 绑定。runtime.py 保持原有调度与流式正文，持久化修复次数和待修复标志。strict 使用 auto/on/off，auto 仅对已识别的官方 OpenAI 地址和 DeepSeek beta 地址开启，不修改服务地址，不自动重发网络请求。

实施顺序：
- [x] 在 learning_eval/tests/test_tool_protocol.py 添加真实主循环故障注入测试，确认旧实现失败。
- [x] 实现格式检查、一次修复、检查点恢复；非法批次的正常调用也不执行。原始损坏参数不进入下一次模型请求。
- [x] 使用 bind_tools(strict=True)，在设置页和 .env.example 提供兼容选项，验证发出的真实 HTTP 请求结构。
- [x] 检查恢复、流式输出、用量、决策与时间预算；故障注入无需真实模型消费。
- [x] 将结果、逐文件职责、教学解释、练习和限制写入 lesson 121，并同步 Obsidian，核对哈希。

验证：最终专项15/15通过；扩大回归首次67/68，独立网页模块补齐后受阻测试单独1/1通过。分别保留tool-protocol-tests.log、tool-protocol-regression.log、tool-protocol-browser-recheck.log。未调用真实模型。

验收：修复后只执行一次；连续失败停止；混合批次无副作用；损坏调用不残留于请求协议；缺字段仍走现有字段反馈；已成功写入不重做；恢复不重置修复预算；修复调用计入用量；strict 请求包含 required 与 additionalProperties=false；未知兼容服务默认不强制 strict。

边界：本批只处理主 Agent 工具调用格式，不更改子 Agent 历史、长上下文、记忆策略或网络重试；strict 限制结构，不保证任务语义正确。无 Git 元数据，无法创建提交，保留可审阅的文件和测试报告。
