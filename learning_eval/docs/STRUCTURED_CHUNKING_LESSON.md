# 从“剪纸条”到“按题目整理”：结构分块与跨页上下文

本课对应 2026-10-23 的实际修改。读者可以有一点 Python 基础，但不需要先懂向量数据库。

## 1. 学习目标：先用一个生活例子理解

假设你把答案册剪成纸条，方便以后查找。

以前的做法是拿尺子量：每 1000 个字剪一张，下一张往回重叠 200 个字。这样简单，但剪刀可能落在矩阵中间。前面的题目条件与后面的计算结果也可能落到不同纸条上。

本次的做法是先认出“第几题、哪些段落、哪些公式”，再整理：

- **完整页**像原书，保存原样，随时核对。
- **小分块**像检索卡片，方便快速定位。
- **父级上下文**像一道题的完整文件夹，里面可以装来自几页的解答。

查到某张卡片后，程序能找回它所属的题目文件夹。这里的“父级”是内容归属，和主 Agent、子 Agent 的层级没有关系。

学完本课，尝试自己回答：为什么页码要保留，但不能把“一页”当作唯一的知识单位？为什么 Embedding 不负责切块？什么情况下返回 `complete=false`？

## 2. 修改前后行为

| 事项 | 修改前 | 本次已实现 |
| --- | --- | --- |
| 页内分块 | 1000 字符，步长 800 | 先题目/标题，再段落，保护公式，目标 1000 字符 |
| 公式边界 | 可能切到公式内部 | 不在已识别的数学范围内切分 |
| 长段落 | 固定位置切 | 优先句末或空白；无合适边界的普通正文才退到字符位置 |
| 一题跨几页 | 需要 Agent 自己再找 | 同一个父级可关联多页 |
| 搜索返回 | 小块和引用 | 小块、页码、来源偏移，以及预算内的父级正文 |
| 后续读取 | 只能按资料/页面编号读取 | 原工具也支持父级编号，安全分页 |
| 老数据库 | 只有原有列 | 增加列和父级表，旧记录继续可查；重新导入时升级分块 |
| 重复导入 | 只看内容哈希 | 同时检查分块版本，不漏掉算法升级 |

本次没有重新 OCR，也没有改变 PDF、JSON、Markdown 的转写正文。修复的是“如何组织和检索已有正文”。

## 3. 改了哪些文件，各自负责什么

### `companion_harness/knowledge_chunking.py`：本地分块器

这是新增的纯 Python 模块，不调用大模型。

- `protected_spans()`：找不能切入的范围，支持 `$...$`、`$$...$$`、`\(...\)`、`\[...\]`、配对的 LaTeX 环境、Markdown 代码围栏。
- `marker()`：通过显式格式识别标题与题号，如 `1、`、`第1题`、Markdown 标题；不把 `（1）`、`①`、`步骤1`当成新题，也排除 `3.14` 这类小数。
- `atoms()`：得到保留原文起止位置的段落/安全片段，拼回去必须与输入完全相同，包含空白。
- `build_index()`：组织题目/章节父级，并在同一父级、同一页面内组合小块。新题或新标题出现时结束上一组。
- `read_window()`：按预算读取；若终点落进公式，提前停在公式前，不输出半截公式。

最终分块版本是 `structure-math-v2`。字符长度目标是 1000，不是严格 1000，也不是 1000 Token。一条完整长公式允许超过目标，并标记 `oversized_atom`。如果数学定界符没有闭合，拒绝发布这次新索引，让用户先修正正文；原知识库保留。

### `companion_harness/knowledge.py`：数据库和检索

它负责兼容迁移、完整页保存、小块和父级写入、关键词/向量融合检索，以及读取父级。

`replace_pdf()` 在一个 SQLite 事务中重建指定资料的页面索引和跨页父级。事务像一次“全部交卷”：写到第二页出错，不能只留下第一页的新版本。

正文内容一样，但分块版本变了，也要重新分块。正文和分块版本都没变时，返回 `duplicate=true`，保留向量缓存。

