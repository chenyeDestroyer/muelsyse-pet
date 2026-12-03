# 全范围业务查询：先筛选，再排序，最后分页

日期：2026-10-22。本课是用户已批准的“第一步”实施说明。

## 1. 生活例子与学习目标

假设书桌抽屉里有100张学习卡片。旧工具先拿出最近20张，再在这20张里找“循环”，如果那张卡片在更早的位置，就会漏掉。

新工具是先让数据库在当前项目全部卡片中找出符合条件的，再按时间排列，最后取你要的3张或一页。依然可以每页只取20张，但“20”现在是**结果页大小**，不是搜索历史的范围。

本课要理解：仓库层与工具层分别做什么；WHERE、ORDER BY、LIMIT的职责；题目与作答的区别；分页回执；时间与状态的边界；如何用测试证明旧资料真的能查到。

本轮已实现上述结构化查询，没有实现业务记录的语义索引、同义主题识别、自然日期解析器或强制澄清状态机。增加课程不等于你已经理解，后面的练习用于自己核对。

## 2. 修改前后有什么不同

| 行为 | 修改前 | 修改后 |
|---|---|---|
| 找较早的学习主题 | 先取最近20条，再在Python里筛主题，可能漏查 | 在授权范围全部记录中先筛主题，再返回一页 |
| 查最早三条 | 工具没有升序参数 | order=asc、limit=3 |
| 查最近三次成绩 | 练习列表主要列题目档案，不等于提交次数 | record_type=attempts，按提交时间查询每次作答及其assessment |
| 指定时间和状态 | 未完整暴露 | start_time/end_time、filter_status |
| 多于一页 | 工具缺明确下一页回执 | total_matches、has_more、next_offset |
| 查当前待复习 | 原逻辑先取每主题最新状态 | 继续保持这个规则，再进行条件筛选与分页 |
| 读取、创建、批改等原操作 | 原工具负责 | 原action与写入流程保留，不引入新的写权限 |

旧的内部 recent()/pending_review() 方法仍保留，供旧界面、上下文和报告使用。本轮改的是 Agent 练习/学习记录工具的读取分支，并不意味着所有界面的“最近列表”都已经变成全量查询界面。

## 3. 代码集成在哪里

```mermaid
flowchart TD
    U[用户自然语言] --> M[主Agent选择角色]
    M --> A[practice或learning子Agent选择工具和参数]
    A --> T[agent_core/tools.py]
    T --> V[record_queries.py校验查询条件]
    V --> R[练习或学习Repository]
    R --> D[当前项目learning.sqlite执行SQL]
    D --> P[同一读快照返回本页和匹配总数]
    P --> A
    A --> M
    M --> O[根据真实记录回答]
```

没有新增Agent，没有让模型自己写SQL，没有新增网页接口或迁移数据库。现有工具工厂会把扩展后的参数继续装配给practice、learning；单Agent也复用同一套工具。

| 修改/新增文件 | 职责 |
|---|---|
| `record_queries.py`（新增） | 公共参数校验、日期归一、SQL条件、匹配总数与分页；不依赖模型框架 |
| `practice_repository.py` | 增加query，分别查询题目档案与单次作答，作答关联父题主题 |
| `learning_repository.py` | 增加query，查询历史或每主题最新状态 |
| `agent_core/tools.py` | 两个已有工具暴露新读取参数，返回范围和分页回执；澄清learning_progress不是普通记录详情查询 |
| `agent_core/roles.py` | 主、子Agent职责与查询方法说明，区分题目、作答、记录详情和计划证据 |
| `learning_eval/tests/test_record_queries.py`（新增） | 22项针对性本地测试，使用真实隔离SQLite，模型接口不参与 |
| `learning_eval/real_record_queries.py`（新增） | 三个自然语言真实模型案例，支持--case选择，默认不运行收费请求 |
| `learning_eval/docs/RECORD_QUERY_IMPLEMENTATION_PLAN.md`（新增） | 实施范围、步骤和验收计划 |
| `learning_eval/docs/GLOBAL_RECORD_QUERY_LESSON.md`（新增） | 本课项目副本；Obsidian正本另有同步回执 |
| `learning_eval/reports/record_query_regression.json`、`.log` | 最终57项回归结果与详细日志 |
| `learning_eval/reports/record_queries_real_*/` | 两轮真实模型运行、隔离数据、各请求结果、工具事件与usage账本 |
| `learning_eval/reports/record_query_verification.json` | 汇总、源码哈希、费用缺失范围与人工观察 |
| `learning_eval/reports/record_query_lesson_sync.json` | Obsidian正本路径与哈希同步回执 |

