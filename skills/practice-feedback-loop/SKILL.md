---
name: practice-feedback-loop
description: 当用户明确要求出题、批改、原样保存题干、进行阶段练习或同步批改证据时使用；只查记录或普通讲解不激活。
license: Proprietary
metadata:
  muelsyse.version: "1"
  muelsyse.roles: "practice,learning"
allowed-tools: practice_records save_practice_note learning_progress
---

# 练习反馈闭环

Skill 只编排已有角色和工具，不授予出题、写笔记、批改或推进计划的权限。每一步仍须满足用户原文、角色权限、`tool_scope` 和工具校验。

## 顺序

1. `practice` 用 `practice_records(create)` 创建练习，带稳定的 `operation_key`、参考答案和评分依据。普通练习使用 `mode=standalone`；只有已确认计划的真实阶段练习使用 `mode=stage`。
2. 创建成功后取得回执中的真实 `archive_id`。用户要求原样保存题干时，再由 `learning` 调用 `save_practice_note(archive_id)`；不要让模型重抄题干，也不要在编号返回前声称已保存。
3. 批改前由 `practice` 读取真实题目，使用 `practice_records(assess)` 保存用户原始作答与批改。一次答对或一次批改结果不等于已经掌握。
4. 阶段练习批改产生真实 `event_id` 后，由 `learning` 依次执行 `learning_progress(read)` 与 `learning_progress(sync)`。同步证据不自动推进或确认计划阶段。

任一步失败就保留已取得的真实回执并报告停止点，不编造后续编号或成功状态。
