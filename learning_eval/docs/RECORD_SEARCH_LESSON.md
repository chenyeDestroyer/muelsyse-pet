# 第二步：模糊业务定位、精确查询与必要追问

日期：2026-10-23。本课对应一次相关修改；只使用合成数据测试，未把你的真实业务资料迁入评测目录。

## 一、先用生活例子理解

你去图书馆说：“之前那本讲一段代码反复执行的书。”管理员先找几本可能的书，确定你说哪一本，再查它的借阅记录。

对应到项目：`record_search`像找书卡片；`learning_records`、`practice_records`像查询正式账本。找得相似不代表指向已确定，更不代表搜索前五项就是全部历史。

学习目标：

1. 分清主Agent委派、子Agent选工具、后端SQL执行这三个职责。
2. 分清候选、真实记录、主题范围和一次作答。
3. 理解索引为何可重建，向量为何要有版本，失败为何不能说“没有记录”。
4. 自己看运行回执，验证数据正确与模型表达正确是不同检查。

本课写好不等于你已经掌握。建议做后面的练习，再用自己的话复述调用过程。

## 二、改动前后

第一步已有：在当前项目全部授权记录上先用SQL筛选、排序、再分页。`topic`为文字包含匹配，limit=20只是页大小。已能查最早、最近、日期、状态与单次作答。

第一步不足：用户说“反复执行”，原主题叫“迭代控制”，可能没有共同文字；不能靠翻最近20条或模型换几个关键词保证找到。

第二步已增加：

- 现有learning/practice子Agent持有同一`record_search`实现；research没有这个工具，主Agent不直接取得该业务工具。
- 文字与可选向量混合定位，搜索学习详情、题干及单次作答/反馈等明确字段。
- 候选带类型、真实编号、原表内容版本、片段、相关性排序、索引完整性和降级提示。
- 旧工具支持按编号回读、候选版本核对和`topics_exact`精确主题集合筛选。
- 有界候选及原问题持久化；下一轮重建workspace后仍能看到。自然补充由已有模型理解。
- 本功能的embedding调用加入现有请求usage账本，失败尝试也登记。

当前并没有新建一个“搜索Agent”，也没有把每个问题都先送给额外分类器。

## 三、文件职责

| 文件 | 本轮职责 |
|---|---|
| `record_sources.py`（新增） | 固定原表SQL、授权条件、类型化编号、原表版本指纹、精确主题参数校验 |
| `record_search.py`（新增） | 可重建索引、词项/向量排名融合、分批缓存、并发补建协调、候选快照与回读 |
| `record_embeddings.py`（新增） | 调用现有embedding客户端，保留provider usage，失败/未知用量写入现有账本 |
| `learning_repository.py` | 增加topics_exact，全局筛选后仍使用第一步分页与时间排序 |
| `practice_repository.py` | 增加topics_exact/attempt_id筛选，保留archive_id与原有读写行为 |
| `agent_core/tools.py` | 新工具与角色检查；旧工具按编号read、候选版本校验；共享工具装配 |
| `agent_core/roles.py` | 主模型看见子Agent职责；子Agent知道模糊定位、回读、及时停止和澄清边界 |
| `agent_core/evidence.py` | 新来源record_candidates，与learning_records/practice_records精确读取证据分别记录 |
| `companion_harness/engine.py` | 主Agent的澄清说明；加载当前用户当前会话的持久化候选参考 |
| `agent_core/context_assembly.py` | 将候选参考标明来源与角色权限，不能当新用户指令或已选择结果 |
| `learning_eval/tests/test_record_search.py`（新增） | 真实隔离SQLite、人工向量、并发、来源更新、权限、账本、进程中断等本地验证 |
| `learning_eval/real_record_search.py`（新增） | 显式--real运行真实聊天与embedding，走正式执行入口，保留全部结果与用量 |
| `learning_eval/docs/RECORD_SEARCH_IMPLEMENTATION_PLAN.md` | 本轮实施与验收清单 |
| `learning_eval/reports/record_search_*` | 测试日志、真实运行、汇总及同步回执 |