修改前的四个已有文件保存在 `E:\LangChain\muelsyse-pet-record-query-backup-20261022-223935`。当前目录不是Git仓库，因此没有创建提交或PR，也没有覆盖正式用户数据库。

## 4. SQLite具体执行了什么

SQLite中可以把新查询的逻辑理解为下面的SQL。实际代码还有列名、时间和状态的白名单校验，此处为学习用节选：

```sql
SELECT id, topic, status, detail, created_at
FROM learning_records
WHERE user_id = ?
  AND instr(record_casefold(topic), ?) > 0
ORDER BY julianday(created_at) ASC, id ASC
LIMIT ? OFFSET ?;
```

- `WHERE`：先限定当前用户和需要的主题/状态/时间。
- `ORDER BY`：按时间升序或降序。时间相同时再用稳定次级编号排序，减少普通翻页时的顺序不确定。
- `LIMIT`：最多返回多少条匹配结果。
- `OFFSET`：跳过多少条已经排序好的匹配结果，用于下一页。
- `?`：绑定参数的位置，用户文字不是直接拼成SQL。

`record_casefold`是本模块注册给SQLite的文字函数，用Python的casefold统一大小写；`instr`做字面包含匹配。因此搜索`gradient`可以命中`Gradient`，但不会自动把“调整参数”理解为“梯度下降”。后者属于后续的语义定位。

`%`和`_`也按原字面搜索，不会偷偷变成LIKE通配符。模型传入的order只能是asc/desc，表名和SQL表达式由代码选择；模型无法传入数据库路径、用户ID、项目ID或任意SQL。

“全范围”指当前可信workspace对应的项目数据库及绑定用户。它不是跨项目、跨用户搜索。

## 5. 练习档案与作答，为什么要分开

一个题目可以提交五次，分数可能依次是40、54、66、79、93。

- 题目档案只有1份：`practice_archives`。
- 作答记录有5条：`practice_attempts`。
- 档案中的assessment主要表示档案最新批改结果；不能复制它当每次提交的成绩。

现在查最近三次已批改作答可以调用：

```python
practice_records(
    action="list",
    record_type="attempts",
    topic="循环练习",
    filter_status="assessed",
    order="desc",
    limit=3,
)
```

返回每条作答自己的attempt_id、attempt_number、answer、feedback、assessment、created_at等，并带父题archive_id、topic、question。如果只查某一道已知题目，可同时传真实archive_id；它会进入SQL筛选，不能只写在参数里却被忽略。本轮专门复现并修复了这一边界。

其中查询回执的`time_field=submitted_at`说明排序的业务含义是提交时间；实际存储使用作答行的created_at。本轮没有新增单独的graded_at字段，不能把updated_at冒充准确的批改完成时间。

查最早三道题则使用record_type=archives、order=asc。两个查询对象不同。如果用户只说“最近三次”，上下文又无法确定，现有角色提示会要求澄清，但本轮没有增加强制澄清协议。

## 6. 工具参数怎么用

| 参数 | 含义与边界 |
|---|---|
| action | 原有动作继续保留；新练习筛选参数用于list，学习筛选用于list/review |
| record_type | 仅练习列表：archives题目档案；attempts每次提交 |
| archive_id | 练习list中可精确限定某道题；读取详情仍使用原read动作 |
| topic | 在全部授权候选中做大小写无关的字面包含筛选，最多200字符 |
| filter_status | 读取时的状态条件；不同对象只允许自己的状态集合 |
| order | asc最早在前；desc最近在前 |
| limit | 每页1～100条，默认20；不是先取20条再筛选 |
| offset | 非负分页偏移，默认0；不能传负数或超出SQLite整数范围的值 |
| start_time/end_time | 创建/提交时间范围，起点包含、终点不包含 |
| latest_only | 仅学习list：先取每个主题最后追加的一条，再进行状态等筛选 |

学习工具已有的`status`参数保留给record写入。读取时用新参数`filter_status`，避免默认status=learning导致所有查询都被误限为“学习中”。

例如：

```python
# 历史中出现过“待复习”的记录，可以包含之后已解决的旧事件
learning_records(action="list", topic="循环", filter_status="review")

# 当前仍待复习的主题，必须先确定每主题最新状态
learning_records(action="review", topic="循环")

# 当前每个主题的最新状态，只保留其中已理解的
learning_records(action="list", latest_only=True, filter_status="understood")
```