另有两个保护：删除单页时使涉及它的旧父级失效，避免从父级读回已经删除的条件；向量请求期间若发生重新入库，写回时核对小块原文，禁止把旧向量贴到新内容上，并提示重新检索。

### `companion_harness/tools.py`：提供给子 Agent 的入口

沿用原有主子 Agent 分工，没有给主 Agent 增加直接查库工具，也没有新增一个替代工具。

- `knowledge_search` 增强为 `context='auto'` 或 `'none'`。
- `knowledge_read` 增强为同时接受页面编号和搜索返回的 `parent_id`。
- research、practice、learning 原有的知识工具分配保持不变。

### `learning_eval/tests/test_structured_chunking.py`：合成数据自动测试

17 项定向测试覆盖题目条件、跨页续题、原文偏移、长公式、代码和环境边界、中文句末、安全分页、上下文预算、父级去重、旧库迁移、重复入库、事务回滚、删除页、并发重新入库，以及探针的用量回执。

测试里构造了能让旧代码切坏公式的内容，先确认旧行为失败，再实现修复。这些测试不读取真实教材，也不访问服务商。

### `learning_eval/structured_chunking_probe.py`：真实资料验证

默认只在本机验证；`--publish` 才更新正式知识库；`--semantic` 才调用已配置的向量服务。

它先备份，使用私有数据库副本验证，再发布指定资料；逐页核对原文覆盖、逐个检查数学范围、重建父级来源、执行实际工具查询，并比较其他资料是否改变。真实正文、完整工具结果和数据库副本放在 `data/structured_chunking_runs/`，不写入评测公共报告。

其中 `ProbeEmbedding` 专门记录本次探针真实服务请求的 usage；它不是本轮对正式应用所有 Embedding 计费链路的改造。

### 文档与报告

- `learning_eval/docs/STRUCTURED_CHUNKING_PLAN.md`：本轮方案、实施步骤和验收条件。
- 本文：课程副本，实际同步到用户指定的 Obsidian 目录，不能只保留项目副本。
- `learning_eval/reports/structured_chunking_verification.json`：脱敏验证摘要。
- `learning_eval/reports/structured_chunking_regression_final.log`：最终回归输出。

## 4. 一份资料的数据怎样流动

```mermaid
flowchart TD
    A[已解析 PDF 的 document.json] --> B[取 pages 中每页的 markdown]
    B --> C[本地识别题号、段落和公式边界]
    C --> D[documents 完整页]
    C --> E[chunks 单页小块]
    C --> F[knowledge_contexts 跨页题目或章节]
    G[主 Agent 委派合适子 Agent] --> H[knowledge_search]
    E --> H
    H --> I[关键词检索与可选向量融合]
    I --> J[小块、页码、parent_id]
    F --> K[预算内补充父级正文]
    J --> K
    K --> L[子 Agent 依据材料回答并交接]
```

注意：模型决定要不要调用搜索工具；切块发生在入库阶段，由本地程序执行。查询阶段读取已经保存的小块，不会让大模型临时重切整本书。Embedding 把已有小块变成数字向量，帮助找相似内容，也不负责切块。

## 5. “按需补充上下文”具体是什么

例如搜索：

```python
knowledge_search(query="MA(2) 自相关系数", source="project", context="auto")
```

先找到相关小块，然后根据 `parent_id` 找到同题内容。这份答案册中，该题从物理页 6 延续到物理页 9。返回结果带有：

```text
excerpt       命中的小块
page_start    小块来源起始页
page_end      小块来源结束页
parent_id     所属题目/章节编号
context       补充的父级正文及其页码、来源片段
```

这里有两层页码：小块的页码说明“命中在哪里”；`context.page_start/page_end` 说明“完整题目范围在哪里”。小块当前保持单页，父级可以跨页。

同一父级被多个小块命中，只补充一次，其他命中用 `context_ref` 引用。默认搜索的父级正文总预算为 **12000 字符**；当同时搜项目库和角色库时，两库共享这个预算。该预算指补充的正文，不包含所有返回字段和命中片段，也不是模型的精确 Token 预算。

