# 全范围业务记录查询 Implementation Plan

> **For agentic workers:** 使用 executing-plans 按任务执行；本任务不委派子 Agent。用户已于 2026-10-22 批准先实现第一步，无需再次请求设计批准。当前目录不是 Git 仓库，以外部文件备份保留修改前版本。

**Goal:** 让现有练习与学习工具在可信用户/项目的全部业务记录中先筛选、再排序和分页，解决最近20条窗口漏查。

**Architecture:** 仓库层实现参数化 SQL，公共模块校验条件并生成分页回执；原有 practice_records/learning_records 读取分支暴露这些条件。现有角色目录和工具工厂继续装配，两种执行器共享。题目档案与作答分别查询；待复习先确定每主题最新记录，再筛状态。

**Tech Stack:** Python 3.11、SQLite、现有 LangChain 工具与主子 Agent；不引入语义索引或新数据库。

## 接口约定

- 练习 list 新增 record_type=archives/attempts、真实archive_id限定题目、topic（大小写无关字面包含）、filter_status、start_time/end_time、order=asc/desc、limit=1..100、offset>=0。
- 学习 list/review 新增 filter_status、start_time/end_time、order、limit、offset；list 可 latest_only。旧 status 参数仍仅用于 record 写入，避免默认 learning 意外限制读查询。
- 日期时间支持 YYYY-MM-DD（本机时区零点）或有时区的 ISO 时间；范围为 [start_time,end_time)。拒绝无时区时间和反向范围。
- 练习档案按创建时间；作答按提交记录 created_at；学习记录按 created_at。并列时使用稳定次级编号。updated_at 不冒充精确批改时间。
- 返回 records、total_matches、has_more、next_offset、query（实际条件、排序和时间字段）；保留 query_result 的来源/范围/状态。
- 项目由 workspace 固定，用户由 repository 固定，不让模型传数据库路径或任意 SQL。
- 保留 recent/pending_review 等内部旧入口以及现有 create/read/current/assess/record 行为。

## Task 1：先建立失败测试

- [x] 新增 learning_eval/tests/test_record_queries.py，使用隔离真实 SQLite。
- [x] 复现旧主题在最近20条外的遗漏；仓库新接口缺失要明确失败。
- [x] 覆盖最早/最近、作答与题目、日期与时区、分页、状态最新语义、字面通配符、归属隔离、非法参数。
- [x] 运行测试并记录预期失败后才修改业务代码。

## Task 2：仓库层

- [x] 新增 record_queries.py：参数校验、日期归一、查询快照与分页回执。
- [x] practice_repository.py 增加 query，档案与作答查询分开，作答关联父题主题与用户。
- [x] learning_repository.py 增加 query，latest_only 用每主题最大 id，状态和时间过滤在外层。
- [x] SELECT 使用绑定参数；排序、表名和字段只来自代码白名单。

## Task 3：工具集成

- [x] 修改 agent_core/tools.py 的两个只读分支，先过滤再分页，新增参数说明及数量回执。
- [x] 更新 agent_core/roles.py，说明题目/作答、最早/最近、无结果与范围边界。
- [x] 测试现有角色装配及单 Agent 共享工具，回归既有业务测试。

## Task 4：验证和课程

- [x] 隔离数据进行正式工具测试；模型脚本与真实模型调用分开标记。
- [x] 用已有真实聊天接口做小规模自然语言端到端检查，保存调用、参数、回执、usage。
- [x] 记录 offset 分页在并发写入时的限制；本轮不实现模糊语义定位和强制澄清协议。
- [x] 写教学笔记并同步 Obsidian 最大课号+1，校验一致性。
