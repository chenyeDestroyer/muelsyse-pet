# Codex式会话控制实现计划

> 本次范围已获用户批准：会话恢复、输入排队、运行中调整；保留现有业务工具与安全校验。

**目标**：原样恢复使用原job检查点；繁忙期间输入不丢失；语义区分排队与调整；调整在安全边界结束旧attempt并以同一job续做。

**实现边界**：复用JobStore、DurableContext、RunControl和原工具策略。输入单独落库，未启动前不进入普通聊天正文。调整不是原生进程内存快照恢复，而是保持job身份的安全中断与新attempt。原样resume保留原图身份。此处输入队列不实现跨job任意依赖图或任意阶段语义回退。

## 1. 基线与保护

- [x] 阅读实际入口、图检查点、工具回执和权限检查。
- [x] 备份涉及文件至learning_eval/reports/session-control-20261027/before-source。
- [x] 运行既有运行控制、图恢复和自然续聊基线，保留真实输出。

## 2. 排队与输入生命周期

- [x] 新增learning_eval/tests/test_session_control.py，先复现BusyError及resume被改为followup。
- [x] 新增companion_harness/input_store.py：SQLite用户隔离、命令去重、FIFO、状态转换、运行后重开、队列上限。
- [x] 新增conversation_control.py：submit包装、队列接收/派发/暂停/取消、预留run_id、显式steer原工作归属。
- [x] app_runtime.py将原submit作为立即启动路径；原样resume直接claim旧job，steer绑定旧job；结束后再派发下一项。
- [x] 通过模型和工具安全边界处理auto输入；明确queue不触发模型分类。

## 3. 语义调整与恢复

- [x] 新增agent_core/live_inputs.py，限定resolve_live_input只选择queue或steer，错误决定保留输入并安全停止。
- [x] RunControl增加异步边界和输入唤醒，串行化分类；已启动写入继续受原shield与回执保护。
- [x] 主Agent、专业Agent的模型/工具边界接入检查；wait_tasks等待可被新输入唤醒。
- [x] continuation.py支持语义resume以及显式steer更新；不对所有resume强制fresh_continuation。
- [x] 输入接收时不发布新一轮start；调整接受后保留旧结果，进入同job的新attempt，新增限制绑定新TurnContext。

## 4. 产品入口

- [x] ChatRequest增加input_mode与expected_run_id，HTTP透传，旧调用兼容。
- [x] 队列提供查询、取消、显式继续接口；重启或用户停止后保留待办，不擅自执行。
- [x] 网页和桌宠运行中仍能提交输入；当前流式回答不被新提交清空；显示排队/调整状态。

## 5. 验证与教学

- [x] 专项测试覆盖FIFO、重入、重复命令、不同用户、重启、取消、过期run_id、语义分类、失败分类、连续调整、已开始写入与未知写入。
- [x] 使用真实SQLite/临时工作区/脚本模型验证single与multi恢复及限制；不把脚本模型称为真实模型。
- [x] 跑相关回归与JS语法检查；需要时运行隔离真实模型定向测试，完整保留用量与失败。
- [x] 新增下一编号Obsidian课程，逐文件记录修改前后数据流、验证结果和限制；面试笔记仍每题四点，详稿单独链接。
