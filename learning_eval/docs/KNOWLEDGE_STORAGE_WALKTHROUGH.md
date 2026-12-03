# 知识库在哪里：SQLite、Markdown 与八步手动验证

日期：2026-10-22。本课承接上一课 RAG 审查，解释当前实现，并提供可以自己执行的查看方法。

## 1. 学习目标与本轮变化

本课要学会：区分存储格式与业务用途；找到当前项目知识库；辨认自动预取与 Agent 工具检索；自己上传资料并按八步排查。

本轮新增只读教学命令 `learning_eval.inspect_knowledge`、配套测试与本课。没有修改网页、数据库结构、Agent 检索策略或上传入库行为。原来需要临时写 Python 才能检查的项目，现在有一个可重复使用的查看入口。上一课已复现的业务缺陷仍未修复。

## 2. 先用抽屉解释三个概念

SQLite 像一种“抽屉柜制造方式”，知识库与题库是抽屉柜里的不同用途，Markdown 则像放在抽屉里的纸张格式。

- **SQLite**：一种数据库引擎，数据通常保存在 `.sqlite` 文件中。文件里面有表、行、列，可以按条件读取。它不天然等于知识库。
- **知识库**：一个用途，保存可作为回答依据的资料，并提供查找能力。当前项目用 SQLite 保存知识正文、分块和向量。
- **Markdown（MD）**：文本格式。它可以是上传原件，也可以是 PDF 解析后的可读产物；知识库正文也可能包含 Markdown，但不是只有 `.md` 文件才能入库。

所以不能把“数据库”和“知识库”当作互斥的东西。我们的知识库使用了数据库；题目和学习状态也使用数据库，但用途不同。

| 数据 | 当前主要位置 | 为什么分开 |
|---|---|---|
| 资料正文、检索分块、向量 | 项目 `knowledge/knowledge.sqlite` | 为解释和回答寻找证据 |
| PDF 原件、解析 Markdown/JSON、页图 | 项目 `documents/doc-.../`；上传资产也在 `assets/` | 保留原件与物理页来源，能回看解析是否失真 |
| 用户笔记 | 项目 `notes/` 的 Markdown 文件 | 便于阅读与编辑，另有笔记查询工具 |
| 题目、提交、批改、学习计划、进度证据 | 项目 `learning.sqlite` 的不同表 | 是业务事实，需要按编号、状态和关系查询 |
| 目标、困难、偏好等长期事实 | 用户目录的 `memory.sqlite` | 是带来源与作用域的用户事实，不是教材全文 |
| 会话目录、项目登记、网页历史 | 当前配置的 `sessions.sqlite` | 确定“谁在哪个项目里聊天” |
| 模型与工具执行、成本回执 | 项目 `requests/请求编号/` 等运行记录 | 用于追踪过程与失败，不等同于知识正文 |

例如“向量数据库是什么”适合从教材知识检索；“昨天那道题得了几分”应查练习记录。将来可以把某道题的题干作为检索材料，但评分、提交次数和计划状态的权威记录仍应留在业务表，不能被一次相似度搜索替代。

## 3. 当前实际文件在哪里

以下是本次只读查看时的快照，不是固定到所有用户、所有机器的默认路径。网页切换项目后应重新查看。

当前配置的会话登记库是：

```text
E:\LangChain\muelsyse-pet\data\sessions.sqlite
```

本地保存的最后选中会话属于项目 **aaa**。该项目的知识库是：

```text
E:\LangChain\muelsyse-pet\data\harness\users\3477cdab157537bd83c95a3c\projects\7ca34c6317e4f7f1832b6b57\knowledge\knowledge.sqlite
```

同项目业务数据位于：

```text
E:\LangChain\muelsyse-pet\data\harness\users\3477cdab157537bd83c95a3c\projects\7ca34c6317e4f7f1832b6b57\learning.sqlite
```

哈希样式目录名由用户 ID 与项目 ID 推导，便于隔离；不要直接重命名。若通过网页选择外部保存位置，业务目录是登记项目下的 `.companion/`，不能再机械套用上面的路径。本轮命令会根据登记定位，并核对外部项目标记。

本次检查到四个登记项目：新的测试项目、aaa、旧版资料（迁移）、测试项目，它们的**项目知识库均为 0 篇资料、0 个知识分块**。这不表示笔记、聊天、练习或角色知识也全为空。

