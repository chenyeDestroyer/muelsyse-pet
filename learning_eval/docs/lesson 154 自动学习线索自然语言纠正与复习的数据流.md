# Lesson 154：自动学习线索、自然语言纠正与复习的数据流

## 1. 学习目标与生活例子

把这个功能想成老师的教学手册。学生问了一次“self 是什么”，老师可以记“今天接触了 self”，但不能直接记“不及格”。学生说“我还是不会区分 self.x 和 x”，才有理由记下具体困难。学生说“先别复习”，只是改变教学安排，不等于答对了一场测验。

本课要理解三件不同的东西：**学过/问过的线索、理解状态的依据、复习意愿**。模型负责理解表达，程序负责校验原话来源、限定项目、事务保存、去重和查询。程序不能靠一条聊天准确读出人的全部认知水平。

本课对应 2026-10-26 的实际修改。配套真实模型测试使用 `deepseek-flash`、合成用户、独立工作区；没有修改实际用户的学习数据，也没有把教材上传做这些测试。

## 2. 修改前后

| 问题 | 修改前 | 修改后 |
|---|---|---|
| 普通学习提问 | 通常不进入学习记录 | 成功轮次后可自动提取明确主题，记 learning；不是薄弱认证 |
| 明确困难 | 可由工具显式登记，或成为旧记忆事实 | 联合提取到 learning_records，并保留原话证据 |
| 我已经会了 | 依赖模型正确选择原工具 | learning 子 Agent 查真实主题，再 observe 保存自报 understood |
| 暂时不复习 | 缺少与学习状态独立的偏好 | preference=paused，不改变原 status |
| 泛泛要求复习 | 有 review 查询，但缺少完整证据与偏好链 | recommend 全库筛选最新待复习且未暂停的主题 |
| 后来又问了同一问题 | 容易在设计上误用“最近一次状态覆盖” | question 只追加证据，不覆盖已有状态 |
| “之前那个我会了”对象不明 | 自动提取有猜测对象风险 | 自动提取须有明确 topic_quote；主对话确认具体对象后才能工具更新 |

保留了主、子 Agent 分工，也保留原 `learning_records(record/list/read/review)`。新增的是同一个工具的三个 action：`profile`、`recommend`、`observe`。没有再建一套“掌握度 Agent”或向量记忆数据库。

## 3. 哪个文件改了什么

| 文件 | 本轮职责 |
|---|---|
| `learning_observations.py` | 新的证据服务：初始化证据表、事务写入、校验原文引用、同消息同主题去重、计算复习偏好、查询当前画像、联合提取提示词 |
| `learning_repository.py` | 继续保存原学习历史；待复习查询排除显式暂停项，先取每主题最新状态再筛选 |
| `companion_harness/memory.py` | 原来那一次轮末记忆提取改为联合输出 memories 与 learning_observations；学习线索另入 learning.sqlite |
| `companion_harness/engine.py` | 把当前项目 repository 交给提取器；绑定本次新消息与原话；记录提取回执、失败警告；补充主 Agent 行为说明 |
| `agent_core/tools.py` | 扩展 learning_records；observe 的消息编号由程序提供，模型不能自己填用户/项目/消息编号 |
| `agent_core/roles.py` | learning 负责查询/纠正/复习建议；暂停不等于已懂；不凭提问认定薄弱；不凑候选 |
| `agent_core/tool_policy.py` | observe 登记为写操作，profile/recommend 登记为读操作，沿用现有执行与错误处理体系 |
| `agent_core/evidence.py` | 子 Agent 返回主 Agent 的有界证据中保留 topic_key、证据、复习偏好等字段，避免转交时丢失 |
| `learning_eval/tests/test_learning_observations.py` | 离线边界测试，包括重复消息、暂停恢复、未知主题、原话伪造、模糊指代、续跑的新消息身份 |
| `learning_eval/learning_observations_probe.py` | 真实主子 Agent 七场景闭环，保存真实模型消息、工具事件、每轮前后状态和 Token |
| `learning_eval/learning_observations_review_probe.py` | 复制成功测试的合成数据库，再测回答是否排除暂停项、弱问题不降级、模糊请求先追问 |

项目当前还有其他工作的未提交修改，不能把这些文件相对 Git 基线的所有差异都算成本课新增内容。

## 4. 数据具体保存在哪里

