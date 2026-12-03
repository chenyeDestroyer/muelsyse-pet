# 本地媒体素材与源码分开管理

Git保留动画/语音的小型manifest及SOURCE.md；下载的PNG帧、WebM和语音文件由.gitignore排除。初始化仓库没有删除或移动现有素材，当前电脑仍使用原文件。

换电脑时，仅克隆源码不会带回完整桌宠动画和角色语音。请另行备份并恢复以下目录到相同相对位置：

- `assets/operators/<素材包>/frames/`：PNG动画帧。
- `assets/operators/<素材包>/webm/`：兼容视频。
- `assets/voices/<角色>/<语音包>/`：语音文件及与之匹配的清单。

来源见各包SOURCE.md。动画包可通过应用原有素材管理界面重新获取；重新下载生成的素材可能与本机已有版本不同。恢复完全相同的效果应使用独立媒体备份，并保留匹配的manifest。

现有语音下载工具必须显式提供`--download`才联网。例如，在项目根目录执行：

```powershell
.\.venv-deepagents\Scripts\python.exe tools/download_prts_voices.py --download --operator 缪尔赛思
```

此命令会访问第三方来源并生成本地素材。本次Git初始化没有执行下载。素材的版权和使用条件以各来源及权利方为准。

仓库自带 `default-pet.svg` 通用静态桌宠。未恢复外部立绘、且未配置自定义素材时，默认入口使用它；无需先下载完整角色动画即可启动。