“最新状态”继续使用原项目的每主题最大记录id语义，表示最后追加的状态事实。历史查询则按记录created_at排序。回填历史时间与当前状态不是同一概念。

review固定latest_only=true、filter_status=review。如果同时要求review动作和understood筛选，会明确报参数矛盾，不会悄悄返回另一种结果。

## 7. 时间为什么要专门处理

`2026-01-01T08:00:00+08:00`与`2026-01-01T00:00:00+00:00`表示同一时刻。不能只按字符串看前后。

新代码先校验并归一查询时间，再用SQLite的julianday比较记录时刻。完整时间必须带时区；YYYY-MM-DD则按运行电脑当地零点解释。

区间采用：

```text
start_time <= 记录时间 < end_time
```

例如要查1月1日到1月3日整天，结束边界应为1月4日零点。这样两个相邻时间段不会在边界重复统计。工具说明已经告诉模型这一规则，用户不必直接填写这些字段。

本轮实现的是工具接受明确日期条件；没有新增“上周”“前天”等自然时间解析器，也没有全面验证模型对所有相对日期的理解。日期使用运行电脑的本机时区，未新增用户时区设置。

## 8. 返回结果为什么多了这些字段

以下节选来自真实模型的最早三条查询：

```json
{
  "count": 3,
  "total_matches": 35,
  "has_more": true,
  "next_offset": 3,
  "query_status": "found"
}
```

- count：本页返回3条。
- total_matches：当前条件一共匹配35条，不是整个项目所有种类数据的总量。
- has_more：还有下一页。
- next_offset：下一次按相同条件请求时，从3开始。
- query：实际主题、状态、归一后的时间、排序、页大小、查询对象等条件。

如果offset=100，但一共只有35条，本页records为空，total_matches仍为35。模型应解释“该分页位置没有内容”，不能说“项目没有学习记录”。

工具的records/count/source/scope等主要字段继续保留。学习工具原先query仅为主题字符串，现在扩展为条件对象；如果你另写了依赖旧query字段类型的外部脚本，需要同步调整。仓库内部旧recent方法的返回类型没有改变。

统计总数和取当前页发生在同一个SQLite读快照，避免本页count与records各自看到不同瞬间的数据。但是**不同翻页请求之间不是同一个历史快照**；如果期间新增、删除记录，offset分页可能发生位移。这是当前明确限制，尚未实现跨页快照或游标分页。

## 9. 真实模型实际怎么调用

本轮问题没有直接指定工具名，测试的是自然语言通过现有执行入口选择新参数。

最终运行目录：`learning_eval/reports/record_queries_real_20261022_225920-4f06ef/`。

### 案例一：最早三条学习记录，多Agent

用户问：“请查当前项目最早的三条学习记录，逐条给出主题、记录日期和状态。只查已有记录，不新增或修改内容。”

实际工具申请：

```json
{"action":"list","order":"asc","limit":3}
```

由learning调用learning_records，返回record_id 1、2、3，日期分别是2026-01-01、01-02、01-03；匹配总数35。数据和查询方向正确。

### 案例二：超过近期窗口的旧主题，多Agent

用户要求查询全部历史中的“早期限定主题”。它位于35条中的最早一条，旧的最近20条窗口看不到。

实际申请：

```json
{"action":"list","topic":"早期限定主题","order":"asc","limit":100}
```

匹配总数1，真实详情包含“白鹭四号”，has_more=false，说明不是仅搜索最近20条得到的结果。

### 案例三：同一道题最近三次已批改作答，单Agent

实际申请：

```json
{"action":"list","record_type":"attempts","topic":"循环练习","filter_status":"assessed","order":"desc","limit":3}
```

查询返回第5、4、3次作答，分数93、79、66；没有把同一道题当成三道题，也没有重复使用档案最新分数。查询后业务表与测试前一致。

## 10. 失败尝试、修正与不能夸大的地方

先运行了三个失败测试：一个确实复现旧主题被最近20条漏掉，另两个确认仓库缺少新query方法。之后才实现业务代码。

首轮真实测试目录：`learning_eval/reports/record_queries_real_20261022_224648-68ed60/`。其中旧主题已经正确查到，但主模型额外要求子Agent补查计划进度，子Agent把练习archive_id当成plan_id，引发KeyError，整轮标为未完成。

修正的是职责说明：普通学习记录的主题、日期、状态、detail已经由learning_records提供；learning_progress用于计划批改证据；不同资源编号不能互换。没有放松工具错误检查或把failed改成success。