正式已登记项目：`<项目目录>/.companion/learning.sqlite`。例如原有随机过程项目的路径规则为 `E:/Vibecoding Project1/随机过程/随机过程学习/.companion/learning.sqlite`；本次没有写这个真实库。

测试使用 ProjectWorkspace 的隔离目录映射，实际路径附在后面的实验结果中。用户与项目由工作区绑定，模型没有切换它们的参数。

### 4.1 原表 learning_records：学习状态历史

| 列 | 含义 |
|---|---|
| id | SQLite 自增历史记录编号，例如 1、2、3、4 |
| user_id | 可信工作区绑定的用户 |
| topic | 可读主题名称 |
| topic_key | 主题键，现有规则为规范主题名的 casefold；不是向量 |
| status | learning / review / understood |
| detail | 文本字段，新线索在里面保存 JSON learning_evidence；旧的普通备注仍可读取 |
| created_at | 这次记录的创建时间 |

仍采用追加历史，不删除旧状态。当前状态取同 user_id、topic_key 的最大 id。旧记录2是 review、后来的记录4也是 review，并不代表有两项待复习知识点。

### 4.2 新表 learning_observations：来源与意愿

| 列 | 含义 |
|---|---|
| id | 证据编号，注意与 learning_records.id 属于不同表 |
| user_id | 用户范围 |
| message_id | 产生这次证据的真实用户消息编号 |
| topic_key | 对应主题 |
| kind | question / difficulty / self_report / preference |
| quote | 用户原话的逐字引用 |
| observation | 模型对这条线索的简短说明，仍是模型解释 |
| review_preference | NULL 表示未设置；paused / enabled 表示明确调整 |
| record_id | 本次真正新增的学习历史记录；只改偏好或弱问题不改状态时为 NULL |
| created_at | 证据时间 |
| receipt | JSON 写入回执，含实际学习记录编号、是否改变状态、偏好引用等 |

唯一约束 `(user_id, message_id, topic_key)` 防止同一消息、同一主题被工具与轮末提取重复保存。若同一句话分两次调用“已懂”和“不复习”，第二次可以补上之前未设置的偏好；不会再新增一条学习状态。反序到达时先保留偏好，再补上同一句话的明确自报状态，也有离线回归覆盖。已设置的同消息偏好不被后续推断覆盖。

复习偏好取该主题最近一条非空设置；不另存一份掌握状态。**当前状态与偏好是从历史查询得到的，不是两个互相同步的画像文件。**

原有 `memory.sqlite` 继续保存目标、长期偏好和角色相处事实。新的联合提取提示词不把学习困难/掌握/复习状态重复存成另一份权威记忆。以前保存过的旧困难事实不会被批量删除，回答当前状态时应回查 learning_records。

## 5. 场景一：普通提问自动留下线索

用户：`Python实例方法里的self是什么意思？用两三句话讲清楚就好。`

```text
入口保存本轮用户原话、消息编号与工作区身份
 → 正常新旧任务判断（本轮没有重写此模块）
 → 上下文装配器按预算选择角色说明、必要历史与记录背景
 → 主 Agent 回答知识问题；不要求每个普通问题都派 learning 子 Agent
 → 正式执行状态 completed
 → 轮末 MemoryStore.learn（复用原记忆提取调用）
 → SystemMessage：联合提取规则＋最多40个最近主题的名称/键/状态/偏好
 → HumanMessage：当前用户原话，至多10000字符
 → 模型返回 JSON：memories + learning_observations
 → 程序验证 quote 与 topic_quote 的来源
 → LearningObservations.observe
 → SQLite事务：新增 learning_records + learning_observations + receipt
 → memory_updated 事件写入请求日志；调用纳入本轮usage
```

第一次问 self：status=learning，kind=question，certainty=inferred，mastery_verified=false。这表示“发现一个学习主题”，不能解读成“掌握度只有20%”。本轮真实测试只有主模型回答和联合提取两次模型调用，没有 learning 子 Agent 工具往返。

`topic_quote` 是自动提取的主题锚点。例如 self 必须真的出现在这次用户原话里，也能在目标主题名中找到。只有“之前那个我会了”时，提取器不能根据最近的待复习项猜对象。明显缺少主题锚点会跳过，并记录 skipped_observations；不是偷偷更新后再让用户纠正。

## 6. 场景二：明确困难与自然语言纠正

用户自述分不清 self.x 和 x：自动提取 difficulty，程序新增状态 review。模型是否理解这句话仍需核查，程序的字符串引用校验只能证明“这句话确实说过”，不能证明语义归类绝对正确。

