# Interrupt MCP

让 Codex 在构建、测试或脚本完成时接着工作。

Let Codex resume work when a build, test run, or script finishes.

[中文指南](https://github.com/Fanby1/interrupt-mcp/blob/main/README.md) · [English guide](https://github.com/Fanby1/interrupt-mcp/blob/main/README.en.md) · [GitHub](https://github.com/Fanby1/interrupt-mcp)

## 中文

**Local** 适合在当前对话中等待任务结果，按需启动。**Full** 支持后台订阅，即使关闭编辑器，也能把事件送回原来的对话。

### 第一次使用

1. 在运行 Codex 的机器上安装 [Codex 扩展](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt) 和 Python 3.11+（含 venv）。
2. 点击状态栏的 **Interrupt**，选择 **安装或检查选定的 MCP 模式**。默认安装 Local，首次安装会从 PyPI 下载依赖。
3. 重载窗口，在 Codex 中试试下面的请求。

> 用 interrupt-local 启动 demo，参数为 {"receipt":"hello"}，请求 ID 用 demo-1。等待 demo.ready 事件，告诉我收到的 receipt 是什么。

收到 `hello` 后，就可以[接入自己的脚本](https://github.com/Fanby1/interrupt-mcp/blob/main/docs/v2-local.md)了。状态栏菜单还可以查看 Full 服务和后台任务。

## English

Use **Local** to wait for a task in the current conversation. It starts on demand. Choose **Full** to subscribe to events in the background and deliver them to the original conversation even when the editor is closed.

### Run your first task

1. Install the [Codex extension](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt) and Python 3.11+ with venv on the machine that runs Codex.
2. Click **Interrupt** in the status bar and select **安装或检查选定的 MCP 模式** (install or check the selected mode). Local is the default. The first installation downloads dependencies from PyPI.
3. Reload the window and try this prompt in Codex.

> Use interrupt-local to start the demo job with params {"receipt":"hello"} and request ID demo-1. Wait for the demo.ready event and tell me the value of receipt.

A reply of `hello` confirms the round trip. You can also use the status bar menu to check Full services and background jobs.

## 设置 · Settings

| 选项 · Option | 默认值 · Default | 用途 · Purpose |
| --- | --- | --- |
| `interruptMcp.installMode` | `local` | 选择轻量版或完整版 · Choose local or full |
| `interruptMcp.autoInstall` | `false` | 自动安装所选模式 · Install the selected mode automatically |
| `interruptMcp.autoReload` | `false` | 安装后重载整个窗口 · Reload the window after installation |
| `interruptMcp.pythonPath` | `""` | 指定 Python 路径 · Set an absolute Python path |

本机与 SSH 主机可分别设置。Full 使用独立的 Codex 配置。统一启动器影响所有窗口，启用前请先在每台主机上准备好 `interrupt-codex`。

Configure each SSH host separately in Remote Settings. Full uses a separate Codex profile. The shared launcher setting applies to all windows, so prepare `interrupt-codex` on each host before enabling it.

[配置与恢复 · Setup and recovery](https://github.com/Fanby1/interrupt-mcp/blob/main/docs/vscode.md) · [反馈 · Issues](https://github.com/Fanby1/interrupt-mcp/issues)
