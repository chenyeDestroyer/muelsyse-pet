# Muelsyse Pet · 学习陪伴 Agent

一个面向长期学习任务的本地桌面应用：主 Agent 协调专业子 Agent，结合资料知识库、学习计划、练习批改、分层记忆与可追溯运行记录。支持中文交互，当前以 Windows 源码运行方式交付。

## 快速体验：无需 API Key、无需 Docker

先安装 **Python 3.11（64 位，含 Python Launcher）** 和 **PowerShell 7**。下载并解压本仓库，在项目目录运行：

```powershell
.\setup.cmd -Demo
```

脚本会建立 `.venv-deepagents`、按已验证的 Windows 依赖锁定清单安装依赖，打开独立聊天应用。演示使用临时 SQLite 和固定回答，不发送模型请求，不读取你的正式学习数据。首次安装需要联网下载依赖，后续双击 `start_demo.cmd` 即可。

**演示是界面与流程体验，不代表真实 AI 能力。** 这不是免安装 exe；首次安装依赖可能耗时较长。Python 安装后可用 `py -3.11 --version` 检查。PowerShell 7 用 `pwsh --version` 检查。

## 正式使用：接入自己的模型

另外安装并启动 **Docker Desktop（Linux containers）**，然后运行：

```powershell
.\setup.cmd
```

初始化会复用已有 Python 环境，创建 `.env`（已有文件不会覆盖），生成本地随机数据库密码，启动 MySQL 8.4 并初始化图检查点。现有数据卷不会被删除。

编辑 `.env` 中的三项：

```dotenv
OPENAI_BASE_URL=https://你的服务商地址/v1
OPENAI_API_KEY=你自己的密钥
OPENAI_MODEL=服务商支持工具调用的模型名
```

然后双击 `start_companion.cmd`。同时打开独立应用和桌宠；重新启动会尝试唤醒已有窗口。未下载角色素材时，默认使用仓库内的通用 SVG 桌宠；可在设置中配置自己的角色与素材。

已安装依赖时可用 `pwsh -File .\setup.ps1 -SkipInstall` 只初始化数据库和配置。关闭应用从桌宠右键菜单退出。启动日志保存在 `data/logs/desktop-startup.log`。

## 能做什么

- 主 Agent 安排子任务、前置依赖和工具权限，专业 Agent 执行研究、学习与练习任务。
- PDF、Office 和文本资料解析，保存原件、页码和来源；资料入库后可进行关键词与可选向量检索、重排序。
- 学习计划的信息补全、草案确认、阶段管理，以及练习、作答、批改和记录关联。
- 事件上下文与分层长期记忆；运行记录、暂停恢复、写入回执与模型用量账本。
- 独立 Qt WebEngine 应用，通过本机鉴权 WebSocket / JSON-RPC 与后端通信。
- Harbor 配对评测：单/多 Agent、工具披露、记忆压缩与恢复案例。评测入口见 [评测指南](learning_eval/PAIRED_HARBOR.md)。

这些是已实现的工程能力，不保证每次模型判断、教学内容和公式识别都正确。自动 PDF/公式转写仍需按用途人工核验。

## 可选服务与素材

最小对话只需要兼容工具调用的聊天模型。Embedding、Reranker、视觉、搜索、语音均单独配置，参见 `.env.example` 和应用设置。未配置 Embedding 时保留基础关键词检索。复杂 PDF 的视觉转写需要支持图片输入的模型，不能仅凭服务商名称判断多模态能力。

本地公式 OCR 模型权重不随源码分发，需要时显式安装：

```powershell
.\.venv-deepagents\Scripts\python.exe -m companion_harness.pdf_formula --install-models
```

角色动画与语音媒体不随仓库打包，来源和恢复方式见 [素材说明](assets/README.md)。Playwright 浏览器仅浏览器验收需要，日常 Qt 应用无需单独安装 Chromium：

```powershell
.\.venv-deepagents\Scripts\python.exe -m playwright install chromium
```

## 项目结构

| 位置 | 职责 |
| --- | --- |
| `main.py`、`web_main.py`、`ui/`、`web/` | 桌宠、独立应用与界面 |
| `web_api/`、`app_runtime.py` | 本机通信、会话与共享运行时 |
| `companion_harness/request_pipeline.py` | 一轮用户请求的装配与处理 |
| `agent_core/` | 主管协调、专业 Agent、工具、任务依赖与恢复 |
| `companion_harness/` | 资料、知识库、记忆、存储与运行工作台 |
| `skills/` | 渐进加载的学习任务能力说明 |
| `tools/mysql/`、`compose.mysql.yaml` | 本地数据库初始化与表结构 |
| `learning_eval/` | 案例、评分器、测试与 Harbor 配置 |
| `data/`、`.secrets/`、`.env` | 本地生成的私有数据和配置，不进 Git |

正式数据存储默认 MySQL；附件、笔记和轨迹等文件仍保存在本地。演示与部分隔离测试使用 SQLite。源码仓库没有用户原始教材、聊天记录和个人数据库。

## 开发与验证

```powershell
# 不启动 Docker、不调用模型：预览一条评测安排
.\learning_eval\bench.cmd compare --case S03 --plan

# 检查已安装依赖
.\.venv-deepagents\Scripts\python.exe -m pip check

# 离线 RPC 验收（部分测试需要先安装 Playwright Chromium）
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_rpc_transport
```

正式 Harbor 评测需要 Docker、uv、模型和 LangSmith 配置，会产生模型费用；完整比较前需完成相同代码与模型的预算校准。模型调用与外部网络服务不可完全离线复现，结果以实际报告为准。

## 数据安全与常见问题

- 不提交 `.env`、`.secrets/`、`data/`、数据库、上传资料、运行报告和虚拟环境，见 [安全说明](SECURITY.md)。分发快照通过 `tools/prepare_release.py` 生成，并独立初始化 Git，不携带本机旧提交历史。
- `py -3.11` 找不到：安装 Python 3.11 和 Launcher 后重新打开终端。
- `pwsh` 找不到：安装 PowerShell 7；不是旧 Windows PowerShell 的 `powershell` 命令。
- 数据库启动失败：确认 Docker Desktop 正在运行，3306 未被占用；运行 `docker compose -f compose.mysql.yaml ps` 查看状态。不要删除已有密码和数据卷来尝试修复。
- 无角色动画：默认通用静态桌宠可以使用，完整动画需另行下载或恢复。
- 模型报错：检查自己的服务地址、密钥、余额以及该型号是否支持工具调用；不要把密钥或完整真实日志发到公开 Issue。

项目角色和第三方素材的权利归相应权利方；不要把未包含的第三方素材误认为本项目授权分发内容。