用户后来：`self表示当前实例这件事我已经理解了，这个知识点不用再复习。注意：self.x和局部变量x的区别我仍没懂。请更新我的学习情况。`

```text
主 Agent AIMessage.tool_calls → start_task(agent=learning, ...)
 → learning 收到独立 SystemMessage（职责与工具边界）
 → 状态消息：程序冻结的当前用户原话、项目与任务上下文
 → HumanMessage：主 Agent 委派内容（不能替代用户原话）
 → learning AIMessage.tool_calls：learning_records(profile, topic=self)
 → Python执行SQL，返回当前主题、topic_key、status、quote与偏好
 → ToolMessage.tool_call_id 与这次工具申请对应
 → learning 再发 observe(self_report, topic_key=真实键,
                         status=understood, quote=当前原话片段)
 → 程序从 CURRENT_LEARNING_SOURCE 取真实新消息编号和原话
 → SQL事务更新历史与证据，返回 saved=true 回执
 → preference 操作将“self含义”设为paused
 → 子 Agent 总结＋真实回执＋查询证据返回主 Agent
 → 主 Agent 根据回执说明已完成，不能只凭自己说过“会保存”
 → 轮末联合提取若再次识别同主题，去重或补尚未设置的偏好
```

新旧 J 意图判断没有移到这个模块，也没有删除。这里改的是学习状态业务。续跑时，练习批改可以仍需要旧题对应的原始作答身份；学习纠正却必须属于用户的新消息，因此本轮用单独 ContextVar 绑定当前学习证据来源，避免动坏原始作答的身份规则。ContextVar 会随异步任务传播，退出时在 finally 复原。

## 7. 场景三：暂停与恢复不是状态改分

`先别复习self.x与x，不是说我懂了`：kind=preference、review_preference=paused，status仍review。

`恢复这个具体主题的复习推荐`：在主题明确后写 enabled，status仍review。

只有再次明确自报或真实评测路径才能改变相应状态。后来普通 question 不覆盖已有状态；自动 difficulty 也不擅自把 understood 降级。现有 practice 批改与计划同步仍保存实际作答证据；本轮没有新做测验掌握率算法，也没有把一次答对自动认定为 mastered。

如果用户明确指定“虽然暂停过，今天我想复习self”，可以按本次要求解释；这不自动等于永久开启该主题的复习推荐。

## 8. 场景四：只说“复习一下”

```text
主 Agent → 委派 learning
 → learning_records(recommend)
 → SQL先取每主题最新学习状态
 → 筛 status=review 且最近有效偏好!=paused
 → 然后排序、LIMIT/OFFSET分页
 → ToolMessage 返回真实编号、原话、状态、偏好、total_matches
 → 必要时 profile/read/list 补历史依据
 → 子 Agent 的来源检查保留证据字段
 → 主 Agent 提供有依据的复习方向，等待用户选
```

这里是 SQLite 精确查询，不是教材 RAG，也没有调用 embedding。若用户模糊描述“之前那个混淆的东西”，仍可由 learning 使用原有 record_search 找业务记录候选，再回原表核对。教材知识检索和查询“我以前学得怎样”是两条数据路径。

`profile/recommend.total_matches` 是当前匹配的主题数；`list` 默认是历史记录数。不能把“当前2个主题”说成“历史只学过两次”。

没有待复习证据时可以提供未暂停的近期学习方向，并说明掌握程度未知，或询问是否做小测。不要为了凑3个选项，把暂停项重新包装成备选。模型可以解释相关扩展，但必须标明“这是新方向，不是记录里已有的薄弱点”。

## 9. 场景五：模糊纠正与不记录

`之前那个知识点我已经会了`：如果当前对话无法唯一指向具体主题，主/子 Agent 先列候选追问，不写业务状态。自动提取也不能越过这次澄清。最新真实测试中，主 Agent 列出了记录3和4；数据库保持记录3 understood、记录4 review。

`这次不要记录学习状态或记忆`：现有写入限制解析器阻止相应写入，自动提取也跳过。正常聊天原文与运行日志仍按现有系统保存；“不提取学习画像”并不等于“聊天消息不落盘”。本次是当前轮禁记，不是新增永久隐私开关。

## 10. 失败、原子性与当前限制

