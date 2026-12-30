# Interrupt MCP

让 Codex 启动本地任务、等待事件，并在任务完成后继续处理结果。使用 VS Code 扩展管理每台电脑或 SSH 主机上的安装。

[安装包与版本记录](https://github.com/Fanby1/interrupt-mcp/releases/tag/vscode-v0.3.1) · [VS Code 设置](vscode/README.md) · [验证记录](docs/v2-validation.md) · [MIT 许可](LICENSE)

## 从 Local 开始

1. 在运行 Codex 的机器上安装官方 Codex 扩展和 Python 3.11+（含 venv）。
2. 下载 VSIX，在 VS Code 命令面板运行 **Extensions: Install from VSIX**。Remote SSH 用户请确认两个扩展都装在目标主机。
3. 运行 **Interrupt MCP: 安装或检查选定的 MCP 模式**。首次安装需联网从 PyPI 下载依赖。保存工作后重载窗口。
4. 在 Codex 里试试下面的请求。内置 demo 不需要自定义任务脚本。

> 请用 interrupt-local 的 run_start 启动 demo，params 传 {"receipt":"hello"}，request_id 用 demo-1。用返回的 channel_id 调用 event_wait，等待 demo.ready，再告诉我收到的 receipt。

默认不自动安装、不重载窗口。希望在某台机器上自动安装时，在该机器的用户或远程设置中添加以下内容。

```json
{
  "interruptMcp.autoInstall": true,
  "interruptMcp.installMode": "local",
  "interruptMcp.autoReload": false
}
```

## 选择模式

| | [Local 轻量版](docs/v2-local.md) | [Full 完整版](docs/v2-full.md) |
| --- | --- | --- |
| 适用场景 | 在当前会话等待构建、测试等结果 | 客户端断开后仍需后台投递 |
| 运行方式 | stdio，零常驻服务 | Session 和 Delivery 两个用户服务 |
| MCP 工具 | 5 个 | 8 个，增加一次性订阅、查询和取消 |
| 配置 | 注册 interrupt-local，保留官方 CLI | 独立会话、身份配置及共享入口 |

Full 处于预览阶段。启用前请阅读[接入与回退说明](docs/v2-full.md)。统一入口使用应用级开发设置，影响所有窗口。先为每个扩展宿主准备启动器。仅安装 Local 无需修改此项。V2 仅开放通知，不自动改写 Goal。

## 支持范围

Linux x64、macOS ARM64、Windows x64 已验证 VS Code 扩展激活、Local 自动注册和两种模式的工具枚举。Linux 另测了窗口重载、回环 SSH 和原线程接回。其他系统的 Full 图形审批与跨主机 SSH 仍待验证。

[真实编辑器测试](https://github.com/Fanby1/interrupt-mcp/actions/runs/52712148415) · [安装与服务测试](https://github.com/Fanby1/interrupt-mcp/actions/runs/52712148367)

## 升级与开发

- 正在使用 V1 的用户请保留[原 Linux 安装](docs/v1-linux.md)。安装扩展不会迁移历史会话、待处理事件或回执。正式切换须先排空并复查。
- [架构设计](docs/v2-architecture.md) · [开发和测试](CONTRIBUTING.md) · [扩展更新记录](vscode/CHANGELOG.md)
- 本项目为独立社区项目，与 OpenAI 和 Microsoft 无隶属关系。报告问题时请移除令牌、私密路径和会话内容。
