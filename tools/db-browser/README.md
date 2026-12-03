# DB Browser for SQLite 便携工具

版本固定为 3.13.1 Windows x64，来源为官方发布：
https://github.com/sqlitebrowser/sqlitebrowser/releases/tag/v3.13.1

运行 `powershell -ExecutionPolicy Bypass -File tools/db-browser/install.ps1` 安装到本目录 bin/。
安装脚本核对官方发布中的 SHA256（如有），并保存下载地址和本地校验值到 installed.json。
二进制不进入 Git；制作演示包时可包含完整 bin/，保留原包的许可证和第三方许可文件。
程序独立运行，不修改系统文件关联。项目优先寻找本目录的 DB Browser for SQLite.exe。

双击来源入口生成带表名、精确列筛选和只读设置的 `.sqbpro` 查看配置，通过 `-R <配置文件>` 打开对应记录。SQL 页同时保留程序生成的 SELECT，方便查看定位依据。
SQLite 数据库使用只读方式，演示包的业务数据应选用沙箱样例。

上游命令行文档：https://github.com/sqlitebrowser/sqlitebrowser/wiki/Command-Line-Interface
许可与源码：https://github.com/sqlitebrowser/sqlitebrowser/tree/v3.13.1