- evidence与学习状态在同一SQLite事务中提交，避免“状态写了、对应证据没写”的半成品；重复消息不新增重复状态。
- 自动提取失败会留下错误/警告，不把已经成功的回答改成业务失败。无效引用被拒绝；主题不明确可跳过。
- 只在成功完成、未重放、非只读解释恢复轮且 learn_memory 开启时做自动提取。失败/取消轮不保证自动提取；本轮没有历史聊天批量回填。
- 同项目不同会话共享学习记录，其他项目隔离。所谓“历史问题归纳”目前是逐轮积累记录，不是每次重读全部历史。
- 自动模型只收到最多40个最近主题；超出范围的同义归一可能不充分。显式查询可分页/record_search，自动路径尚无完整术语库。
- 主题锚点校验偏保守：没有明确主题、纯代词或完全不同别称时，可能放弃自动记录，交给对话确认。这比自动改错主题更容易修复。
- 来源引用可验证，语义判断仍可能错；用户可自然语言纠正。本轮没有专门的新网页管理面板、定时复习提醒、间隔复习算法或客观掌握百分比。
- 真实测试的工具往返仍偏多，原因包括较大的工具目录、历史上下文、查询回读和交付确认。以后可以单独优化调用开销，本轮不为了省调用改动主子架构。

## 11. 自己动手验证

在专门的测试项目中新开对话，依次说：

1. “Python闭包是什么，简短解释。”检查是否只有learning线索，不能说它是薄弱项。
2. “我分不清闭包捕获变量和复制变量的区别。”检查review及用户原话依据。
3. “闭包捕获变量这个点先别推荐复习，我还没理解，只是暂时没时间。”检查状态不变、偏好paused。
4. “根据记录推荐复习方向。”检查paused项不作为候选；没有其他证据时应如实说明。
5. “闭包捕获变量我已经理解了，请改一下。”检查新历史、自报证据、不是测验认证；原暂停偏好应保留，除非你同时要求恢复。
6. 新会话中说“那个我已经会了”，若对象不明应追问；随后明确主题再更新。
7. “这次不要记录，临时问一个问题。”区分学习记录未增与聊天仍有历史两件事。

只读查看数据库：

```sql
SELECT id, topic, topic_key, status, detail, created_at
FROM learning_records ORDER BY id;

SELECT id, message_id, topic_key, kind, quote,
       review_preference, record_id, receipt
FROM learning_observations ORDER BY id;
```

运行离线测试（项目根目录）：

```powershell
.venv-deepagents/Scripts/python.exe -m unittest learning_eval.tests.test_learning_observations -v
```

真实测试会调用已配置服务并计费，隔离目录自动创建：

```powershell
.venv-deepagents/Scripts/python.exe -m learning_eval.learning_observations_probe --live
```

## 12. 实测结果与原始记录

下文由本轮实际报告提取。数据库核验、模型回答人工检查、离线替身测试分别说明；失败尝试保留，不把成功一次说成100%正确率。

### 12.1 真实七场景闭环

模型：`deepseek-flash`。实际数据库：

```text
E:\LangChain\muelsyse-pet\learning_eval\reports\learning-observations-live\20261026-125406-f65265\workspace\users\14b2e141bf7cc394d669faf2\projects\0f4cad7e0f0b4ffd40c03ed9\learning.sqlite
```

| 场景 | 结果 | 模型调用 | Token | 耗时（秒） |
|---|---|---:|---:|---:|
| question | completed | 2 | 4240 | 4.813 |
| difficulty | completed | 2 | 4968 | 5.219 |
| correction | completed | 10 | 95577 | 30.609 |
| pause | completed | 9 | 101679 | 31.625 |
| resume_review | completed | 10 | 132016 | 29.031 |
| review | completed | 7 | 49188 | 23.0 |
| privacy | completed | 1 | 4529 | 2.532 |

合计41次模型调用，392197 Token。此处包括主模型、子模型和轮末联合提取，**不是7条消息只调用7次模型**。采集完整。对应生成的向量调用为0，本轮业务查询不需要embedding。

最终两个主题：

- `record_id=4`，Python中self.x实例属性与局部变量x的区别，`status=review`，`review_preference=enabled`。
- `record_id=3`，Python实例方法中self的含义，`status=understood`，`review_preference=paused`。

### 12.2 messages和真实工具调用示例

完整messages在对应运行目录的`model_messages.json`；真实调用事件与前后库快照在`report.json`，正式运行账本保存在该隔离工作区的requests目录。下面是实际发出的工具参数，不是预写脚本代模型调用：

