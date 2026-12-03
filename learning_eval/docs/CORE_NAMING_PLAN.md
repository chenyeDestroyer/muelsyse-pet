# 核心文件命名与旧入口清理 Implementation Plan

**Goal:** 保留当前业务行为，明确应用运行器、Agent 协调器和请求流水线的职责；将旧实验入口移出正式源码树。

**Architecture:** `AppRuntime → companion_harness.request_pipeline → agent_core.coordination/agents`。评测与测试直接导入正式实现。旧目录先备份到项目外；业务数据、原始评测报告、历史课程不做批量改写。

**Tech Stack:** Python 3.11、unittest、FastAPI、WebSocket JSON-RPC。

1. 检查引用、备份将修改的源码及三个旧目录；保存清单。
2. 重命名 `agent_core/runtime.py` 为 `coordination.py`，`companion_harness/engine.py` 为 `request_pipeline.py`。更新导入、模块名判断和测试 patch 目标。
3. 将旧评测导入迁到 learning_eval，调整目录契约测试；移除 async_agent_lab、agent_eval_lab、evaluation 和旧调试配置。保留历史数据路径解析。
4. 核查独立示例是否参与正式调用；仅移出确认独立的旧多 Agent 练习。保留有业务调用的旧流程模块。
5. 验证：源码语法与导入、当前 CLI、任务协调、请求准备、恢复、RPC/桌面入口相关离线测试；记录实际结果，不调用付费模型。
6. 更新当前 README，新增 Obsidian 课程：对象跨文件引用、启动与请求生命周期、Request、工作区、策略快照、模型客户端。

本轮依据用户明确指令在现有工作区整理；完整保留已有未提交业务修改。测试若暴露无关既有问题，单独记录。
