# Interrupt MCP

让 Codex 启动任务、等待事件、读取结果。点击状态栏 **Interrupt**，即可检查当前宿主、安装 MCP、查看后台任务和管理 Full 服务。

**快速开始**  安装官方 Codex 扩展和 Python 3.11+ 后，在命令面板运行 **Interrupt MCP: 安装或检查选定的 MCP 模式**。默认使用 Local，无需改动官方启动器。首次安装需联网获取依赖，完成后请重载窗口。在 Codex 中试试下面的请求。

> 使用 interrupt-local 的 run_start 启动 demo，params 为 {"receipt":"hello"}，request_id 为 demo-1。使用 event_wait 等待 demo.ready，再告诉我收到的 receipt。

[项目主页](https://github.com/Fanby1/interrupt-mcp) · [配置与恢复](https://github.com/Fanby1/interrupt-mcp/blob/main/docs/v2-full.md) · [报告问题](https://github.com/Fanby1/interrupt-mcp/issues)

本扩展由社区独立开发，未获 OpenAI 或 Microsoft 背书。默认不自动安装，不修改 Codex 配置。

## 按宿主选择安装模式

在目标宿主安装本扩展和官方 Codex，准备 Python 3.11+（含 venv）。在 VS Code 用户设置中开启以下选项。Remote SSH 请在对应主机的远程设置中单独开启，不能由项目设置启用。

```json
{
  "interruptMcp.autoInstall": true,
  "interruptMcp.installMode": "local",
  "interruptMcp.autoReload": false
}
```

扩展在受信任工作区激活或配置变更时检查安装。也可运行“Interrupt MCP: 安装或检查选定的 MCP 模式”进行一次性安装。若找不到解释器，用 interruptMcp.pythonPath 指定可信 Python 的绝对路径。

默认关闭自动安装和自动重载。installMode 默认 local。更改模式只决定下次安装目标，启用自动安装后会立即检查，不卸载旧版本、不迁移线程、不自动停止 Full。若需要从 Full 返回原生 Local，请先排空停用并恢复原设置。

autoReload 开启后，安装或入口变更成功时，前台窗口将提示并倒计时 5 秒，可取消。重载会重新初始化整个窗口，包括远程连接和其他扩展，可能打断模型会话。存在未保存文件或笔记本、调试、VS Code 任务或已检测到的终端命令时改为手动提示。无法检测全部后台任务。已就绪时不重载。

### 轻量版 local

VSIX 内含本项目 wheel 和 pip。首次安装从 PyPI 获取二进制依赖，环境位于 ~/.interrupt-mcp/vscode-local/venv。扩展使用官方内置 Codex 的 mcp add 将 interrupt-local 注册到当前用户的 Codex 配置（遵循 CODEX_HOME），同一配置的其他客户端也能看到它。遇到同名或禁用的条目时保留原配置。已安装的环境不会自动升级。请在任务结束后重新加载 Codex。

仅用 Local 时无需更改 chatgpt.cliExecutable。此项不安装 PATH 启动器，不启用 Full，也不修复已选用统一命令名但缺少启动器的远端。关闭开关不会删除已注册的 MCP。需移除时先关闭开关，核对 codex mcp get interrupt-local 指向本插件的环境，再运行 codex mcp remove interrupt-local。保留本地任务数据。

### 完整版 full

将 installMode 设为 full。首次安装会创建 ~/.interrupt-mcp/vscode-full/venv，并在当前 V2 状态目录登记原生 CLI，注册并启动 Session 和 Delivery 用户服务。Full 使用隔离 Codex 配置，不复制登录凭据。未登录时需单独完成身份配置。若已有冲突入口或服务则保留原状。主动停用后不会因重载再次启动。

Unix 宿主若 PATH 包含可信的 ~/.local/bin 且命令空闲，安装器在其中创建 interrupt-codex 链接。否则请将上面环境的 bin（Windows 为 Scripts）目录加入宿主 PATH。Full 创建的链接与“准备当前宿主”创建的原生链接不同，卸载时请先停用、恢复设置，检查链接目标后再移除。

## 可选的统一命令名和 Full 服务

1. 在本地和需要使用的远程宿主安装官方 Codex 扩展及本扩展。在命令面板选择 **Interrupt MCP: 检查环境与启动路径**。
2. 逐台选择 **准备当前宿主的启动器**。已安装 V2 时，两个命令 interrupt 和 interrupt-codex 需位于同一可信 PATH 目录。未安装 V2 时，Linux 或 macOS 可在已有 PATH 目录 ~/.local/bin 创建指向官方内置 Codex 的链接。Windows 需预装 V2。升级官方扩展后应重新准备。
3. 所有宿主就绪后，在一个窗口选择 **使用统一命令名**。此操作将应用级开发设置 chatgpt.cliExecutable 设为 interrupt-codex。它影响所有本地和远端窗口，未安装启动器的机器会启动失败。请勿将项目目录加入 PATH。
4. 使用状态栏的 **Interrupt** 查看服务和任务。启用 Full 会安装两个用户级服务。先完成 V2 的身份配置和隔离验证，关闭使用启动器的客户端。若 Codex 已经占用安装锁，请先恢复设置并关闭其他相关窗口，再操作服务。停用只执行排空流程，仍有工作时需等待并重试。

## 恢复及卸载

在最初修改设置的宿主执行 **恢复原来的 Codex 设置**。若备份丢失，请手动还原用户设置中的 chatgpt.cliExecutable。停用 Full 后，分别在各宿主运行 **移除本插件创建的原生链接**，最后卸载扩展。卸载本身不会还原设置、删除链接或停用服务。

已在 Linux 回环 Remote SSH 中验证原生链接与 Full 连接。未准备启动器时官方扩展不会自动回退。三平台已通过 VS Code 激活与 Local 自动注册测试。跨机器 SSH 及 Windows、macOS 的 Full 图形审批尚待验收。使用 CLI 管理服务时沿用其默认状态目录或宿主的 INTERRUPT_V2_HOME。不会迁移旧会话或任务。