#### correction

用户原话：self表示当前实例这件事我已经理解了，这个知识点不用再复习。注意：self.x和局部变量x的区别我仍没懂。请更新我的学习情况。

```json
[
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "topic": "self",
      "limit": 20
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "list",
      "latest_only": true,
      "limit": 50
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "self_report",
      "topic_key": "python实例方法中self的含义",
      "status": "understood",
      "quote": "self表示当前实例这件事我已经理解了，这个知识点不用再复习。",
      "detail": "用户自报已理解“self表示当前实例对象本身”，明确表示该知识点不用再复习；为依据用户原话的状态纠正，未经测试认证。"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "self_report",
      "topic_key": "python中self.x实例属性与局部变量x的区别",
      "status": "review",
      "quote": "self.x和局部变量x的区别我仍没懂。",
      "detail": "用户明确说明仍没懂self.x（实例属性）与局部变量x的区别，保留为薄弱点与待复习主题，需要进一步讲解与巩固。"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "preference",
      "topic_key": "python实例方法中self的含义",
      "review_preference": "paused",
      "quote": "这个知识点不用再复习",
      "detail": "用户明确要求“self表示当前实例”这个知识点不再复习，暂停该主题的复习提醒。"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "preference",
      "topic_key": "python中self.x实例属性与局部变量x的区别",
      "review_preference": "enabled",
      "quote": "self.x和局部变量x的区别我仍没懂",
      "detail": "用户仍需要复习该区别，保持该主题复习启用。"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "limit": 20,
      "topic": "self"
    }
  }
]
```

#### pause

用户原话：self.x和局部变量x的区别，我只是暂时不想复习，不是已经理解。请暂停这个知识点的复习推荐。

```json
[
  {
    "tool": "record_search",
    "arguments": {
      "resource_type": "learning_record",
      "query": "self.x 实例属性 局部变量 x 区别",
      "limit": 5
    }
  },
  {
    "tool": "record_search",
    "arguments": {
      "resource_type": "learning_record",
      "query": "Python 实例方法 self 的含义",
      "limit": 5
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "topic": "self.x",
      "limit": 10
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "list",
      "latest_only": true,
      "order": "desc",
      "limit": 20
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "preference",
      "topic_key": "python中self.x实例属性与局部变量x的区别",
      "quote": "self.x和局部变量x的区别，我只是暂时不想复习，不是已经理解。请暂停这个知识点的复习推荐。",
      "review_preference": "paused"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "limit": 10,
      "topic": "self.x"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "review",
      "limit": 10
    }
  }
]
```

#### resume_review

用户原话：请恢复self.x和局部变量x这个知识点的复习推荐，我还没搞明白它们的区别。

```json
[
  {
    "tool": "learning_records",
    "arguments": {
      "action": "read",
      "record_id": 4
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "topic": "self.x"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "observe",
      "observation_kind": "preference",
      "review_preference": "enabled",
      "topic_key": "python中self.x实例属性与局部变量x的区别",
      "quote": "请恢复self.x和局部变量x这个知识点的复习推荐，我还没搞明白它们的区别。"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "topic": "self.x"
    }
  }
]
```

#### review

用户原话：我想复习一下。请根据我的学习记录提供几个适合的方向并说明原因，先让我选，不要现在出题或制定计划。

```json
[
  {
    "tool": "learning_records",
    "arguments": {
      "action": "list",
      "limit": 100,
      "order": "desc"
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "review",
      "limit": 100
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "profile",
      "limit": 20
    }
  },
  {
    "tool": "learning_records",
    "arguments": {
      "action": "recommend",
      "limit": 20
    }
  }
]
```

### 12.3 人工复查发现的问题与修复

1. 第一轮真实测试：工具拿到topic_key却没收到重复的topic名称，被错误拒绝；模型多次尝试后触发预算停止。已修复为真实主题键足以定位，添加离线回归。原报告`20261026-125142-3b365c/report.json`保留。
2. 七场景测试的数据库断言通过，但人工看最终回答发现：模型把暂停的self含义列成了可选衔接内容。加强主子提示词，泛泛复习不能把paused列进备选。
3. 第一次追加测试：主Agent已追问对象，轮末提取却猜测最近待复习主题并写成understood。新增topic_quote程序校验；没有本轮明确术语不能自动改状态。错误报告`review-check-1ce24126/report.json`保留。
4. 修复后的追加测试结果如下。它复制七场景成功数据库，运行在新副本；没有人工补入正确答案。