如果只想定位，传 `context='none'`，不补充父级。

如果父级太长，检查：

```text
complete=false   没有完整返回这个已保存父级
next_start       下一次读取的真实字符位置
required_chars   若单个保护区域过大，至少需要多大窗口
```

继续读取时，原工具的参数名仍然叫 `document_id`：

```python
knowledge_read(document_id=搜索返回的parent_id, start=上一批返回的next_start)
```

每批默认最多 12000 字符，不切数学范围。如果一条公式比窗口还大，可能返回空正文和 `required_chars`。这时应查看原页/原图等来源，不能无限重复相同起点。

**`complete=true` 只说明保存的父级正文完整返回，不说明原始试卷题干齐全，更不说明公式数学正确。** 本次输入是答案册；答案册没写的题干，系统不能凭空补出来。

## 6. 存在哪个文件、哪些表

当前这份资料位于：

```text
E:\Vibecoding Project1\随机过程\随机过程学习\.companion\knowledge\knowledge.sqlite
```

资料编号：`doc-6a0d0b838cb7654a6f0c8387`。

原件、JSON、Markdown、页图仍在同项目 `.companion/documents/<资料编号>/` 中；数据库保存的是正文字符串、向量和定位信息。`learning.sqlite` 保存练习、学习记录等业务数据，不是这次分块的存储文件。

### `documents`：原有完整内容表，列不变

| 字段 | 含义 |
| --- | --- |
| `id` | 页面编号或资料目录编号，主键 |
| `title` | 资料/页面标题 |
| `content` | 完整页面正文及来源说明，或目录摘要 |
| `source` | 来源资料及物理页标识 |
| `digest` | 内容哈希，用于判断重复与更新 |

### `chunks`：原有检索块表，新增结构字段

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `document_id` | TEXT | 对应完整页的 `documents.id` |
| `part` | INTEGER | 页内块号，从 0 开始；与上一列共同组成主键 |
| `text` | TEXT | 小块正文，不把资料编号等长前缀混进页面正文块 |
| `vector` | TEXT | JSON 文本形式的向量，尚未生成时为空 |
| `signature` | TEXT | 向量模型和服务配置标识 |
| `parent_id` | TEXT | 所属题目/章节编号 |
| `page_start`、`page_end` | INTEGER | 物理页范围；普通非 PDF 文本为空 |
| `char_start`、`char_end` | INTEGER | 在对应 `documents.content` 中的起止位置，左闭右开 |
| `heading_path` | TEXT | 章节标题路径 |
| `kind` | TEXT | `question`、`section` 或 `text` |
| `chunker_version` | TEXT | 分块算法版本 |
| `warnings` | TEXT | JSON 数组，例如超长完整数学单元的提示 |

这里的关联由程序维护，没有声明 SQLite 外键约束。偏移位置对应数据库的完整页正文，包含来源说明前缀的长度，不要直接拿它当 JSON 的正文偏移。

### `knowledge_contexts`：新增的父级上下文表

| 字段 | 含义 |
| --- | --- |
| `id` | 父级唯一编号，包含内容与分块版本产生的哈希 |
| `document_id` | 所属整份资料编号 |
| `title` | 资料名、章节路径、题号组成的标题 |
| `content` | 题目/章节完整正文，插入物理页标记 |
| `page_start`、`page_end` | 父级涉及的物理页范围 |
| `heading_path` | 章节路径 |
| `kind` | 题目、章节或普通正文 |
| `source_spans` | JSON 数组，保存每段来自哪页、哪段原文 |
| `chunker_version` | 分块版本 |

因此可以检查：父级正文是否真的由保存的页面原文拼成，而不是模型生成的一段“看起来完整”的摘要。

## 7. 实际验证结果：已经做了什么

### 7.1 正式资料重建

使用《南京大学定向班9月月度测试答案》现有的 14 页转写结果：

