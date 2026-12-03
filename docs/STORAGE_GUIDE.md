# 存储地图：统一入口、公共正文与原件共享

状态：第一批统一路径及保存入口；第二批让新正式消息以公共聊天库为正文主源；第三批让新上传原件共享物理内容，并提供先备份的历史迁移和选择性恢复。设计盘点见 `DATA_ARCHITECTURE_SIMPLIFICATION.md`；执行计划与测试在 `learning_eval/`。真实数据执行结果单独记录，不能从“已有命令”推断“已经迁移”。

## 先看两个入口

- **地址簿**：`companion_harness/project_storage.py` 中的 `SessionPaths`、`ProjectPaths`，以及 `harness_directory()`、`request_directory()`、`graph_database()`。
- **会话登记窗口**：`conversation_service.py` 中的 `SessionConversation` 与 `AgentConversation`。

调用者决定要保存什么；会话入口协调角色、去重、交付关联、旧历史和摘要桥接；原仓库继续负责SQL、身份限制和事务。没有第三套消息库，也没有新增同步数据库。

## 数据与负责人

| 数据 | 保留的落点 | 维护者 |
| --- | --- | --- |
| 会话/项目目录、显示消息 | `data/sessions.sqlite` 或 `PET_SESSIONS_DB` | SessionConversation → SessionRepository |
| 可恢复任务 | 同名 `.jobs.sqlite` | JobStore，命名由 SessionPaths 决定 |
| 子Agent图检查点 | 同名 `.jobs.graphs.sqlite` | DurableContext → 框架检查点，命名由 graph_database 决定 |
| 正式公共正文及交付结果 | `sessions.sqlite` 的消息表及 `public_message_bindings` | SessionRepository / PublicTranscript；正文和结果同事务 |
| Agent消息索引、旧正文、练习、计划 | 项目内部 `learning.sqlite` | ConversationStore；新消息仅存正文引用，业务仓库管理各自表 |
| 用户分层记忆 | Harness用户目录下 `memory.sqlite` | MemoryStore |
| 笔记 | 项目资料目录 `notes/` 下Markdown | NotesRepository及可恢复笔记提交协议 |
| 上传原件/导出 | 项目资料目录 `assets/` / `outputs/` | BlobStore登记原件；导出模块管理派生输出 |
| 原件内容对象和路径登记 | `assets/.objects/<SHA256>`；现有learning.sqlite中的两张resource表 | BlobStore；角色资料复用角色knowledge.sqlite |
| 解析PDF | 项目内部 `documents/` | DocumentStore |
| 知识索引 | 项目内部 `knowledge/` | KnowledgeStore |
| 运行事件/用量/结果 | 项目内部 `requests/<request_id>/` | TaskManager / UsageLedger / account_request |

“项目内部目录”和“项目资料目录”在默认布局中相同；用户指定项目位置时，前者为 `.companion/`，后者为用户可见的项目根目录。

## 默认项目与自定义项目

默认：`data/harness/users/<用户哈希>/projects/<项目哈希>/`，内部库、资料目录位于这个项目目录中。

自定义：

```text
用户选择的项目目录/
├─ notes/
├─ assets/
├─ outputs/
└─ .companion/
   ├─ project.json
   ├─ learning.sqlite
   ├─ knowledge/
   ├─ documents/
   └─ requests/
```

ProjectPaths继续核对数据库登记、项目身份标记、当前用户/项目和实际目录。路径对象本身不创建目录；旧ProjectWorkspace构造器仍会初始化业务库与目录，不能把“无副作用的路径解析”理解成所有仓库构造器都已经改成只读。

## 保存流程

```text
网页/桌宠/侧栏 → SessionConversation → 公共聊天消息表（唯一新正文）
正式Agent → ConversationStore → PublicTranscript → 同一消息表与结果绑定
                     └→ 项目消息索引（seq、message_id、回复关系、source_json）
```

SessionConversation负责用户消息、同一交付重入去重、系统消息、本轮回答的usage/stages关联、旧摘要投影。AgentConversation负责消息登记、关联回答和历史登记。workspace_for将正式ConversationStore绑定到PublicTranscript；直接构造ProjectWorkspace的独立沙箱维持自有完整消息库。

主聊天和侧栏终态均按本轮user_position核对已交付正文。公共提交后出现异常或failed结果时复用已有正文，单独保留系统错误提示，防止额外追加中断副本；真正的正文冲突标记delivery_conflict。日志异常不能把失败状态提升为completed。

