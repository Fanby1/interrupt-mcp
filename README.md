# Interrupt MCP

中文 · [English](README.en.md)　|　[VS Code 市场](https://marketplace.visualstudio.com/items?itemName=Fanby1.interrupt-mcp) · [下载 VSIX](https://github.com/Fanby1/interrupt-mcp/releases/tag/vscode-v0.3.2)

让 Codex 在任务完成时接着工作。比如，你可以让它启动一轮测试，等到测试脚本发出事件后，再分析失败用例。用 Full 模式时，即使关掉编辑器，后台服务也能把结果送回原来的对话。

## 试跑一个任务

1. 在运行 Codex 的机器上准备 Python 3.11+（含 venv），安装 [Codex](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt) 和 [Interrupt MCP](https://marketplace.visualstudio.com/items?itemName=Fanby1.interrupt-mcp) 两个 VS Code 扩展。
2. 点击状态栏的 **Interrupt**，选择 **安装或检查选定的 MCP 模式**。默认安装 Local，首次运行会从 PyPI 下载依赖。
3. 重载窗口，把下面这句话发给 Codex。

> 用 interrupt-local 启动内置的 demo 任务，参数为 {"receipt":"hello"}，请求 ID 用 demo-1。等待 demo.ready 事件，告诉我收到的 receipt 是什么。

如果 Codex 返回 `hello`，就说明它已经成功启动任务并读到了事件。接下来可以[接入自己的脚本](docs/v2-local.md#配置自己的任务)。

## 选哪种模式？

| | [Local 轻量版](docs/v2-local.md) | [Full 完整版](docs/v2-full.md) |
| --- | --- | --- |
| 适合 | 在当前对话里等待任务结果 | 关闭编辑器后继续接收事件 |
| 运行方式 | 按需启动，零常驻服务 | 两个用户级服务管理会话和投递 |
| MCP 工具 | 5 个，支持启动、查询、停止和事件收发 | 8 个，增加一次性订阅、查询和取消 |

可以为本机和每台 SSH 主机分别选择模式。Full 使用独立的 Codex 配置。[查看设置、启用和恢复方法](docs/vscode.md)。

## 文档与开发

- [架构](docs/v2-architecture.md) · [测试记录](docs/v2-validation.md) · [贡献指南](CONTRIBUTING.md) · [MIT 许可](LICENSE)
- [扩展更新记录](vscode/CHANGELOG.md) · [问题反馈](https://github.com/Fanby1/interrupt-mcp/issues)
- 从 V1 升级时，请先[排空旧任务并核对切换计划](docs/v2-full.md)。[V1 Linux 指南](docs/v1-linux.md)保留了原有安装和使用方法。
