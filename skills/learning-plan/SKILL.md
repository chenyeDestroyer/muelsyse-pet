---
name: learning-plan
description: 当用户明确要求制定、回答追问、修改、确认、推进、跳转或插入学习计划阶段时使用；普通学习建议不创建计划。
license: Proprietary
metadata:
  muelsyse.version: "1"
  muelsyse.roles: "learning,research"
allowed-tools: study_plan document_prepare document_outline document_read_sections document_analysis_submit document_analysis_read
---

# 学习计划

Skill 只规定流程，不授予写入或工具权限。所有计划操作继续服从用户原文、角色权限、`tool_scope`、版本检查和工具回执。

## 从追问到确认

1. 先读取当前计划。目标、基础或时间安排不足时，由 `learning` 执行 `begin`，再用 `ask` 保存一个问题及 2～4 个真实选项；成功后结束本轮并等待用户。
2. 用户回答后用 `answer` 保存原话。信息仍不足就继续追问，不替用户补答案。
3. 信息充分后用 `create` 保存 `draft`。草案不是已确认计划；只有用户明确确认后才调用 `confirm`。

## 修改与推进

- 修改、推进、跳转或插入前先 `read/current`，使用真实计划编号、阶段编号和版本。
- 自然语言修改保持 `draft`；`advance` 需要用户确认；`jump` 只切换目标阶段，不把中间阶段标为完成。
- 基于资料制定计划时，先由 `research` 返回真实 `analysis_id`，再由 `learning` 读取分析并保存真实来源章节。
