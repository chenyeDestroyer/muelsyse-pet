# 主 Agent 工具格式专项验证

运行离线故障注入（不连接真实模型）：

```powershell
.\.venv-deepagents\Scripts\python.exe -X utf8 -m unittest learning_eval.tests.test_tool_protocol learning_eval.tests.test_trace_translation.TraceTranslationTests.test_tool_format_repair_is_readable_and_not_reported_as_saved -q
```

测试包括：无法解析的参数、正常/损坏混合批次、重复/缺失调用编号、超过六个调用、连续失败、口头成功不能消除待修复状态、已完成任务 key 去重、决策预算、四次调用48个夹具token的用量核对、SQLite停止恢复、真实ChatOpenAI的HTTP序列化、strict schema、普通流式正文、strict不支持时不静默重发、设置保存和中文日志。

2026-10-22最终专项：15项全部通过，3.720秒。结果见 ../reports/tool-protocol-tests.log。

扩大回归首次运行：68项，67项通过，1项网页启动错误，72.204秒。错误是web_api/app.py导入不存在的web_api.docs，未进入网页业务；本批没有修改web_api。原始结果保留在 ../reports/tool-protocol-regression.log。随后共享工作区出现该模块，单独重跑受阻的网页恢复测试：1项通过，16.868秒，见 ../reports/tool-protocol-browser-recheck.log。这是首次回归加单项复测，不伪称同一批68项全通过。

这些是模拟模型、隔离业务副作用、实际SDK/SQLite/Chromium的工程验证，不是线上模型可靠性测量。未调用真实模型，未验证真实服务是否兑现strict保证。

配置：网页设置的“聊天模型”组提供PET_SUPERVISOR_STRICT_TOOLS，保存后需重启。auto默认只识别官方OpenAI地址或DeepSeek /beta；on用于用户确认支持strict的兼容服务；off不发送strict字段。本地检查和一次纠错在三个模式中均保留。程序不改写服务地址，也不因HTTP400自动关闭strict并重发。

依据：[LangChain bind_tools](https://reference.langchain.com/python/langchain-openai/chat_models/base/BaseChatOpenAI/bind_tools)、[DeepSeek工具调用](https://api-docs.deepseek.com/guides/tool_calls/)。格式正确仍须通过权限、业务校验与真实回执验收。
