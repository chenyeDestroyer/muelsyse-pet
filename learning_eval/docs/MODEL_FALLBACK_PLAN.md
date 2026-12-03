# MiniMax备用模型实施计划

用户已要求接入MiniMax，沿用刚才确认的“主模型服务故障时切换备用，保留已执行工具”方案。

**目标：** 在现有ChatOpenAI入口增加一次备用切换，不改任务库、图恢复协议或业务工具。

**实现：** ChatOpenAI子类在公开invoke/stream调用边界处理服务异常，保留两次真实调用各自的用量回调。MiniMax独立密钥/地址/模型；保留工具调用和reasoning_content，不展示思考字段。相同请求内切换后复用备用，下一请求重新尝试主模型。已输出片段的流不切换，防止拼接两份回答。

- [x] 先写隔离HTTP故障测试：正常主模型、服务故障、非服务错误、备用也失败、取消、流式中断、工具协议、用量、容量。
- [x] 新增 `agent_core/model_fallback.py`，维持ChatOpenAI类型、bind_tools、model_copy和现有共享预算。
- [x] `agent_core/agents.py`最小接入；视觉模型保持原配置。
- [x] `settings_store.py`和`.env.example`增加独立备用设置；真实密钥仅在被Git忽略的本地`.env`。
- [x] 中文事件显示一次切换，技术记录只含模型名、异常类型/状态码，绝不记录异常正文或密钥。
- [x] 真实工具保存后主模型故障的沙箱回归，验证实际笔记只有一份；补已有流式、预算、恢复回归。
- [x] 使用最小非业务提示验证MiniMax连通性和工具调用，报告区分真实API与故障注入。
- [x] 新增lesson 143，重查编号后同步Obsidian并验证哈希。

只处理Timeout/连接失败/408/429/5xx等服务错误；参数、鉴权、取消、预算、业务写入错误不触发切换。不是无限重试，也不是自动恢复整个J任务。

实际结果：最终94项通过（本批17个方法），2次真实MiniMax请求通过工具调用/流式探针。没有全量重跑。详情见reports/model-fallback-verification.json。lesson 143已同步Obsidian，SHA256与项目副本一致。
