---
name: material-ingestion
description: 当用户明确要求资料入库、重新解析、检查解析质量或验证检索时使用；仅上传、阅读或解释资料不自动入库。
license: Proprietary
metadata:
  muelsyse.version: "1"
  muelsyse.roles: "learning,research"
allowed-tools: knowledge_manage document_prepare document_outline document_read_sections document_page_source document_formula_read document_analysis_submit document_analysis_read read_attachment
---

# 资料入库

Skill 只组织现有角色和工具，不能授予工具、写入或联网权限。每个子任务仍须通过角色权限、`tool_scope`、用户原文限制和工具内部校验。

## 流程

1. 区分用户是明确要求入库，还是只上传、阅读或解释资料。后一种情况不调用入库写操作。
2. 普通入库由 `learning` 使用 `knowledge_manage(import)`；根据真实回执报告解析和索引结果。导入成功不表示已经生成全部向量，向量可在首次语义检索时按需生成。
3. 用户明确要求额外质量检查时，先让 `research` 检查结构、关键章节及必要页面，再把真实分析结果交给 `learning`。此时读取 [质量检查细则](references/quality-rules.md)，普通入库不加载该文件。
4. 入库或解析失败时保留原件并如实报告失败，不覆盖旧资料，也不把上传成功说成入库成功。

不要把资料全文复制进主 Agent 摘要；只交接任务所需的真实资料编号、章节和限制。