“新的测试项目”已有一个 41 页 PDF 解析结果，状态 ready；对应附件元数据里 `index_requested=false`。因此它可以走 PDF 章节阅读，却没有作为长期项目知识入库。这次不是“向量模型没有召回”，而是先要分清附件与入库意图。没有为现有正式资料修改这个标记。

该解析结果可直接用文本编辑器查看：

```text
E:\LangChain\muelsyse-pet\data\harness\users\3477cdab157537bd83c95a3c\projects\a0f7054a8314e72411927eea\documents\doc-04572beb8faaa20fca428eff\document.md
```

`.sqlite` 是数据库文件，不应当作普通文本打开；下面的只读命令会把内容转成可读 JSON 输出，不需要先安装数据库浏览器。

## 4. knowledge.sqlite 里面有什么

当前建表结构简化后如下：

```text
documents
  id        文档编号
  title     标题
  content   提取后的整份正文（普通文本，可能包含 Markdown）
  source    来源标识
  digest    正文的 SHA256 摘要

chunks
  document_id   属于哪篇文档
  part          第几个分块，从 0 开始
  text          该块正文
  vector        可选的向量；当前以 JSON 数组文本保存
  signature     生成向量所用的配置标识
```

`digest` 是用来判断内容是否变化的数字指纹，不是给模型看的摘要。`vector` 是用于相似度计算的一串数，也不是另一个 Markdown 文件。

当前知识库按每 800 字符开始一块，每块最多 1000 字符，相邻块可重叠 200 字符。这里单位是**字符，不是 Token**。这种切法简单，但可能切开表格、章节条件或定义，是否合适需要实测。

上一课隔离示例库有 5 篇资料、6 个分块，可以用于观察非空数据库。本轮已经生成只包含虚构资料的可读输出：

- `learning_eval/reports/knowledge_inspection_demo.json`：关键词查看示例。
- `learning_eval/reports/knowledge_inspection_semantic_demo.json`：真实 embedding 混合查询示例。

正式项目的教材正文没有复制进这些评测示例。正式数据库只读查看时输出到终端；除非你自己重定向，否则不会导出正文文件。

## 5. 知识库什么时候会被调用

```mermaid
flowchart TD
    U[用户发送一条正常问题] --> W[绑定可信的用户与项目范围]
    W --> P[主模型开始前：项目与角色知识各做词项预取，最多3块]
    P --> C[候选进入上下文装配，受相关性与容量约束]
    C --> M[主 Agent 理解任务]
    M -->|需要进一步查资料| D[委派 research/practice/learning]
    D --> S[knowledge_search 按需搜索]
    S --> H[配置向量时：词项加向量，用RRF合并]
    H --> R[必要时 knowledge_read 读更多正文]
    R --> A[带依据回答或说明资料不足]
    M -->|现有背景已足够| A
```

源码位置：

- `companion_harness/engine.py`：`run_turn` 在模型执行前调用两个知识库的 `search(question[:1000], limit=3)`，没有传 embedding，所以这里是词项预取。更早的校验失败、取消等提前结束不一定走到此处。
- `agent_core/context_assembly.py`：将预取结果登记为 `knowledge_excerpt`，选择哪些背景放入哪次模型请求。预取命中不保证最终被使用。
- `companion_harness/tools.py`：`knowledge_search` 传入工作区 embedding 配置；可以查 project、character 或 both，必要时再 `knowledge_read`。
- `companion_harness/knowledge.py`：真正执行 SQL、词项打分、向量化与相似度计算、RRF 合并。它本身不生成自然语言答案。
- `companion_harness/workspace.py`：上传及 PDF 准备成功后，根据显式入库意图调用 `knowledge.add`。

因此有四个容易误解的情况：

1. 日常闲聊也可能先经过少量词项预取，但未必调用显式知识工具。
2. 日志里没有 `knowledge_search`，不等于完全没访问过知识库；预取是程序直接调用，不是模型工具调用。
3. 配置了 embedding 不等于每轮都用了向量。主前置预取仍为词项检索。
4. Agent 读完 PDF 章节不等于调用了知识检索。章节阅读和 RAG Top-K 是两种不同读取方式。

## 6. 这样的设计是否合理

对当前个人、本机、较小数据量项目，分离知识、用户记忆与业务事实是合理的起点。SQLite 部署方便，已有正文、来源与原件，也有按需工具读取，不需要为了名称像企业项目就立即换数据库。

