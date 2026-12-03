# 本地Git管理与复现

本项目使用本地Git仓库，默认分支main。提交作者只配置在当前仓库。Git保存源码版本，不会因为commit自动上传，也不能代替硬盘外备份。

## 首次基线包含什么

纳入源码、网页、配置模板、固定依赖声明、评测案例/种子/评分代码、文档、小型素材清单和来源说明。排除`.env`及其他本地密钥、虚拟环境、数据库、data、lab-data、lab-learning、评测运行报告和下载的大型媒体。

源码快照不等于完整运行环境或真实业务数据备份。`requirements*.txt`固定了直接依赖；传递依赖、Python小版本、操作系统和模型服务端仍可能改变结果。历史报告与数据在本机保留，没有为建立Git删除它们。

## 日常保存一次修改

先查看，再选择具体文件暂存，最后提交：

```powershell
git status --short
git diff
git add agent_core/context_assembly.py
git diff --cached --stat
git diff --cached
git commit -m "Improve context selection for historical practice review"
```

`git add`把选择的内容放入暂存区，`commit`把暂存区保存成版本。提交前运行与本次修改相符的验证，不需要每次无差别重跑所有真实付费评测。不要把存在其他未核对改动的目录直接全部加入后盲目提交。

```powershell
git log --oneline -5
git show --stat HEAD
git show HEAD:agent_core/context_assembly.py
```

以上命令只查看历史。初学阶段先学查看与保存，不需要使用会覆盖工作文件的回退命令。

## 将评测报告与代码版本关联

每次正式对比前记录：

```powershell
git rev-parse HEAD
git status --porcelain
Get-FileHash requirements-deepagents.txt -Algorithm SHA256
Get-FileHash learning_eval/cases/agent-benchmark-v1.json -Algorithm SHA256
```

报告应记录完整commit SHA、工作区是否有未提交改动、实际案例/评分版本及文件哈希、模型返回名、温度/预算等非密钥配置、运行命令与用量。工作区有改动时，仅记录HEAD不足以唯一代表被测代码，需要保存相应diff或先提交。

这次建立了Git和手动记录流程，没有修改评测运行器自动写入Git元数据；已有历史报告也没有被追溯标成当前commit。默认报告仍被忽略，以免把真实输入、绝对路径或运行数据误纳入仓库。需要公开样例时，另行准备脱敏的小型报告，并标明对应代码和案例版本。

## 换电脑最小启动

Windows项目根目录：

```powershell
py -3.11 -m venv .venv-deepagents
.\.venv-deepagents\Scripts\python.exe -m pip install -r requirements-deepagents.txt
.\.venv-deepagents\Scripts\python.exe -m playwright install chromium
.\.venv-deepagents\Scripts\python.exe -B -X utf8 web_main.py --demo
```

demo使用临时数据与离线runner，不要求真实模型密钥，也不证明模型能力。它仍需安装Python依赖；完整桌宠媒体按assets/README.md另行恢复。正式使用前，将.env.example复制为.env并填写自己的配置，再按README启动。不要覆盖现有.env。

## 验证忽略与暂存范围

```powershell
git check-ignore -v .env lab-data/learning.sqlite learning_eval/reports/example.json
git ls-files .env data lab-data lab-learning learning_eval/reports
git remote -v
```

第二条应没有输出。Git忽略规则不会自动停止追踪已经提交的文件，所以每次都应核对实际暂存清单。当前没有设置远程仓库；以后连接远程、分享或推送时再单独检查待公开内容。