修改前备份目录：`E:\LangChain\muelsyse-pet-record-search-backup-20261023-000409`。本轮开始检查时工作目录没有Git元数据；期间项目已另行初始化Git。本轮没有创建提交或PR，也没有改动暂存区。

另有`learning_eval/reports/record_search_changes.diff`供逐文件对照。其中context_assembly.py的修改前内容由移除本轮明确新增区块重建，标为reconstructed-before；它没有本轮修改前的逐字节备份，不能把这个重建版本说成原始快照。

## 四、执行与数据流

```mermaid
flowchart TD
    U[用户原话及对话上下文] --> M[主Agent理解需求]
    M --> C[委派learning或practice]
    C --> D{目标是否明确}
    D -->|明确| Q[原记录工具查询]
    D -->|模糊| S[record_search候选定位]
    S --> R{上下文能否确定对象}
    R -->|可以| Q
    R -->|不能且影响答案| A[主Agent展示差异并询问]
    A --> N[下一轮用户自然补充]
    N --> M
    Q --> SQL[原表精确读取或筛选排序分页]
    SQL --> F[返回事实与查询范围]
```

这里的菱形表示模型结合上下文作判断，并非代码对中文短句做关键词分类。

主Agent仍通过`start_task`等调度工具办事。子Agent可在同一任务内完成搜索和回读，无需每调用一次工具就把控制权交回主Agent。

类型权限由`CURRENT_ACTOR`的受信任执行上下文决定：learning只能搜索learning_record；practice只能搜索practice_archive/practice_attempt；已有single执行器可搜索三种。参数里没有可随意指定的用户、项目、数据库路径或角色。

候选同时返回owner；主Agent的角色目录明确列出三种资源类型的归属。越权时返回安全错误码record_role_mismatch和required_owner，不读取源数据，也不调用embedding。这个回执能帮助改派，但不等于从此不会误派。旧执行器仍会如实保留已失败子任务，没有为了让报告通过就自动抹掉失败状态。

### 一条学习记录的路径

```python
# 子Agent把模糊描述送给候选工具
record_search(resource_type="learning_record", query="反复执行程序")

# 得到resource_id与source_version后，从原表读取完整事实
learning_records(
    action="read", record_id=1,
    expected_source_version="工具返回的真实版本"
)
```

整数1仅演示参数类型；正式调用必须使用本次真实候选编号，不能照抄本课示例。

### 某道题最近三次成绩的路径

```python
record_search(resource_type="practice_archive", query="从一开始逐个累加的题")

practice_records(action="read", archive_id="真实题目编号",
                 expected_source_version="候选版本")

practice_records(action="list", record_type="attempts",
                 archive_id="真实题目编号", filter_status="assessed",
                 order="desc", limit=3)
```

最后一个SQL查询针对该题的全部提交先过滤、再排序取三条，不是在语义搜索前三项里找成绩。题目行的assessment通常表示最近一次成绩；查询三次提交应使用attempts。

需要读某次具体作答时，使用`practice_records(action="read",record_type="attempts",attempt_id="真实编号")`。

## 五、主题范围与具体对象

“那道题”可以落到一个archive_id。“关于循环的练习”则可能是一组主题或多道题。两者不要混用。

本轮加入：

```python
learning_records(action="list", topics_exact=["循环"], order="asc", limit=3)
practice_records(action="list", record_type="attempts",
                 topics_exact=["循环", "迭代求和"], order="desc", limit=3)
```

topics_exact是已确定主题名称集合，大小写无关、名称精确匹配。`["循环"]`不会自动包含“嵌套循环”。原有topic仍是文字包含，保留兼容。

这也不是自动建立了一个学科分类体系。语义TopK不能证明已经找齐“所有循环相关主题”；范围不确定就要说明或询问，不能声称完成穷尽统计。

## 六、数据库里实际增加什么

仍使用当前项目的`learning.sqlite`，新增两张表：