修正职责说明后第二轮三个案例的查询验收条件通过；补上题目编号过滤后，最终第三轮三个案例再次通过。但是这不等于所有自然语言行为已完全可靠：

- 第二轮案例一的结尾出现了一句“保存好了”，与只读事实不一致；业务表核对确认没有发生写入。该轮记录保留在`record_queries_real_20261022_225006-7b8558`，后续应补答复与写入回执一致性检查；最终一轮未出现这句话，不能据此宣称此类幻觉已根治。
- 第二轮案例二额外查过笔记目录，最终案例二又额外读取了全部35条记录进行复核。提示词不能保证消除所有不必要读取，也不能把查询取对数据等同于Token使用最省。
- 本轮真实测试的passed只覆盖脚本中列出的完成状态、工具使用、目标记录/答案值和业务表未变等条件，不是对全部措辞、权限、延迟和推理质量的认证。

三轮共9次用户请求，包含那次未完成尝试，共记录**52次聊天模型调用、303095 Token**。最终一轮3个查询验收通过，15次模型调用、88501 Token。没有删除失败尝试，也没有把多轮Token误称为成功任务单次成本。

本轮不调用embedding；聊天费用未依据已核对的价格表计算，总费用保留未知，不能写0元。

## 11. 本地验证实际结果

新增22项业务查询测试，覆盖：旧主题、最早/最近、题目与作答、题目编号限定、分页、空页、时间时区、字面特殊字符、非法参数、用户/项目隔离、最新状态、单/多Agent工具装配、查询不改业务数据。

加上相关既有业务、结构修复、单Agent及只读查看回归，**最终58项通过，0失败、0错误、0跳过**。没有把模拟模型结果计为真实模型验证。

可运行：

```powershell
Set-Location 'E:\LangChain\muelsyse-pet'

# 本地真实SQLite与工具测试，不调用模型
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_record_queries -v

# 三个隔离的真实模型案例，会调用已配置接口并可能产生费用
.\.venv-deepagents\Scripts\python.exe -m learning_eval.real_record_queries --real

# 只运行一个真实案例
.\.venv-deepagents\Scripts\python.exe -m learning_eval.real_record_queries --real --case old-topic
```

评测资料与结果全部在learning_eval，不读取正式教材，也不把真实业务资料或密钥迁入评测目录。每次真实测试生成新的目录。

## 12. 你在网页里怎么观察

1. 关闭并按原方式重新启动应用，让Python加载新工具定义；已经运行的旧进程不一定自动获得新代码。
2. 进入有练习或学习记录的目标项目。空项目得到无匹配是正常结果，不能拿它测试“历史中有旧记录”。
3. 分别询问最早三条、最近三条、指定主题、指定时间段；再明确询问“最近三次已批改作答，不是三道题”。无需提工具名。
4. 打开伙伴工作台执行过程，查看主Agent委派与tool_started.arguments，核对order、record_type、filter_status、topic和limit。
5. 在工具返回中看count、total_matches、has_more、next_offset与query。必要时要求继续下一页。
6. 对照原始记录核验分数和时间。答复声称保存并不等于真的保存，需要写入回执；本轮真实测试就展示了这一区别。

## 13. 自己动手的练习

- 用新增测试理解“35条里只有最早一条匹配”的案例，解释为什么旧方法返回0、新方法返回1。
- 把order从asc改成desc，其他条件保持不变，先预测再观察返回编号。
- 在同一道题上保留多次作答，分别查archives和attempts，解释为什么数量不同。
- 比较list(filter_status=review)与review动作：前者可以是历史，后者是各主题最新状态。
- 翻页时记录total_matches与count，解释“空页但总数35”为什么不是没有资料。
- 思考“重复执行那个知识点”能否匹配主题“循环”：本轮没有做同义语义定位，不能把没命中误判为数据库没有记录。

## 14. 当前限制与下一步

已实现的是结构化SQL查询，不要求用户自己写SQL，但模型仍可能把自然语言转错条件。主题目前为字面包含，不是语义搜索；只查topic，不自动搜索所有备注、题干或答案全文。

仍未实现：业务记录语义候选索引、主题别名归一、强制澄清协议、跨项目搜索、自然时间解析器、跨页快照、并发负载性能验收。没有把提交时间当成批改时间，也没有新增独立graded_at。

每页最多100条用于控制返回规模，不代表返回正文一定适合模型Token预算；长备注、长题目仍可能触发已有上下文容量保护。模糊查找和澄清应在下一步单独设计，不要用一次查询成功证明这些问题已经解决。
