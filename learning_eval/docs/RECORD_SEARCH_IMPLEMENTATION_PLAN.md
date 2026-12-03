# 模糊业务记录定位 Implementation Plan

**Goal:** 已有 learning/practice 子Agent可模糊查候选、按真实编号回读、必要时追问；候选与事实明确分开。

**Architecture:** 原有分工和两个执行器不变。新增独立可重建索引，在现有learning.sqlite内保存授权记录搜索副本及分批向量缓存；每次搜索先与原表对账，网络请求在事务外执行。真实编号/主题集合接回SQL查询；候选快照按用户与会话持久化，下一轮作为参考数据提供。

**Tech Stack:** Python3.11、SQLite、现有LangChain/OpenAI兼容embedding客户端；不新增数据库服务。

本轮开始时未发现Git元数据，先保存文件备份；期间项目已另行初始化Git。本轮不提交或更改暂存区。按用户授权在当前会话直接执行，不建立新聊天或子Agent。全部测试及报告位于learning_eval。

- [x] 先写隔离SQLite测试并观察失败：旧记录定位、类型权限、精确回读/主题范围、候选和事实证据分离。
- [x] 新增record_search.py：源记录适配、内容版本、分块索引、混合排序、有限分批缓存、降级、持久化候选。
- [x] 新增record_embeddings.py：独立记录实际embedding调用与provider usage；失败也写账本；没有usage标未知。
- [x] 增强旧仓库查询：topics_exact与真实record_id/attempt_id，校验参数并保持原默认行为。
- [x] 新增共享record_search工具，代码依据CURRENT_ACTOR限制类型；仅分给learning/practice，单Agent共享同一实现。
- [x] 精确读取候选时核对版本；角色说明规定不能用候选排序充当时间/数量统计，歧义影响结果时交主Agent追问。
- [x] 将有界历史候选注入正式上下文，保留原请求以理解“第二个”；从磁盘读取可跨workspace/进程恢复。
- [x] 增加本地测试：更新/删除、向量失效、索引中断恢复、非法/非有限向量、无服务降级、跨用户/项目/会话隔离及只读业务不变。
- [x] 真实embedding与真实主子Agent验证：模糊学习详情、模糊练习定位后最新三次分数、歧义追问和重建workspace后回答补充。
- [x] 回归第一步与来源/上下文相关测试，保存所有真实尝试与usage，不把失败尝试抹去。
- [x] 写初学者课程、练习和限制，重新检查最大课号，以CreateNew写入Obsidian并校验哈希。

验收：精确数据必须出自原表；候选TopK不是全库统计；两个子角色不能越权；向量缺失不能伪称全库不存在；模拟向量与真实模型测试分别报告。
