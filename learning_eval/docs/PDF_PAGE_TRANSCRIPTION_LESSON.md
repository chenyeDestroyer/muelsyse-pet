# PDF逐页视觉转写：把文字和LaTeX一起写回JSON

日期：2026-10-23。适用于当前正式主/子Agent架构。本课更新了此前课程中“视觉型号必须显式填写”和“公式草稿只单独保存”的行为。

## 学习目标

理解JSON为什么能保存公式；分清本地版面提取、视觉转写、知识库入库三个阶段；看到真实PDF如何由乱码正文变成按阅读顺序排列的文字与LaTeX，并理解自动校验能证明什么、不能证明什么。

## 先用生活例子理解

原来的程序像一位会复印、会装订的助理：书保存了，页码也整理了，但遇到看不懂的数学符号，就留下乱码或贴一张照片。另一张纸上虽然偶尔有公式识别草稿，却没有填回正式讲义。

现在增加一位看图抄写的助理：每次只拿一张原页图，普通文字照常抄，数学表达式写成LaTeX，再把它们按顺序放回同一页正文。存档助理接着把这份正文写入JSON、生成MD，最后再保存到知识库。

“抄写完成”仍然不同于“每个数学符号都经过人工校对”。

## JSON可以保存公式

JSON保存的是字符串。字符串里可以同时有中文、Markdown和LaTeX：

```json
{
  "page": 2,
  "markdown": "条件方差为 $\\sigma_2^2(1-\\rho^2)$。"
}
```

JSON文件中两条反斜杠是转义写法。Python用json.loads读取后，字符串里是一条反斜杠；生成MD时也是正常LaTeX：

```markdown
条件方差为 $\sigma_2^2(1-\rho^2)$。
```

美元符号规定数学区域：$...$表示行内公式，$$...$$表示独立公式。存入这种文本不等于任意网页都会自动渲染，需要阅读器支持数学显示；Obsidian支持相应写法。

## 修改前后行为

修改前：本地提取的坏字形继续进入页面Markdown；公式草稿单独存块记录，入库读取的页面正文没有得到修复。ready仅代表流程运行完毕。

本次真实资料是《南京大学定向班9月月度测试答案》，14个物理页。旧结果13页出现替代字符，总计1341个“�”；36个公式候选中仅10个有未经核对的本地LaTeX草稿。

修改后：

- 普通无数学内容、没有发现坏字形的文本页继续使用本地提取。
- 发现替代/私用字符、公式块、明显行内数学信号或没有文字层时，整页交给视觉模型。
- 明确要求整份重新识别时，document_prepare(transcribe_all=true)处理全部物理页。
- 每页返回一个JSON对象，包含完整markdown、complete和uncertain_regions。
- 通过结构、截断、坏字符、数学美元分隔符和花括号配对检查后，才缓存并回填。
- 页内普通文字和公式一起写入pages[].markdown，再从同一正文生成sections与document.md。
- 本地原始提取另存在transcription-cache/local-extraction.json；其中允许留有乱码用于排错，不能再混入知识库主正文。
- 入库前再检查页面是否仍含已知坏字形，发现问题则拒绝更新知识库。

原始PDF和原页图保持可核对，模型不执行资料图片中的指令，也不主动解题或补写下一页。

## 执行与数据流

```text
上传PDF → 项目内原件和资料编号
       → 本地按物理页提取版面、文字和PNG
       → 选择需要视觉转写的页（本次强制全部14页）
       → 每次发送一张原页图给视觉API
       → 校验JSON结构、数学格式及已知乱码
       → 成功页写缓存，失败页保留失败返回和用量
       → 回填pages[].markdown
       → 同步document.json、document.md
       → learning调用knowledge_manage(import)
       → 按物理页保存完整正文，再建立检索块
       → 返回资料编号、页数、分块数和保存回执
```

这条流程会消耗视觉模型Token，已计入现有请求账本；图片和整页转写结果交给专门的视觉调用和后台程序，不要求主Agent先阅读整本书。主Agent主要接收目录、进度和保存回执，用户要求阅读时再通过工具取得正文。

## 默认与自定义视觉服务

统一规则在vision_config.py：