| 表 | 内容 | 能否代替业务事实 |
|---|---|---|
| record_search_chunks | 用户、资源类型、真实编号、片号、搜索文字、原表版本、向量、模型签名 | 不能，它是搜索副本 |
| record_search_runs | 会话、搜索编号、时间、原问题和候选快照 | 不能，它是此前查到的候选参考 |

教材资料仍在knowledge.sqlite。这一步没有把业务记录混进教材知识库，也没有修改业务表保存题目/成绩的含义。

短记录通常一个片段，长题干、学习详情或答案按1600字符切片、步长1400。切片属于搜索索引；原表仍保存完整业务记录。去重使用资源类型与原始编号，所以一条长记录有三片也仍是一条记录。

搜索前，服务在本地短事务中扫描该类型全部授权原记录，核对内容版本：新增建条目，变化替换片段，已删除清理索引。这是当前规模下容易核验的实现，尚未做大数据量下的增量变更日志方案。

## 七、文字搜索、向量、混合排序

文字搜索使用英文词项和中文相邻双字片段查重合。向量由现有embedding服务将文字转换为数字数组，用余弦相似度比较接近程度。

然后用RRF把两条排名融合：两边都排前面的片段更容易进入候选。原记录按编号去重，返回最多10个候选；默认5个。

源码中的余弦起始门槛0.45只是召回参数，不是45%正确率，也不是经过大规模评测证明的最佳值。不同模型、资料和问题都要重新验证。

候选中的rank_score、cosine表示排序依据；matched_terms是实际重合的词项；searched_fields说明搜索检查过哪些字段。语义匹配不一定有相同文字。

## 八、失败、更新、中断与并发

1. 每次工具搜索最多补32个待建向量片段，每批16个。该限制控制单次额外调用，不是只检索最近32条；词项搜索仍覆盖此次扫描的全部记录。
2. 每批成功后提交向量缓存，再做下一批。外部请求放在数据库事务之外。
3. 第二批中断，第一批仍可复用；重新搜索会对账并继续补缺，不必重新付第一批向量费用。
4. 当前进程内，项目/用户/记录类型共用补建锁。拿到锁后重读缓存，避免两个并发子调用同时补同一批。
5. 多个独立服务进程仍可能重复补建；本轮没有实现跨进程租约或分布式锁。进程中断可恢复缓存，不等于已保证多进程并发去重。
6. 模型签名变化会使旧向量失效并按预算重建；返回剩余片段数量。不同维度、NaN、无穷值、零范数向量会拒绝，转为词项搜索。
7. 模型异常不吞成“全库为空”：warning保留错误类型，mode说明实际使用词项还是混合；semantic_configured表示配置存在，semantic_available表示此次语义路径可用。
8. source_version来自原表内容指纹。候选回读时原记录变化就拒绝旧版本，要求重新定位；删除或越权编号不能从缓存读出旧正文。

这里的版本核对范围是被定位的源记录。例如题目版本核对不冻结未来提交；用户要“最近三次”时仍读取查询当时的提交事实。本轮没有新增跨多个工具调用的一致快照。

## 九、追问与重建workspace后继续

模型结合用户原话、最近聊天和真实候选判断。如果已有明确当前题目或上文指向，就可以直接查询；多个对象会导致不同答案且缺乏区分信息时，应展示差异并追问。

课程里的循环/递归只是测试例子，生产代码没有为这些中文例句写意图匹配规则。

每次搜索保存原问题、候选顺序、真实编号和版本。下一轮加载当前用户、当前会话最近两次候选，主Agent及对应子角色可见；条目标为prior_candidates_not_selection，表示“此前候选”，不表示用户已经选择。

子Agent可用`record_search(action="recall",resource_type="...")`回看。模型要结合实际展示给用户的次序理解“第二个”，不能使用后来重新搜索的排序替代。

候选上下文有边界：每次参考最多保留前5项、最近两次搜索。完整原始快照留在数据库，但本轮没有做任意旧搜索编号的分页回忆接口；非常久远、展示顺序不明或超出可见候选时仍应追问。

