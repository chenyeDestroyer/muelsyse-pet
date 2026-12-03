# 接入DeepSeek视觉：先证明看到图片，再核对公式

日期：2026-10-23。承接长PDF课程，记录真实模型验证。本课是新的实验，不改写上一课“当时尚未配置视觉”的历史结论。

## 学习目标

学会区分“接口接通”“真的读取了图片”“输出格式正确”“公式内容正确”四件事；理解同一服务的地址和密钥如何复用，以及失败尝试的Token为什么不能当零。

## 先用生活例子理解

上课时请同学看黑板抄公式，至少要确认三件事：他看得见黑板、能把答案交回来、抄写没有出错。

API返回200只说明电话打通，不能证明同学看到了黑板。返回一份漂亮LaTeX，也可能抄错一个下标。我们先在图片里放入随机数字，文字提示不告诉模型数字是什么；它识别出来，才说明图片链路确实起作用。然后再测试教材。

## 修改前后

修改前：VISION_MODEL为空。普通聊天配置已经是DeepSeek官方deepseek-flash，但公式工具为避免误用文本模型，要求显式选定视觉型号，因此返回未配置。

修改后：在项目现有设置中只保存VISION_MODEL=deepseek-flash；视觉地址和密钥仍为空，运行时沿用已有OPENAI_BASE_URL与OPENAI_API_KEY。没有另买模型，也没有复制密钥到测试代码或课程。