- 完整内容：**15 条**，即 14 个页面加 1 个目录。
- 检索小块：**旧 27 条 → 新 48 条**。
- 父级上下文：**33 条**，其中 26 个题目、5 个章节/目录、2 个普通正文单元。
- 数学区域：**263 个**。
- 旧索引中有 **15 个数学区域被某个块边界切入**；重叠区保留了它们的完整副本，因此不能把这个结果说成“丢了 15 个公式”。
- 新索引：**0 个数学区域被块边界切入**，逐块保护范围检查没有错误。
- 14 页原文可由各页小块准确拼回；字符、顺序和空白均保持。
- 解析 JSON 未修改；其他资料的原有内容与检索字段未改变。
- 重复导入返回 `duplicate=true`，并保留已有向量。

### 7.2 真实工具与真实向量服务

本机关键词检索和实际 `knowledge_search` / `knowledge_read` 工具调用已通过。获得用户对发送范围的明确授权后，再使用硅基流动 `api.siliconflow.cn` 的 `Qwen/Qwen3-Embedding-8B` 做真实向量测试。只发送本资料的 48 块和 7 条查询。

| 查询主题 | 正确父级物理页 | 本地关键词检索 | 真实混合检索 |
| --- | --- | --- | --- |
| 条件方差 | 2 | 第一位命中 | 第一位命中 |
| 马氏距离 | 2 | 第一位命中 | 第一位命中 |
| 系统聚类 | 2～3 | 第一位命中 | 第一位命中 |
| MA(2) 自相关系数 | 6～9 | 第一位命中 | 第一位命中 |
| 两总体均值向量检验 | 9～10 | 第一位命中 | 第一位命中 |
| 方差分析、文具店 | 10～12 | 第一位命中 | 第一位命中 |
| 雅可比与联合密度 | 13～14 | 第一位命中 | 第一位命中 |

每个案例还检查了预期条件/推导文字、跨页范围和指定下一题的排除情况；工具直接读取父级与搜索补充内容一致。真实服务结果均为 `hybrid_rrf`，没有降级警告。

调用回执：**9 次真实 Embedding 调用，输入 7764 Token，输出 0，总计 7764 Token，usage 完整**。即 2 批索引请求（每批 24 块）和 7 次查询请求。没有调用解题生成模型，没有重新调用 OCR。没有配置本模型的计价表，因此不把 Token 数冒算成人民币金额，也不声称免费。

48 个已验证向量已按编号、块号、正文、算法版本核对后复制到正式库。正式库复查为 48 个向量，重复入库后仍保留。

私有运行记录：

```text
data/structured_chunking_runs/20261023-answerbook-real-hybrid/report.json
data/structured_chunking_runs/20261023-answerbook-real-hybrid/semantic-report.json
data/structured_chunking_runs/20261023-answerbook-real-hybrid/embedding-usage.jsonl
```

首次替换旧索引前的备份：

```text
data/structured_chunking_runs/20261023-answerbook-local-published/knowledge-before.sqlite
```

### 7.3 回归测试

最终运行 **100 项测试，0 失败、0 错误**，包含 17 项新定向测试及既有 PDF、知识库检查、工具协议、结构修复、业务测试。实际运行 33.109 秒。

边界和数据库验证使用真实资料；自动回归主要使用合成数据和模拟模型。真实向量接口验证不是完整的主子 Agent 网页端到端对话测试，也不是对所有数学公式的人工核校。

执行 Python 变更后，需要**关闭并重新启动桌宠/后端进程**。只刷新网页不会重新加载已经导入的 Python 模块。本轮没有替用户重启正在运行的服务。

## 8. 自己动手：从看见数据开始

### 练习 A：看表，不改数据

使用支持 SQLite 的查看器，以只读方式打开前述 `knowledge.sqlite`，执行：

```sql
PRAGMA table_info(chunks);
PRAGMA table_info(knowledge_contexts);

SELECT document_id, part, page_start, page_end,
       parent_id, length(text) AS chars, warnings
FROM chunks
WHERE document_id LIKE 'doc-6a0d0b838cb7654a6f0c8387:p%'
ORDER BY document_id, part;
```