`public_message_bindings` 的11列为 user_id、thread_id、message_id、kind、session_id、position、role、in_reply_to、speaker_id、result_json、text_sha256。result_json不再复制顶层answer；结果读取接口从对应公共消息补回answer。项目表新增source_json，含源库路径、主/侧栏类型、会话、位置、SHA256。旧行source_json为空时继续读取content。

主要保存入口已经接入AppRuntime、正式Harness、自然续聊、公共单/多Agent生命周期、请求计费、旧执行器回答及侧栏。底层仓库接口保留，测试播种、兼容导入和专用业务仓库可以继续使用低层API；本批没有要求所有测试夹具必须经过产品入口。

## 明确保留的兼容性

- 库名、既有列和消息位置保留；仅新增绑定表和引用列，不更换 `ui-<position>` 身份，不重写旧角色标记。
- 正式回答正文与结构化结果改在公共库同一事务保存；独立沙箱仍在项目库同事务保存。
- 项目索引和公共库不是跨库原子事务。公共提交完成而索引失败时，结果仍可读取；按稳定编号补齐索引，不重复生成回答。
- 历史登记可重复执行，新导入只登记引用。旧项目正文只有经第三批显式迁移且逐字核验后才清空为引用；不能核对的保留。“两个不同问题得到相同回答”仍保存为两轮。
- 新旧保存路径都能使用现有底层读取接口，兼容旧课和旧脚本。
- 原 `harness_root()`、`workspace.identity()`、`append_assistant_once()` 仍可调用。
- 项目账本仍保留消息顺序与业务关联，但新正式消息content为空，完整原文通过引用回查。直接SQL查询content不能当作公共聊天读取接口，应使用read_message/context/reply_for。
- 回查同时核对用户、thread、角色及SHA256；源库缺失或原文变更明确报错。旧save_transcript不能改写已绑定原文。

启动应用不会自动批量迁移旧行。请求result.json、图检查点、任务恢复及审计仍可能包含回答快照；这些保留恢复和追溯职责。摘要投影和usage/stages展示兼容层保留。

引用目前包含绝对源库路径。完整备份需同时包含公共聊天库与项目目录；运行中SQLite使用backup API或停机后备份，不能只复制主文件漏掉WAL。第三批可根据可信会话目录、用户/项目/会话及正文指纹重新登记旧引用；找不到对应原文时保留旧数据并报告，不会用空字符串冒充原文。

## 第三批：资料原件、迁移与恢复

上传的逻辑记录、权限回执和文件名仍分别保留。例如同一PDF上传两次，两个上传引用仍有效；两个assets路径、documents/source.pdf及解析缓存source.pdf指向同一个assets/.objects/<SHA256>内容对象。硬链接是多个普通文件名共享同一物理文件，不是符号链接；因此旧下载、解析子进程及文档编号保持兼容。

resource_objects有4列：store_id、sha256、size、object_path；resource_aliases有4列：store_id、alias_path、sha256、storage_mode。store_id限定对象目录；路径以所属存储根目录为基准。项目原件登记复用项目learning.sqlite，角色资料复用角色knowledge/knowledge.sqlite，不另建一套独立资源数据库。不跨项目/角色共享内容或授权。

原件按不可变内容管理。应用安装/修复别名使用临时文件与原子替换，不能原地截断共享原件。直接使用外部编辑器原地写入硬链接会改变所有别名；后续指纹校验会拒绝继续沿用。文件系统不支持硬链接时降级为复制，报告实际占用，不能保证在所有磁盘上都节省空间。Markdown解析结果、页图、OCR/转录缓存、笔记、知识索引、练习与批改不属于本批原件去重对象。

维护命令在项目根目录执行，使用项目解释器：

```powershell
# 只读业务数据；写出不含聊天正文的计划。更换为新的目录名，避免覆盖。
.\.venv-deepagents\Scripts\python.exe -m companion_harness.storage_admin inspect --output data/storage-migrations/example/plan.json
# 备份含WAL的数据库快照及每个SHA一份原件，再逐项迁移；中断后原命令可续跑。
.\.venv-deepagents\Scripts\python.exe -m companion_harness.storage_admin migrate --plan data/storage-migrations/example/plan.json --output data/storage-migrations/example/backup
# 检查冲突后只恢复本批消息行/原件别名，不拿旧库覆盖后来数据。
.\.venv-deepagents\Scripts\python.exe -m companion_harness.storage_admin restore --manifest data/storage-migrations/example/backup/manifest.json
```