根据当日[DeepSeek官方视觉说明](https://api-docs.deepseek.com/guides/vision/)，deepseek-flash支持OpenAI兼容image_url图片输入，与本项目既有适配器一致。这条结论来自当日文档及真实调用，不是根据品牌名称猜测。

## 实验过程与实际结果

第一步，单独生成合成图片：一个包含8位随机数字的等式。数字只在图片中，不进入模型文字提示。真实模型正确转写，1次调用802Token，usage完整。这证明本次图像内容进入了模型。

第二步，在用户明确同意后，将教材中的三处裁剪发送给DeepSeek官方api.deepseek.com：物理页20的上/下极限，物理页100的求和式与矩阵。没有发送整本PDF。真实教材图片、转写和账本保存到data/pdf_diagnostics，不放进learning_eval。

第一次实验并不全部成功：普通客户端每次请求25秒；DeepSeek默认开启思考。求和式有返回，其余两处在约25秒超时。账本保留4次调用，其中2次没有收到服务商usage，因此用量不完整。不能删掉失败行，也不能将它们标为0Token。

第三步，只对“官方DeepSeek Flash公式转写”设置专用调用参数：

```python
{
    'timeout': 90,
    'max_tokens': 2048,
    'response_format': {'type': 'json_object'},
    'extra_body': {'thinking': {'type': 'disabled'}}
}
```

这项工作是忠实抄写图片，先用非思考模式验证传输与转写。关闭思考改善了本次延迟，不证明它提高了数学准确率。90秒是请求上限，不是要求每次等90秒。普通主Agent聊天的参数不随之改变。

调整后的真实结果：

| 项目 | 结果 |
| --- | --- |
| 合成校验图 | 随机数字识别通过 |
| 求和式 | 返回草稿，约1.984秒 |
| 极限式 | 返回草稿，约2.782秒 |
| 矩阵 | 返回草稿，约2.844秒 |
| 再读同一求和裁剪 | 约0.219秒，缓存命中，新增模型调用0 |
| 本轮模型调用 | 4次：校验图1次+教材3次 |
| 输入/输出/合计Token | 2015 / 725 / 2740 |
| 总实验时间 | 17.266秒，包含本地准备和客户端加载 |

一次API成功与一次公式正确，必须分开记录。

## 人工核对发现的错误

- 求和式：模型补出了图中没有清晰显示的上下限，虽在uncertain_symbols中提出疑点，仍不能把草稿当作确定的公式。
- 极限式：中文及上/下极限的大体结构对应；字号很小的下标仍有疑点，没有做逐字符准确率认定。
- 矩阵：整体布局能转写，但说明中的求和下标m被识别成j。模型列出其他不确定项，也没有自动发现这处错误。

这说明“让模型列出疑点”有帮助，但**空疑点列表也不能证明准确，有疑点列表也不代表列全了错误**。目前保留verified=false、原图来源、latex_draft和uncertain_symbols，不自动覆盖知识库正文是必要的。

真实模型验证已完成；全书公式准确率评测、人工审核写回知识库尚未实现。只有3处样本，不能据此给出准确率百分比或宣布全书可全自动转换。

## 执行与数据流

```text
用户设置 VISION_MODEL=deepseek-flash
  → document_formula_read(method='vision')
  → 校验原件SHA256、物理页和裁剪范围
  → 从原PDF渲染一处PNG
  → 将PNG编码为base64，放入image_url
  → 官方DeepSeek专用非思考JSON参数
  → UsageCallback记录真实调用/usage/失败
  → 校验JSON字段
  → 保存未核对草稿缓存
  → 返回原图位置、草稿和疑点
```

PDF原件和知识库正文没有被视觉草稿替换。后续同样的原件、裁剪、型号、地址及调用配置可复用缓存。此次把配置纳入缓存签名并升级为vision-transcription-v2，避免直接拿旧配置草稿冒充新实验。

## 修改文件与职责

以下源码位于E:\LangChain\muelsyse-pet：

| 文件 | 本轮职责 |
| --- | --- |
| companion_harness/formula_tools.py | 新增vision_call_options；只识别官方域名api.deepseek.com和deepseek-flash，设置专用公式参数；配置参与缓存签名 |
| 项目现有设置文件（由SettingsStore保存） | 只增加/更新VISION_MODEL，不打印或迁移已有密钥 |
| learning_eval/vision_probe.py（新增） | 可重复的真实图片探针；先随机图验证，再教材测试，失败也保存；--real显式启用真实计费 |
| learning_eval/tests/test_vision_probe.py（新增） | 模拟错误校验图、失败记录、专用参数不泄漏到其他服务商；不调用真实网络 |
| learning_eval/tests/test_long_pdf.py | 隔离“缺视觉配置”测试，使真实本机设置不会覆盖测试的空环境并误发网络请求 |
| learning_eval/docs/LONG_PDF_IMPLEMENTATION_PLAN.md | 更新真实视觉验证结果和限制 |
| learning_eval/docs/DEEPSEEK_VISION_LESSON.md | 本课项目副本；另按约定同步到Obsidian |
| learning_eval/reports/deepseek_vision_verification.json | 保存统计、估算、人工核对结论和私有工件引用，不含教材正文或密钥 |

域名判断使用URL解析后的hostname，而不是“字符串中含有deepseek”。例如api.deepseek.com.example.org不属于官方域名，不应自动发送DeepSeek专用参数。其他视觉服务继续使用通用调用方式。

## Token与费用：成功一轮和累计尝试不同

成功的第二轮2740Token是完整用量。按当日官方高峰单价快照估算约0.0014745美元；这只是Token价格计算，不是充值余额变动或发票金额。

整个实验过程共9次真实请求，已知用量5855Token，包含单独校验图、首次失败实验及修改后重试。首次两次超时没有返回Token，累计费用仍为未知，不能把2740Token说成所有尝试的总用量，也不能把约0.0015美元说成累计全部费用。

价格参考[DeepSeek官方价格页](https://api-docs.deepseek.com/quick_start/pricing/)。本次采用每百万输入0.3美元、缓存输入0.006美元、输出1.2美元的高峰价作估算；实际账单以服务商为准，价格会变化。

## 验证与自己动手

本轮27项长PDF和视觉探针回归通过，全部使用合成数据/模拟模型；上面的9次真实调用是另外进行的真实验证，不能混在一起。

1. 重启正在运行的项目进程，以加载本轮公式工具代码。设置中的视觉模型已保存为deepseek-flash，地址和密钥沿用原配置。
2. 在原网页项目读取你已导入的PDF，要求只辨认某处公式，给原图来源并保留疑点。资料编号必须来自原项目真实目录，不直接套用诊断项目的编号。
3. 再读同一处，观察cache_reused及本轮调用数。命中本地草稿缓存，不是服务商的输入Token缓存；两者是不同概念。
4. 看一个上下标，人工比较原图和LaTeX。故意寻找模型没有主动指出的错误，理解为什么不能只问模型“你确定吗”。
5. 在运行记录查formula_vision，核对成功与失败行、unknown用量。服务商没返回统计时不能靠估算冒充实测。

无需真实密钥的回归命令：

```powershell
cd E:\LangChain\muelsyse-pet
$env:PYTHONIOENCODING='utf-8'
.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_long_pdf learning_eval.tests.test_vision_probe -v
```

测试代码里包含真实API密钥会造成泄露；测试依赖当前本机配置，也可能让原本免费的回归意外调用云端。因此模拟测试明确隔离设置加载，真实探针必须传--real。

## 当前限制和下一步建议

已实现：真实DeepSeek图片接入、三处教材裁剪试验、专用转写参数、缓存、完整/未知用量记录、失败回执和人工核对结论。

未实现：全书公式逐式转写、准确率基准、自动纠错、人工审核界面、审核后版本化写回知识库。建议后续先建立少量人工标注公式集，再比较提示词、思考模式、不同模型和裁剪质量；不要因为接口成功就立刻批量识别整本书。