澄清判断由模型与提示约定完成，并没有额外的强制澄清状态机，也没有宣称任何模糊问法都能100%理解。代码强制的是权限、编号、版本和参数；语义选择还需要评测。

## 十、成本回执

复用现有CURRENT_USAGE/UsageLedger，每个实际embedding批次和查询都记录开始、结束、耗时、状态和record_embedding标签。异常尝试也保留。

已核对当前安装OpenAIEmbeddings的源码：它的普通接口只返回向量，舍弃provider usage。本轮针对当前OpenAI兼容配置，使用同一个底层client和调用参数，保留响应里的prompt_tokens/total_tokens。该类调用输出Token记0，输入与总Token采用真实回执。

通用embedding适配器若只给向量不给usage，模型调用数仍登记，但Token标未知。不能把已知Token小计当完整账单，也不能把未知费用当0。

范围限制：这次新增账本适配的是record_search的embedding调用。原知识库knowledge_search的旧embedding路径没有在本轮一起改造。没有新增价格表，真实费用仍不能仅凭Token推算并声称精确。

## 十一、如何验证与实际结果

实际验证结果、运行目录与用量统一见`learning_eval/reports/record_search_verification.json`。验证分三类：

- 本地SQLite测试：实际建库、插入、查询、修改、删除、隔离，结果可核对。
- 人工向量测试：检验混合算法、缓存、错误分支和并发协调；不证明真实embedding理解能力。
- 真实模型测试：真实聊天模型与embedding，走正式主子Agent执行入口；资料仍是合成样本，不是你的真实学习效果评估。

真实运行保留所有尝试。首轮两条模糊定位成功；“歧义”案例因夹带当前练习线索而未追问，最初验收记失败。核对源码发现workflow.current确实提供了明确候选；随后修正合成样本为两道已关闭、其他历史会话的练习，不为让测试过而强制模型遇到多个候选就必须询问。

同轮账本显示并发搜索重复补建源向量，新增复现测试确认原先同两条记录被补建两次（4条文本），加入进程内协调后只补一次（2条文本）。查询向量仍按每个实际问题各生成一次。

后续“第二个”真实测试还暴露过一次误派：主Agent理解对题目编号，却派给learning；后端拦截后改派practice拿到正确成绩，但整轮仍按既有规则记incomplete。该失败报告完整保留，随后补强资源owner、角色目录与具体权限反馈。它证明“答案数字正确”和“整轮执行成功”必须分别验收。

### 最终实际验收

本地相关回归132项全部通过，其中本轮新增25项，最新一次用时88.128秒；完整输出见record_search_release_regression.log。断进程测试真实结束了子进程，但使用人工向量替身：第一批16片已落盘，重建服务后只补剩余19片。

最终运行源码哈希已与下列两轮真实报告核对一致。两个报告合起来覆盖五个场景，均通过：

| 场景 | 实际结果 | 耗时 | 模型调用数（含embedding） | Token |
|---|---|---:|---:|---:|
| 模糊学习描述 | learning搜索后按record_id=1回读，找到“终止条件多执行一轮” | 15.360秒 | 10（其中向量3次） | 40007 |
| 模糊练习定位后最新三次 | practice定位iteration-sum，再按archive_id查出97、83、69 | 13.172秒 | 9（其中向量3次） | 34181 |
| 两道合理候选 | 展示递归/迭代差异并追问，没有擅自确定一项 | 21.281秒 | 10（其中向量4次） | 42628 |
| 重建workspace后说“第二个” | 对应原展示第二项iteration-sum，查出97、83、69 | 11.187秒 | 5（向量0次） | 39876 |
| 再自然修改为递归那一道 | 目标切换recursive-sum，查出64、57、48 | 12.265秒 | 7（向量0次） | 67682 |

前两项：`learning_eval/reports/record_search_real_20261023_002821-48e9c3/summary.json`。