但“起点合理”不等于实现已成熟：

- 前置预取能降低 Agent 忘记查资料的风险，但每轮都检索、命中就候选注入，也会带来无关背景、Token 和耗时。应记录使用率，实测后决定是否按任务需要检索。
- 主预取与工具检索的策略不同，用户容易误判；需要可见的 scope、mode 和实际证据。
- 当前全文/向量都在 Python 中遍历，适合先验证，小数据量以外要测性能，不能宣称已支持大规模。
- 固定字符切块不适合所有资料；需要题集和结构化来源验证。
- 入库、删除、换版存在上一课已经复现的缺陷，优先补这些生命周期问题。
- 网页显示工具返回预览，不是完整候选与完整模型输入；目前不能单靠网页把全部八步都精确验收。

## 7. 先学会三个只读命令

在项目根目录打开 PowerShell；先等待当前回答结束，再检查，避免把正在变化的状态当成稳定结果。

```powershell
Set-Location 'E:\LangChain\muelsyse-pet'

# 1. 显示当前保存的选中项目、库路径、表结构、文档数、分块数
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge

# 2. 查看可用项目编号
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --list-projects

# 3. 不调用模型，只进行当前项目关键词搜索
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --query '这里写你要查的问题'
```

读输出时先看：

```text
location.project_name / project_id   是否选对项目
knowledge.path                      实际数据库路径
knowledge.document_count            已进入知识库的文档数
knowledge.chunks                    分块总数
knowledge.vectorized                已有非NULL向量的块数，不是“向量质量通过”
query.mode                          lexical 表示词项查询
query.query_status                  found/empty，仅说明这次查询有无匹配
query.matches                       实际返回的分块与来源
```

刚上传完 PDF、还没准备时，知识数可以是 0；只有词项索引、没有生成向量时，vectorized 可以是 0。这两种都要结合阶段看，不能一概称为“数据库坏了”。

要固定检查某个项目，在命令后加 `--project` 和列表中的真实编号。它只接受当前用户登记的项目；数据库缺失时会报错，不会偷偷创建一个空库让你误以为资料全没了。

## 8. 自己上传、自己验证的准备工作

先用一个专门的测试项目，避免旧聊天和角色背景影响判断。然后换成你自己的资料重复相同方法。

1. 在网页建一个测试项目并进入其会话，确认工作台的项目选择与聊天一致。
2. 选一份短的**有文字层 PDF**，先不要用扫描教材或复杂公式书。上传前自己写下：三个能查到答案的问题、一个同义表达问题、一个资料没有答案的问题，以及正确页码和原文。
3. 打开聊天页的“伙伴工作台 · 知识 / 记忆 / 训练”，进入“知识与文件”，选择“当前项目知识库”，导入 PDF。不要把聊天回形针附件当作同样的长期入库操作。
4. 回到同项目聊天，明确要求准备该 PDF。例如：

   > 请准备并解析我刚上传的《你的文件名.pdf》，核对实际资料编号和解析状态。不要创建学习计划或保存笔记。完成后告诉我实际状态、document_id 和可用页数。

5. 等回答结束，在工作台刷新。核对“上传原件”、PDF 解析状态与知识文档列表。自然语言声称“已解析”不算证据，要看实际 `document_prepare` 返回及状态。
6. 运行只读查看命令，确认输出项目与工作台一致，知识数大于 0。记录返回的真实文档编号。

这些话是实验指令，不是程序必须识别的固定句式。工具是否执行仍需核对实际记录。当前已知“最近 40 条”问题可能影响较早上传资料，所以首轮先在新项目只导入一两份。

如果只是通过聊天附件上传，元数据默认 `index_requested=false`。这时 PDF 可以被读取，但知识数仍为 0；请按上述显式工作台流程重新导入用于长期检索的材料，不要手工改 SQLite 或附件标记。

## 9. 八步排查，每一步具体怎么做

### 第一步：项目与资料范围

**操作**：对照工作台会话选择与只读命令的 `project_name/project_id`；再看文档列表有没有你的资料。

**通过条件**：正在问的问题和资料位于同一目标项目；必要时明确只查 project，避免角色背景混入。

**不通过先查**：是否在独立会话、另一个项目或角色知识库上传。不要先更换 embedding。

### 第二步：原件与解析正文

**操作**：工作台“上传原件”下载核对；PDF ready/partial 后用“查看 Markdown / 来源”打开解析文本，或下载 Markdown。搜索你提前写下的答案原句，比较页码、数字、表头和否定条件。

