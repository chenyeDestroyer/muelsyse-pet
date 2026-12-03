# Lesson 247　流式回复从刷新到中断存档如何保留全文

## 学习目标

想象正在听写一篇文章。一直听的人收到了每一句，中途回到教室的人要看黑板上的抄本。如果黑板满了以后只保留最后几段，两个读者拿到的文章就不一样。桌宠的“黑板”对应当前任务快照和中断检查点。本课练习用刷新、重连和故障交付验证正文完整性。

## 修改前的数据流

大模型的分块输出经过正式回复管线 → AppRuntime 接收 chunk 事件 → 拼接到主会话的 partial_answer → 每次拼接后只保留尾部 256,000 字符 → 保存到 jobs 的 SQLite 检查点。SSE 把单个大块拆成多个小事件并依次发送。打开页面一直在线的人可能已看过开头，刷新页面的人从 /api/state 拿到的快照却失去了开头。

如果此时运行器中断且没有另外提供完整正文，AppRuntime 从同一个 partial_answer 取回留下的文字 → 加上中断说明 → 经 SessionConversation 写入会话的 session_messages。这样，截断从内存传播到了两处持久化记录。正常完成时通常从终态取得完整 answer，所以只测正常结束无法发现这个问题。

## 修改后的数据流和职责

- `app_runtime.py` 在现有锁内把每个合法文本块追加到完整正文。活动状态、SQLite 检查点以及异常收尾共享这份完整文本。
- `learning_eval/tests/test_fastapi_web.py` 从正常 HTTP 聊天入口提交任务，暂停脚本运行器，读取 /api/state 和实际检查点，随后释放运行器并注入中断，从重新建立的仓库连接读取最终会话消息。
- `learning_eval/cases/badcases-v1.json` 记录故障的证据路径、严重程度和独立回归入口。
- `learning_eval/tests/test_plan_browser.py` 修正了这次全量回归中发现的测试清理竞态。网页显示阶段已推进时，后台可能还持有单用户作业文件锁。测试退出时现在等待工作线程结束，再回收临时目录。测试执行器超时会显示为失败。

SSE 的 8,192 字符分段仍逐段发送整份内容。它和原来的截断可以通过能否拼回原文来区分。对客户端，获取活动快照与一直订阅更新，应能得到同样的正文。

## 实际验证

输入由 4 个流式块组成，含 emoji、组合字符、换行和首尾标记，正文 304,011 个字符。修复前，刷新只能读到 256,000 个字符，SQLite 检查点相同。中断后的会话含固定前缀，共 256,019 个字符，应为 304,030。三条断言分别失败。

修复后用完全相同的输入和 HTTP 流程重跑。三条通道均通过长度与 UTF-8 字节 SHA-256 校验。真实 Windows 浏览器的计划推进用例也重新通过。本次模型输出和网络中断由脚本控制；HTTP 服务、运行任务、两处 SQLite 和重新读取的会话均走项目实际代码。历史 MiniMax 第六轮的成绩依然是 45/50。

可在项目虚拟环境运行 `python -m unittest -v learning_eval.tests.test_fastapi_web.FastAPIWebTests.test_long_partial_answer_survives_refresh_checkpoint_and_interruption`。对照 `learning_eval/reports/acceptance-1127-stream-red.log` 和 `learning_eval/reports/acceptance-1127-stream-complete-target.log`。

## 自己动手

把末尾标记换成自己的名字，再把正文分成尺寸不同的五块。分别在第二次、最后一次追加后查看活动快照，预测中断时应保存多长，再比较完整字节摘要。还可以仅让储存值丢掉首字符，观察为什么“末尾是否正常”这个断言抓不到问题。

## 当前限制

这项修改保证新接收的正文可以完整恢复。旧数据库里已经被截掉的前缀，只有找到另一份原始记录才能恢复。检查点沿用原有的整段保存方式；本次测试没有测量极大回答在高频小分块情况下的 SQLite 写入成本。