后三项：`learning_eval/reports/record_search_real_20261023_003047-acb454/summary.json`。

这里的重建workspace是真实重新创建工作区对象、从磁盘加载聊天与候选，未声称把整套网页服务或桌面进程杀死再重启。真正的子进程强制终止验证用于索引批次恢复，二者分别报告。

所有调试与失败尝试合计17轮真实请求，16轮执行completed、1轮incomplete；共150次模型调用（113次聊天、37次embedding），808689个已记录Token，其中embedding3894，服务商用量缺失0次。首轮歧义样本的质量检查失败与执行状态completed是两个维度，也没有删掉该轮。

没有应用核验过的单价表，总费用保持unknown/null，不填0。上述总量是本课所有调试运行，不能当成用户问一次问题的成本。单次成本应查看对应request_id账本。

测试也显示已有主子调度的上下文开销较高。复用向量可以少付源文本embedding费用，但不会自动减少主Agent/子Agent多轮重复发送的聊天上下文Token。模型有时仍多读、补充未要求的背景或重复回答；本轮通过的是定位、回读、隔离与衔接的指定检查，没有宣称达到最低成本或最简回复。

执行命令：

```powershell
# 不调用模型接口
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_record_search -v

# 使用当前配置，会产生真实模型费用；默认命令不会隐式运行
.\.venv-deepagents\Scripts\python.exe -m learning_eval.real_record_search --real

# 仅检查多候选、补充与重建workspace场景
.\.venv-deepagents\Scripts\python.exe -m learning_eval.real_record_search --real --case clarification
```

最终检查也核对业务原表没有改变。索引、会话聊天、候选快照、请求账本会写入隔离运行目录，这些内部记录写入不等于新增了学习记录或练习。

## 十二、自己动手

1. 应用重启加载新工具后，在同一项目保存一条主题“迭代控制”、详情含“for与while”的学习记录，再用自己的说法询问。不要直接复制测试问题。
2. 看执行记录：是否由learning调用record_search？是否随后learning_records(read)？回答是否忠于原记录？
3. 新建两道内容相近、答案不同的题，把当前练习线索与历史上下文记录下来，再提一个确实无法区分的问题。观察追问是否必要，而不是只检查出现问号。
4. 回答“第二个”或用一段自然描述选择，同时调整查询数量；对照实际展示顺序与最终archive_id。
5. 比较topic="循环"与topics_exact=["循环"]对“嵌套循环”的结果，理解包含与精确集合的差异。
6. 修改候选对应的原记录，再用旧版本回读，观察过期错误与重新定位。
7. 在隔离配置中停用embedding，检查mode/warning；服务异常时不能据此推断没有学习历史。
8. 同一个问题再次询问，比较record_search_index与record_search_query的调用数，确认源向量复用；查询本身仍可能收费。

建议先做1、2，再做3、4。不要为了实验删除正式数据库；现成自动化测试使用隔离目录。

## 十三、当前限制与后续建议

- 召回门槛、分块参数未经大数据量调优；没有独立重排序器、主题别名体系或自动学科分类。
- 语义候选不提供“全库所有相关项”穷尽保证；统计必须明确真实范围。
- 搜索前仍全量对账，当前实现面向本地项目规模；没有完成大库吞吐或多服务进程性能验收。
- 源记录状态等版本字段变化也可能触发重建向量，后续可拆分“文本版本”与“完整源版本”减少费用。
- 当前补建按稳定编号顺序进行，首次大库搜索可能向量尚未覆盖目标；有明确pending/complete提示，但未实现后台自动持续建库。
- 模型仍可能多读、答复重复、错误断言唯一匹配；一次真实测试成功不等于语言层问题已根治。
- 不保证在途同步HTTP请求在用户停止的瞬间被服务商取消；若缺少最终usage，账本标未知，不能补造Token。
- 本轮未修改网页布局。新工具的执行记录与usage沿用已有网页事件和账本；没有新增专用候选选择面板。

本课“后续建议”不是已经实现的能力，也不是自动获得的后续实施授权。