**通过条件**：需要的事实已经出现在解析正文，且与原页一致。

**不通过先查**：扫描页没有 OCR、乱码、公式损失、表格错列、页数上限。此时检索没有材料可找，改检索模型没有用。

### 第三步：知识正文与分块

从第一条只读命令复制文档 ID。下面的 `实际文档编号` 需要替换，不是让你原样输入的固定 ID：

```powershell
# 查看知识库中的整份正文，单次最多12000字符
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --read '实际文档编号'

# 查看前20个知识分块，保留完整块文本，不打印向量数值
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --chunks '实际文档编号'
```

**通过条件**：答案所在分块仍保留解释它的标题、条件或表头；与解析 Markdown 对得上。

**特别说明**：PDF 的 section_id 是页/章节读取单元；知识库的 part 是检索分块号，它们不是同一个层级。前 20 块以外、正文第 12000 字符以外，本工具尚无分页读取参数；可用关键词命中定位、工作台完整 Markdown 或后续增加分页，不能把展示上限误当成全部数据。

### 第四步：索引与向量状态

**操作**：看 document_count、chunks、vectorized；观察上传准备与首次真实知识查询前后的变化。

**通过条件**：正文与分块已入库；若确实要测试向量，检索返回 hybrid_rrf 且无失败降级警告。

当前是**懒生成向量**：只有实际执行带 embedding 的知识搜索，才会补齐缺失向量。所以“解析 ready + vectorized=0”可能只是还没有运行向量检索。

下面命令可以诊断真实向量接口，但只在 RAM 内存副本中补向量，不改变正式数据库：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --query '你的问题' --semantic
```

它可能把该库需要生成向量的分块发送到已配置服务并产生费用；退出后内存副本消失，重复执行可能重复计费。它没有补全 embedding 的计费账本。**不要因为本命令成功，就期待正式库 vectorized 数自动增长。** 如果想观察正式应用如何持久缓存，应在聊天实际触发 knowledge_search 后再查看。

### 第五步：用户问题与实际检索问句

**操作**：先问包含主题的完整问题，再在下一轮用同义说法或代词追问。打开工作台“执行过程”，找到 `knowledge_search` 的“工具开始”，查看 `arguments.query` 和 `source`。

**通过条件**：问题保留了正确主题和范围；“它”的指代明确。没有明确对象时，合理澄清比猜错教材更好。

**不通过先查**：会话指代、上下文是否被裁剪、模型生成的搜索词是否丢失限定条件。主前置预取使用用户原话前1000字符，并不自动重写问题；子 Agent 工具 query 则可能是模型构造的检索问句，二者要区分。

### 第六步：候选与排名

**操作**：把上一步实际 `arguments.query` 复制到下面命令，分别比较词项与混合结果：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --query '实际检索问句'
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --query '实际检索问句' --semantic
```

检查 `matches` 的 document_id、part、excerpt、citation、score，以及 hybrid_query.warning。

**通过条件**：包含正确答案的原文进入 Top-3；多处证据问题需要所有必要证据，而非只命中同名教材。

**解释边界**：本命令为便于教学返回前3条，正式工具每个知识范围默认可返回6条，两者数量不同。它展示的是当前一次生产搜索函数的结果，不是“重放过去完全相同的候选”。目前正式代码没有单独 reranker；不要把 RRF 排名分数当成正确概率，也不要测试一个尚未实现的重排步骤。

### 第七步：候选是否真正进入上下文