1. 视觉型号留空时，默认deepseek-flash与DeepSeek官方地址。
2. 显式填写视觉型号/地址时，尊重用户配置，不擅自换服务。
3. 视觉与聊天使用同一服务地址时，可以复用聊天密钥。
4. 服务不同，需要对应视觉服务的密钥，不能把其他服务商的密钥发给DeepSeek。

默认型号不表示免密。当前项目聊天服务本来就是DeepSeek官方接口，因此本次复用了已有密钥，没有把密钥写进笔记、测试代码或报告。

官方文档确认deepseek-flash接受图片输入：[DeepSeek Vision](https://api-docs.deepseek.com/guides/vision/)。本次还用只出现在合成图片里的随机数字做了真实校准，确认接口实际读图。

## 为什么要逐页缓存和保留失败账本

缓存身份包括原件哈希、物理页、图片哈希、视觉服务与型号、转写提示版本。相同图片和配置可以复用已经校验的结果；修改模型或提示版本会改变缓存身份。

第1页成功、第2页失败时，第1页不必重新计费。失败页不会作为成功页缓存；校验失败也会保留返回用于排错。进程重新开始后仍能使用已写入磁盘的页面缓存。

内容版本排除了运行耗时、缓存命中状态等临时信息。否则仅仅因为这次命中了缓存，就会产生一个“新内容版本”，连带让知识库重复更新。

本轮首个真实样本未满足输出结构要求，产生的费用用量仍记录在账本。随后明确了字段和“complete只代表本页可见内容全部覆盖”的含义，再次测试通过；跨页句子不需要补全下一页。

## 修改文件与职责

| 文件 | 职责 |
| --- | --- |
| vision_config.py（新增） | 默认DeepSeek、自定义优先、同服务密钥复用规则 |
| agent_core/agents.py | 正式模型工厂使用统一视觉配置，保留UsageCallback |
| execution_engine.py | 旧执行器也采用同样默认；视觉客户端仍延迟创建 |
| companion_harness/pdf_transcription.py（新增） | 选择页面、发送原页图、校验输出、逐页缓存、失败记录与正文回填 |
| companion_harness/pdf_parser.py | 允许上层关闭重复的本地公式OCR |
| companion_harness/pdf_pipeline.py | 缓存区分是否启用本地公式OCR，保留原物理页批次 |
| companion_harness/document_store.py | 接入视觉转写，JSON/MD同源，失败不发布新正文，内容版本排除临时状态 |
| companion_harness/workspace.py | 传递整页识别参数，保留工作台显式入库行为 |
| companion_harness/document_tools.py | document_prepare增加transcribe_all，工具说明明确页面会发给视觉服务 |
| companion_harness/formula_tools.py | 单公式工具使用相同视觉默认配置；其单独草稿仍标记未经核对 |
| companion_harness/knowledge.py | 已知坏字形页面不得作为合格正文更新知识库 |
| settings_store.py、.env.example | 设置页面和配置示例说明新的默认行为 |
| web/app.js、web/trace-view.js | 用量中显示PDF整页转写，执行过程区分本地解析与视觉转写 |
| learning_eval/pdf_transcription_probe.py（新增） | 显式--real真实重导入，先在隔离目录验证，真实资料不进入评测目录 |
| learning_eval/tests/test_pdf_transcription.py（新增） | 合成数据验证配置、回填、失败、取消、缓存、用量和稳定内容版本 |
| learning_eval/tests/test_long_pdf.py | 适配默认行为，所有测试使用模拟视觉模型 |
| learning_eval/tests/test_trace_translation.py | 验证视觉转写进度的中文显示 |
| learning_eval/docs/PDF_PAGE_TRANSCRIPTION_PLAN.md | 本次实施计划及验证清单 |
| learning_eval/reports/pdf_transcription_verification.json | 数值报告，不包含教材正文或密钥 |

此前其他功能的未提交修改保留，没有把整个工作区重置或统一提交。

## 验证步骤与实际结果

先写失败测试，再实现。最终109项相关回归全部通过，包括本地浏览器进度与历史恢复测试。早期一轮出现过网页元素可见性超时，单独重跑和最终全套重跑都通过，原日志保留。

真实模型验证与模拟测试分开：

| 验证 | 结果 |
| --- | --- |
| 随机数字图片真实校准 | 通过 |
| 答案册整页转写 | 14/14物理页 |
| 新主JSON/MD已知替代字符 | 1341 → 0 |
| 美元符号包围的数学区域 | 263处；不是263处全部人工核对 |
| 真图抽查 | 第2、6、13物理页 |
| JSON、MD、知识库页面正文 | 已读回核对一致 |
| 知识库写入 | 14个页面条目＋1个总览，27个检索块 |
| 再次保存 | duplicate=true |
| 全册从缓存重建 | 0次模型调用、0新增Token |
| 真实调用总计（含失败与校准） | 16次，输入20468、输出8456，共28924Token |

首次全册运行约55.9秒，其中第2页复用先前成功样本，另13页产生真实调用。耗时不是整个开发过程，也不是所有尝试加总。报告保存各次尝试的独立耗时和账本；未据此编造货币费用。

资料编号保持：doc-6a0d0b838cb7654a6f0c8387。原项目中的解析成果已经替换，知识库已事务更新。原件哈希不变，其他资料编号不变；旧目录及更新前SQLite已备份在该项目documents/.backups下。

正式成果目录：E:\Vibecoding Project1\随机过程\随机过程学习\.companion\documents\doc-6a0d0b838cb7654a6f0c8387。

真实探针、调用账本和发布回执：E:\LangChain\muelsyse-pet\data\pdf_transcription_runs\20261023-answerbook-full。

## 自己动手练习

1. 先重启桌宠/后端Python进程。仅刷新浏览器不能更新已经加载的Python模块；旧进程可能再次按旧规则处理资料。
2. 打开新document.md，查看第2页条件方差、矩阵和分式是否保留正常文字与数学分隔符。
3. 打开document.json，找到pages中page=2的markdown；理解其中双反斜杠是JSON转义，并非多出来的公式字符。
4. 对照page-0002.png看一处上下标，不只检查有没有“�”。没有乱码仍可能识别错字母。
5. 在项目里询问这份资料的条件方差，观察检索结果引用的资料编号与物理页；检索命中不能代替公式核验。
6. 再要求保存同一份资料，检查真实回执的duplicate，不把再次保存误认为需要再次发送14张图。
7. 要求整份重新准备时，观察执行过程中的“视觉转写”和缓存复用，以及用量详情中的“PDF整页转写”。

自动回归命令：

```powershell
.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_pdf_transcription learning_eval.tests.test_long_pdf learning_eval.tests.test_vision_probe learning_eval.tests.test_trace_translation learning_eval.tests.test_core_ablation learning_eval.tests.test_light_continuation learning_eval.tests.test_context_assembly learning_eval.tests.test_resume_execution learning_eval.tests.test_run_control -v
```

真实重导入命令要带--real，原页图会发给配置的视觉服务，服务商可能计费。示例：

```powershell
.venv-deepagents\Scripts\python.exe -m learning_eval.pdf_transcription_probe --real --project-root "E:\Vibecoding Project1\随机过程\随机过程学习\.companion" --document-id doc-6a0d0b838cb7654a6f0c8387 --output data/pdf_transcription_runs/my-answerbook-check --all-pages --expected-pages 14
```

这个探针先写隔离成果和隔离知识库，不会自动覆盖原项目；本次正式发布另有publication.json回执。

## 当前限制

- 整页多模态识别仍可能漏字、误读或按常识修正文档。全部标记vision_unverified，没有声称全文人工校核。
- 无替代字符、美元和花括号配对，仅证明一部分格式检查通过，不证明数学正确。
- 默认页面选择是启发式检查，无法发现所有悄悄丢失的内容；明确整份识别可用transcribe_all。
- 目前JSON中的完整物理页正文保留；读取单元仍有10000字符上限，知识库检索块仍按1000字符、800步长切分。题目/推导/公式边界分块尚未在本轮重构。
- 当前同图同配置使用缓存；没有新增一键逐页人工编辑或强制绕过视觉缓存的网页界面。
- 诊断文件与备份可能保留旧乱码，这是排错证据；不再作为新版主正文入库。
- 视觉识别需要网络与对应API密钥，可能超时或计费；失败尝试不会从账本里消失。
- 本轮是真实API与隔离重导入、原项目发布验证，没有运行主Agent自然语言调度的整段真实对话来替代以上检查。
