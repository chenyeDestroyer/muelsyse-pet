# 分页视觉转写与公式正文回填实施计划

> 按用户2026-10-23明确要求在本会话实施；不另派Agent、不提交当前混合工作区。评测代码与报告在learning_eval，真实资料输出在data或原项目。每次修改配套一份Obsidian课程。

**目标：** 普通文字与美元符号包围的LaTeX按原页阅读顺序写入同一份页面Markdown，JSON与MD使用同一正文；未填写视觉型号时默认DeepSeek官方deepseek-flash，明确填写的视觉服务优先。

**已确定设计：** 本地保留原件、版面和原页图；对乱码、公式或无文字层页面进行整页视觉转写，本次14页强制全页测试。通过JSON结构、结束状态、乱码、数学分隔符检查后才缓存并发布。原始提取记录另存诊断文件，不能将其乱码混回主正文。逐页缓存支持失败后复用；模型调用经现有UsageCallback记账。

**方案取舍：** 不采用仅修几个数学字符（无法恢复已丢字形），不采用仅另存公式草稿（无法进入后续入库正文）；选择分页整体转写以保留文字与公式次序。识别成功仍标记未经人工逐式核对。

## 文件与职责

- vision_config.py：解析默认/自定义视觉型号、地址、密钥，不把其他服务商密钥发送到DeepSeek。
- agent_core/agents.py、execution_engine.py、companion_harness/formula_tools.py：复用同一视觉配置，保留现有调用账本；旧执行器仍延迟创建视觉客户端。
- companion_harness/pdf_transcription.py：页面选择、图片请求、输出校验、逐页缓存、正文回填、原始提取隔离。
- companion_harness/pdf_parser.py、pdf_pipeline.py：支持由上层跳过重复的本地公式OCR，保持物理页缓存。
- companion_harness/document_store.py、workspace.py、document_tools.py：解析后转写并同步JSON/MD，缓存身份包含视觉配置；显式全页重建入口。
- companion_harness/knowledge.py：已知乱码不作为合格正文入库；保留按物理页保存，字符分块策略本轮不改。
- settings_store.py、.env.example：说明视觉设置留空时的真实默认行为。
- learning_eval/tests/test_pdf_transcription.py：合成图片与模拟模型测试，不联网、不包含用户资料。
- learning_eval/pdf_transcription_probe.py：显式--real的真实重导入探针，输出必须在评测目录外；逐页持久化调用用量。

## 执行顺序与验证

- [x] 写配置优先级、中文/LaTeX JSON回填、质量拒绝、缓存复用、失败重试与用量测试，先确认旧实现失败。
- [x] 实现视觉配置和分页转写；输出校验拒绝缺失字段、截断、替代字符和未配对数学分隔符。
- [x] 接入DocumentStore：从页面Markdown派生sections和document.md；本地旧文本只留在local-extraction.json。
- [x] 知识库写入前检查已知坏字符，失败时旧库事务不变。
- [x] 运行分页/续聊/文档工具相关回归，静态编译及diff检查（最终109项通过）。
- [x] 真图校准确认接口实际读图，再对原件14页重新解析和逐页转写；抽查第2、6、13页。
- [x] 原项目旧成果备份后替换同一资料编号的解析成果，事务更新知识库；读回检查页数、LaTeX、乱码、版本、幂等。
- [x] 新增并校验Obsidian lesson 135，明确真实与模拟验证、抽查范围、识别剩余不确定性、费用及耗时记录。

## 结果判定

JSON可正常解码，页面编号1～14完整；主页面正文无U+FFFD/私用字形；正文包含数学分隔符；JSON页面正文与MD及知识库页正文一致；没有声称自动转写等于数学正确性证明。真实调用失败仍保留账本，未通过校验不覆盖原成果。