inspect默认沿用.env中的PET_USER_ID、PET_SESSIONS_DB、PET_HARNESS_DIR；可用--user-id、--sessions-db、--harness-root显式指定。迁移不是模型工具。业务计划/备份放data/storage-migrations，不能把真实聊天备份写入learning_eval。

迁移先持有与JobStore相同的用户执行锁；有任务正在执行时拒绝。初次执行重新核对元数据原件、消息候选和计划指纹；只对ui-位置、用户原文、唯一助手候选、会话归属及全文SHA均匹配的旧行登记引用。seq、message_id、speaker_id、回复关系不重排。旧result中的answer与公共原文一致且其他字段能无损迁移时才移除旧结果副本；冲突结果保留并计数。

恢复前同时核对旧行前像、当前引用、原件及公共结果的新变化；变更冲突拒绝覆盖。清单在写恢复数据前变为restoring；恢复中断继续执行restore，不能再误报迁移完成。恢复保留新增的公共绑定、内容对象和审计记录，不会自动删除可能已被新数据引用的对象，也不精确撤销所有schema升级。数据库腾出的页面可以被以后复用，本批不执行VACUUM，所以不能把正文逻辑去重称为SQLite文件立即缩小。

活动原件节省与备份占用分开计算。备份是完整恢复保障，迁移后短期总占用可能增加。未知孤儿文件、无法确认归属的旧thread、未登记旧根目录不会猜测删除；旧启动迁移器保留的全局旧资料仍可继续核查。

## 自己观察路径（不请求模型）

在项目解释器中：

```python
from companion_harness.project_storage import ProjectPaths, SessionPaths
from pathlib import Path

app = SessionPaths.configured(Path.cwd())
print(app.sessions, app.jobs, app.graphs, sep='\n')
paths = ProjectPaths.for_project(Path.cwd()/'data'/'harness', 'local-user', 'example-project')
print(paths.learning, paths.notes, paths.assets, paths.memory, sep='\n')
```

`example-project`只是观察名称，不代表已有项目编号；这段解析不会创建它，也不会把教学Obsidian目录作为应用默认保存位置。

## 第一批历史验证

新增存储合同12项通过；现有5个登记项目与3种全局数据库路径合计8项只读对照通过。最终完整离线回归378项，375通过、1跳过、2个本机HTTP连接错误，详见 `learning_eval/reports/storage-phase1-regression-final.log`。

鉴权连接错误在修改前源码快照中也已复现；分块请求连接错误仍需单独排查。完整回归不是全绿，不能只报告通过数。详细行为、复现证据与限制见lesson 138。

## 第二批验证

新增21项存储合同与既有交付/停止测试合计55项通过（真实SQLite、固定模型执行链、并发幂等、提交故障、两次作答批改、侧栏、附件、会话归属和异常交付）。完整回归结果见 `learning_eval/reports/storage-phase2-verification.json` 与第二批课程；这是离线工程验证，不是新的真实模型能力评测。

最终完整离线回归399项：398通过、1跳过、0失败、0错误，耗时302.974秒；日志 `learning_eval/reports/storage-phase2-regression-reviewed.log`。此前HTTP偶发断连本次未复现，不宣称该问题已被本批修复。

## 第三批实际执行与验证

2026-10-24已在备份保护下迁移当前登记范围：88条旧消息（46用户/42助手）、18份完整结果；11条原件路径保留，共享4份物理内容。活动原件从35,766,110降至12,611,253字节，减少约22.1 MiB；备份载荷另占约16.2 MiB。89张应保持不变的业务表内容指纹一致；7份现库与7份备份完整性均通过。迁移后待迁移消息、待重定位引用、重复原件组和跳过项均为0。

实际计划和备份位于`data/storage-migrations/20261024-phase3/`；恢复清单为其`backup/manifest.json`。真实幂等重跑未新增消息、未更改7份数据库备份或迁移统计。没有对真实数据反向恢复；恢复只在沙箱验证。

第三批29项合同全通过。完整离线回归428项：425通过、1跳过、2项HTTP连接错误，耗时407.921秒。单独复核及第三批修改前源文件快照均复现同类WinError 10053/10054；本批未修复该网页请求拒绝边界，不能称完整回归全绿。详细证据在`learning_eval/reports/storage-phase3-verification.json`；真实状态核验见`storage-phase3-real-verification.json`。这属于工程和真实文件/数据库验证，没有新增真实模型评测。
