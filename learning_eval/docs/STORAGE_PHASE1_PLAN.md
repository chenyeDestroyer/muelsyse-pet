# 存储第一批 Implementation Plan

**Goal:** 统一现有路径规则和会话保存入口，保持物理路径、数据库表、消息编号、返回协议及恢复机制兼容。

**Architecture:** `project_storage.py` 提供无写入副作用的路径值对象；`conversation_service.py` 提供界面与Agent两种保存适配器。现有仓库继续负责SQL及事务，不合并数据库，不迁移或删除真实资料。本批不决定第二批的原文主库归属。

**Tech Stack:** Python3.11、dataclasses、现有SQLite仓库、unittest；不增加依赖，不调用收费模型。

用户已批准本批实施，在当前含有其他进行中改动的工作目录顺序执行；不建立其他聊天或子Agent，不提交其他改动。已有 `docs/DATA_ARCHITECTURE_SIMPLIFICATION.md` 是设计盘点，本批另记实现范围。

## 1. 路径合同

- [x] 先在 `learning_eval/tests/test_storage_phase1.py` 验证 `SessionPaths`、`ProjectPaths` 和请求目录帮助函数尚不存在，保存红灯结果。
- [x] 在 `companion_harness/project_storage.py` 增加不可变路径对象：会话/任务/图数据库；默认哈希项目与已登记自定义项目；学习库、记忆库、笔记、附件、导出、知识与请求目录。
- [x] 路径对象构造不能创建目录；自定义项目继续执行原有目录身份验证；请求编号不能越出请求目录。
- [x] `session_repository.py`、`AppRuntime`、`ProjectWorkspace`、正式入口和请求计费使用同一规则；老 `harness_root()` / `workspace.identity()` 继续兼容。

## 2. 保存合同

- [x] 新增 `conversation_service.py`，界面适配器集中用户/回答/系统消息、交付元数据及摘要投影；Agent适配器集中原文、关联回答、交付元数据和显示历史导入。
- [x] 保留原角色名、`ui-<position>`、附件回执返回值和最后一条相同回答去重语义。
- [x] 先写真实临时SQLite测试：旧数据重开、历史重复导入不重复、回答/结果同事务回滚、来源编号及阶段用量保存。
- [x] 正式入口、`turn_lifecycle.py`、`request_accounting.py`、`AppRuntime` 及旧 `append_assistant_once()` 转交统一入口；侧栏仍通过兼容仓库适配。

## 3. 验证和交付

- [x] 修改前运行 delivery、resume_execution、light_continuation、run_control、fastapi_web、fastapi_media，保存基线。
- [x] 新增测试命令：`.venv-deepagents/Scripts/python.exe -B -X utf8 -m unittest learning_eval.tests.test_storage_phase1 -v`，先失败后全部通过。
- [x] 执行相关恢复、消息、业务、附件、HTTP和来源回归；超时或失败如实定位，不改验收绕过失败。
- [x] 抽查真实数据只读快照；本次测试只在临时目录创建数据，不用正式库构造业务对象。
- [x] 保存存储地图与详细 lesson：修改前后行为、逐文件职责、调用流、实际结果、动手练习、未迁移两套消息的限制。
- [x] 检查Obsidian当前最大课号，使用新编号同步，校验两份文件SHA256；不覆盖旧课。

本批的回归证明接口、落点和保存行为兼容；不声称已经合并两套原文表、去重PDF原件、执行200轮真实模型评测或证明所有未来场景都无缺陷。

## 实际结果

新增12项存储合同通过；修改前71项基线通过；8项现有路径对照通过。最终全量378项中375通过、1跳过、2个HTTP连接错误，未宣称全绿。鉴权连接错误在修改前快照中亦复现；分块请求连接异常待专项排查。完整汇总见 learning_eval/reports/storage-phase1-verification.json；课程已整理为 lesson 138。
