# 自动学习线索与可纠正复习 Implementation Plan

**Goal:** 已确认需求：自动保存有原文依据的学习线索，允许自然语言纠正和复习偏好，按真实记录推荐复习。

**Architecture:** 复用成功轮次的记忆提取调用，输出 memory facts 与 learning observations 两类结果。学习状态仍在 learning.sqlite/learning_records；新增证据表关联消息、主题与写入回执。复习偏好由证据表最近一次明确设置计算，不复制掌握状态。沿用主 Agent → learning 子 Agent → learning_records。

**Tech Stack:** Python、SQLite、LangChain、现有请求账本与上下文装配器。

已批准本轮实施；不启动子代理，不提交混有其他工作内容的 Git 更改。

- [x] 添加隔离回归测试：普通提问、困难、自报理解、仅暂停复习、弱证据不降级、重复消息、来源校验、用户隔离。
- [x] 实现 learning_observations.py：事务内写证据与兼容学习记录；有界候选、稳定主题键、保留更强证据、复习筛选。
- [x] 扩展已有 learning_records 工具与角色说明，不另建平行工具体系。
- [x] 扩展 MemoryStore.learn 联合提取；引擎只传当前真实用户原话、项目 repository；原有单独记忆调用保持兼容。
- [x] 测试原有学习查询、记忆、工具策略；真实模型闭环使用合成用户与隔离 SQLite，保存消息/工具/状态/usage。
- [x] 新建 Obsidian 课程：lesson 154，逐文件职责、准确消息与数据库路径、完整真实场景、实际结果与限制；已同步指定资料库并核对哈希。

真实测试发现并修正：已有topic_key不应强制重复topic；同消息状态与偏好分两次调用应补全偏好；泛泛复习不列暂停项作备选；自动提取必须有topic_quote，避免主对话正在澄清而轮末按最近记录猜测写入。后续消息使用CURRENT_LEARNING_SOURCE绑定当前原话与消息编号，练习原始作答身份保持不变。

边界：问题只是弱线索；不从助手讲解推断掌握；无掌握百分比；当前不回填全部旧聊天、不做定时提醒；明确用户纠正优先；不记录指令应同时约束自动与工具写入。自然语言归类仍可能判断错误，保存来源以支持检查与纠正。
