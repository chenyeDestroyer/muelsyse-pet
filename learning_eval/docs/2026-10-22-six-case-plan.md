# 六题真实三组评测 Implementation Plan

> **For agentic workers:** 按 executing-plans 逐项执行；用户已授权当前会话实施与一次付费运行，不另开任务。

**Goal:** 将 T01/T05/T09/T13/T17/T21 接入原有网页和评分，保存一次真实 ABC 的证据。

**Architecture:** 共用现有 run_pair 和正式 run_turn，不复制 Agent。固定资料复制三份；每轮拍摄业务快照；程序验证存储契约，匿名模型核验语义和质量，费用分列。

**Tech Stack:** Python unittest / SQLite / LangChain，现有原生 JS 网页。

- [x] 在 `learning_eval/tests/test_benchmark_smoke.py` 增加案例、隔离资料、错误成果和四轮状态测试，先运行观察失败。
- [x] 新增 `benchmark_cases.py` 装配六题和资料；`benchmark_scoring.py` 核验逐轮数据库与原始题干，并校验评委 JSON 和引文。
- [x] 在 `ablation.py` 复用执行入口接入预设预算、逐轮快照和评分；每组写 JSONL，保持旧 S1–S4 行为。
- [x] 网页增加六题预算、完整多轮题目预览、逐轮答复；沿用成果链接和任务时间图。
- [x] 执行 `.venv-deepagents/Scripts/python.exe -B -X utf8 -m unittest learning_eval.tests.test_benchmark_smoke`，再执行统一离线测试，检查旧入口兼容。
- [x] 六题各 ABC 一轮真实调用，业务执行和评委用量分开；保存失败，不挑选重跑来隐藏失败。
- [x] 读取交付物核对自动评分；汇总逐题差异，验证网页和成果链接，写入新编号 Obsidian 课程。

本目录没有 Git 仓库，不创建提交；所有新评测实现仍位于 learning_eval。此次不修改正式 Agent 策略来迎合题目。n=1 不用于显著性或普遍优越性结论。

验证结果：本轮相关54项中53通过、1跳过；全量132项有1项FastAPI迁移相关失败，保留日志。真实18组与独立补评全部保存，课程同步路径另见implementation-validation。
