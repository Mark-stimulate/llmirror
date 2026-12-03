# llmirror 构建说明

运行项目：Windows 双击根目录 start.bat；Linux 使用 bash start.sh。

重新构建 Windows 程序，需要 Windows x64 和 Python 3.12：

```text
python -m venv .buildenv
.buildenv\Scripts\python.exe -m pip install -r tools\requirements-build.txt
.buildenv\Scripts\python.exe tools\build_windows.py
```

生成文件为 dist/llmirror.exe。退出正在运行的词镜后，用它和新版 start.bat 更新安装目录，保留原数据目录和 server.json。程序优先使用根目录 static 文件，缺失时使用打包的静态资源。双击可执行文件可直接打开托盘；备份和重置密码仍可在终端用 start.bat 调用。

Linux 不需要构建 exe，使用运行源码即可。构建目录、虚拟环境、缓存和个人数据无需分发。