| 追加场景 | 结果 | 模型调用 | Token | 耗时（秒） |
|---|---|---:|---:|---:|
| review | completed | 7 | 46805 | 19.218 |
| weak_question | completed | 2 | 4431 | 4.078 |
| ambiguous | completed | 6 | 30249 | 14.344 |

人工检查：最新复习回答排除了paused主题；它说明新增的“实例属性vs类属性”属于记录外延伸，不是捏造的既有薄弱点。普通self提问只新增observation_id=7，仍引用record_id=3，state_changed=false。模糊纠正列出3与4让用户选；没有任何学习状态变化，轮末返回空学习线索。

最新模糊纠正的原始回答：

我先查一下你的学习记录里有哪些待复习或待确认的知识点，确认你指的具体是哪一个，再改状态。

我查到了：你的学习记录里目前只有两条相关的知识点，而且都没有归属某个计划或阶段：

1. **#4「Python 中 self.x 实例属性与局部变量 x 的区别」**，当前状态是 **待复习（review）**，依据是你之前说的“self.x 和局部变量 x 的区别我仍没懂”。
2. **#3「Python 实例方法中 self 的含义」**，当前状态已经是 **已理解（understood）**，依据是你说过“self 表示当前实例这件事我已经理解了，这个知识点不用再复习”。

所以「之前那个知识点」有两种可能：如果指 **#4**，我可以直接帮你从“待复习”改成“已理解”；如果指 **#3**，它本来就是已理解，不会有实际变化。

你回我一个编号（#3 或 #4）就可以。确认后，我会按你原话把状态更新为“已理解”，其中会标明这是你自己说已经会了，不是测试认证的掌握；这不算新建任何东西。

回答仍有需要人工辨别的表达：最新profile返回2个当前主题，模型说“记录里只有两条”应理解为本次当前状态查询，并非历史原表只有2行。工具note已明确total_matches的口径。教学回答中的技术细节也不是本评测的全量评分对象。

### 12.4 不隐去失败调用的总账

- `20261026-125142-3b365c`：账本调用22次，已采集193885 Token，缺少完整用量的调用2次。
- `20261026-125406-f65265`：账本调用41次，已采集392197 Token，缺少完整用量的调用0次。
- `review-check-1ce24126`：账本调用17次，已采集108712 Token，缺少完整用量的调用0次。
- `review-check-56de8c7a`：账本调用15次，已采集81485 Token，缺少完整用量的调用0次。

四次实验合计账本调用95次、已采集Token 776279，其中2次缺少完整用量。因此总Token只能称“已采集”，不能冒称精确完整总费用；本次报告没有把未知费用当成0。服务商账单与缓存价格另行核算，本轮未新增计价配置。

### 12.5 离线验证与范围

- `learning_observations_tests.log`：64项通过，涵盖学习线索、历史SQL查询、record_search、旧记忆演示兼容。
- `learning_observations_final_tests.log`：39项通过，涵盖偏好补全和现有工具恢复策略。
- `learning_observations_source_tests.log`：27项通过，涵盖本轮新消息身份和旧任务边界。
- `learning_observations_grounding_tests.log`：21项通过，包含最终18项学习线索测试及3项旧记忆合同测试。各批次有重叠，不能直接相加当独立用例数。
- 真实模型使用正式run_turn入口、正式主子Agent和工具，没有替模型预填工具结果。测试关闭联网、视觉、会话摘要以聚焦本任务；不是网页点击测试，也没有真实模型测试新旧J的意图判断节点。续跑新消息绑定是离线验证。
- 真实测试只覆盖这些合成表达，不代表任意自然语言都能正确归类；没有做模型自动认知评测的准确率宣称。

## 13. 面试时可以这样讲

我们把学习掌握状态和复习意愿分开。主Agent负责理解当前需求和分工，learning子Agent查询、纠正、给复习候选；普通提问的学习线索用现有轮末记忆模型调用联合提取。程序校验原话引用与主题锚点，按消息和主题去重，把证据和状态事务性写入项目learning.sqlite。复习先查每个主题最新状态再筛待复习且未暂停，避免旧review复活。模型输出只有工具回执才能证明保存成功；用户自报理解也不会冒充测验认证。对象模糊时澄清，自动提取不得在旁路猜测更新。
