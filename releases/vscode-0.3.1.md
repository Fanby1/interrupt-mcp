## Interrupt MCP for VS Code · 0.3.1

在 VS Code 中管理 Codex 的本地任务和后台事件。发布者为 **Fanby1**，扩展 ID 为 `Fanby1.interrupt-mcp`。本次版本号仅用于 VS Code 扩展，V2 Python 包仍为 2.0.0a2。

### 安装

1. 下载下方的 `interrupt-mcp-0.3.1.vsix`。准备官方 Codex 扩展和 Python 3.11+。
2. 在 VS Code 命令面板运行 **Extensions: Install from VSIX**，选择安装包。
3. 运行 **Interrupt MCP: 安装或检查选定的 MCP 模式**。默认 Local 不需要常驻服务。首次安装需联网下载依赖。

### 版本说明

- 修正 Windows 和 macOS 的官方 Codex 可执行文件路径。
- 支持按宿主选择 Local 或 Full，自动安装和自动重载默认关闭。
- Full 使用独立会话和两个用户级服务。更改统一启动入口前请为所有远程主机准备启动器。
- 不迁移旧任务和会话，不会自动替换 V1。

[配置说明](https://github.com/Fanby1/interrupt-mcp/blob/vscode-v0.3.1/vscode/README.md) · [三平台验证](https://github.com/Fanby1/interrupt-mcp/blob/vscode-v0.3.1/docs/v2-validation.md)