找一条第 7 页的命中块，复制 `parent_id` 去 `knowledge_contexts.id` 定位。检查父级是否从第 6 页开始，并延续到第 9 页。理解：小块在第 7 页，不代表题目从第 7 页才开始。

### 练习 B：比较两种搜索输出

可先在项目根目录运行只读诊断：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge `
  --db 'E:\Vibecoding Project1\随机过程\随机过程学习\.companion\knowledge\knowledge.sqlite' `
  --query 'MA(2) 自相关系数'
```

这是只读关键词诊断，不产生服务费用。比较 `excerpt` 与 `context.content`：前者负责定位，后者补足已保存的题目范围。

重启应用后，也可以在网页要求“根据已入库答案资料解释 MA(2) 的自相关系数，并注明物理页”。查看实际执行过程，确认子 Agent 调用了知识工具，以及是否取得完整父级。网页中的模型是否选择该工具，需要以真实运行记录为准，不能只凭最终回答猜测。

### 练习 C：本地验证边界

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_structured_chunking -v
```

找到长公式测试，先只阅读构造的字符串和断言。问题是“完整公式有没有保存在一个块内”，而不是“块数是否恰好等于某个数”。

如果要重复真实资料本地验证，可选择一个从未使用过的私有输出目录，不加 `--publish`，也不加 `--semantic`：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.structured_chunking_probe `
  --project-root 'E:\Vibecoding Project1\随机过程\随机过程学习\.companion' `
  --document-id doc-6a0d0b838cb7654a6f0c8387 `
  --output data/structured_chunking_runs/my-first-check
```

这样会创建私有副本和报告，不改正式知识库、不发外部请求。输出目录必须全新，避免覆盖备份。

## 9. 当前限制与后续建议

**已实现**：显式题号/标题/段落边界、数学保护、单页小块、跨页父级、来源偏移、兼容迁移、版本重建、预算化补充、真实资料与真实向量验证。

**尚有限制**：

1. 规则识别不能保证所有教材的题号都正确；`1.` 也可能是普通列表，标题识别错误会影响归组。没有显式边界时可能把较大的章节作为父级。
2. 当前小块不跨物理页；父级可以跨页。若源 JSON 自己就把一条 LaTeX 定界符分开到两页，当前会拒绝，而不会擅自拼接修复。
3. 自动识别的数学区域完整，不代表上下标、系数、推导数学含义正确。源答案或转写错误仍需对照原页图检查。
4. 保留页眉页脚以确保原文覆盖；本轮没有自动消除所有重复页眉页脚，也没有实现复杂表格的专用拆分策略。
5. 预算仍按字符控制；更精确的 Token 预算、重排序器、无题号时的语义题目识别，是后续建议，不能说已实现。
6. 旧资料不会因启动应用而全部自动重建。原来的块仍可检索并带旧版本提示，明确重新导入后才使用新规则。
7. 检索仍沿用现有关键词与向量排名融合，没有新增 reranker；本轮 7 个成功样例不能证明所有问题都能召回。
8. 本轮收集了真实探针的 Embedding 用量；正式应用其他知识向量调用的全链路计费需要单独核查，不能用探针记录代替。

参考方法：微软说明如何利用标题和段落进行结构分块；Unstructured 先处理文档元素再组合块；LangChain 的父文档检索先命中小块再返回较大的原文范围。本项目借鉴这些思路，保留现有 SQLite 和工具结构，没有为了本功能迁移整套 RAG 框架。

- [Azure AI Search 结构分块](https://learn.microsoft.com/en-us/azure/search/search-how-to-semantic-chunking)
- [Unstructured 分块机制](https://docs.unstructured.io/open-source/core-functionality/chunking)
- [LangChain ParentDocumentRetriever](https://reference.langchain.com/python/langchain-classic/retrievers/parent_document_retriever/ParentDocumentRetriever)

本课建议先完成练习 A，再比较练习 B 的两个字段；能从数据库指出“小块属于哪道题、这道题跨几页”，才算开始掌握这次改动。