**操作**：工作台展开 `context_assembled`；也可用只读命令查看最新请求相关事件：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.inspect_knowledge --trace latest
```

`selected` 是选入的背景元数据；`omitted` 说明省略原因，例如 capacity；`tool_sources` 表示工具结果已在消息中的来源信息。用 `source_id`、`tool_call_id` 和任务编号对照，不要只看文字相似。

**部分通过条件**：能找到相关知识/工具来源，且没有因容量被省略的记录。

**当前不能完全验收的部分**：manifest 保存的是来源、摘要标识和选择/遗漏元数据，不是完整模型输入；工具 `result_preview` 最多2500字符。预取 knowledge_excerpt 的 source_id 目前主要到文档级，也不能单凭它证明某个具体 part 的原句必然进入最终模型。故此步骤可以检查线索，不能宣称已经逐字证明“模型看到哪一句”。完整输入审计仍属后续建议。

### 第八步：答案与引用是否正确

**操作**：对照你上传前写下的标准答案和原页。分别问精准事实、同义问题、需要多处证据的问题，以及资料没有答案的问题。要求依据，但以你自己核对为准，不让模型给自己打满分。

**通过条件**：事实正确，引用真实且支持该事实；资料不足时承认不足，不拿“找到了相关片段”充当答案。

**定位实验**：若普通路径答错，把那条正确原文直接贴给模型，并要求只据它回答。直接给原文能答对，优先排查检索和装配；给正确原文仍答错，再查生成指令或模型能力。这是定位实验，不等于正常 RAG 已修好。

“没有找到匹配”和“教材没有答案”也不同。前者可能是搜索词不佳或检索出错；后者需要对资料范围和证据有足够核对，不能一次 empty 就断言全局不存在。

## 10. 一页实验记录表

每次选一题，先写标准，再跑一次完整流程。一次只改一项条件。

| 项目 | 你的记录 |
|---|---|
| 测试日期、项目编号、资料版本 | 自己填写 |
| 原问题 / 模型实际检索 query | 分开记录 |
| 预期答案、原页和原句 | 上传前先确定 |
| 解析文本是否包含原句 | 是/否，附页码 |
| 知识 document_id / part | 从真实记录复制 |
| 关键词与混合是否命中 | 分别记录模式、名次、warning |
| 上下文是否可追踪 | selected/omitted/tool_sources；无法证明的部分明确写未知 |
| 最终回答、引用、是否编造 | 由你对照原文核验 |
| 请求编号与日志位置 | 便于回来复查 |
| 哪一步失败、下一步只改什么 | 不一次换完所有组件 |

起步只需5题，不要先追求大量数据：3道原文事实题、1道同义题、1道无答案题。等流程熟悉后，再增加数字编号、表格、跨页、扫描和换版冲突题。这个数量是教学起步建议，不是效果验收标准。

## 11. 本轮修改文件及职责

| 文件 | 作用 |
|---|---|
| `learning_eval/inspect_knowledge.py` | 只读定位项目、展示表/文档/分块、词项搜索、内存副本混合搜索、已有 trace 查看；不初始化或迁移正式库 |
| `learning_eval/tests/test_knowledge_inspection.py` | 五项本地测试：缺失不建库、写入拒绝、词项查询不改源文件、向量只写 RAM、无日志不建目录 |
| `learning_eval/docs/KNOWLEDGE_STORAGE_WALKTHROUGH.md` | 本课项目副本与完整操作指南 |
| `learning_eval/reports/knowledge_inspection_demo.json` | 只含上一轮虚构资料的词项查看结果 |
| `learning_eval/reports/knowledge_inspection_semantic_demo.json` | 只含虚构资料的真实 embedding 查询结果 |
| `learning_eval/reports/knowledge_inspection_verification.json` | 本轮检查摘要与验证记录；不包含正式教材正文 |
| `learning_eval/reports/knowledge_inspection_lesson_sync.json` | Obsidian 正本路径及哈希同步回执 |

实际执行流：CLI → 读取环境中的路径和身份配置 → 用 SQLite `mode=ro` 读取项目登记 → 定位知识库 → 只读读取；只有显式 `--semantic` 才复制到 RAM，调用现有 `KnowledgeStore.search` 并可发起外部 embedding。没有把真实资料复制进评测目录，也没有打印密钥或完整向量。

## 12. 实际验证与限制

本轮已运行：

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_knowledge_inspection -v
```

五项通过。默认当前项目查看、项目列表、虚构库关键词查询均成功；虚构库真实 embedding 查询返回 hybrid_rrf，无降级警告，命中正确证据；源 SQLite 文件前后哈希一致。真实资料只做了只读元数据核对，没有拿你的41页资料调用 embedding，也没有重新索引它。

没有新增真实聊天模型问答；上一课的真实主子问答结果仍可参考，但不能当成本轮新执行。没有验证你尚未上传的新教材。没有修复已知入库生命周期问题。`--trace` 是现有日志查看，不是全量模型输入回放或进程断点恢复器。

你自己完成第一轮练习后，应能指出某个问题停在“范围、解析、分块、索引、问句、候选、上下文、回答”中的哪一步；若现有证据无法确认，就记“未知，需要补观察点”，不要把猜测写成已经验证。
