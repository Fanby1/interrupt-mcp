# Interrupt MCP

独立社区扩展，管理当前 VS Code 扩展宿主的 Codex 入口和 Interrupt V2 服务。未获 OpenAI 或 Microsoft 背书。预览版，不自动修改设置、不下载程序、不注册旧服务。

## 首次使用

1. 在本地和需要使用的远程宿主安装官方 Codex 扩展及本扩展。在命令面板选择 **Interrupt MCP: 检查环境与启动路径**。
2. 逐台选择 **准备当前宿主的启动器**。已安装 V2 时，两个命令 interrupt 和 interrupt-codex 需位于同一可信 PATH 目录。未安装 V2 时，Linux 或 macOS 可在已有 PATH 目录 ~/.local/bin 创建指向官方内置 Codex 的链接。Windows 需预装 V2。升级官方扩展后应重新准备。
3. 所有宿主就绪后，在一个窗口选择 **使用统一命令名**。此操作将应用级开发设置 chatgpt.cliExecutable 设为 interrupt-codex。它影响所有本地和远端窗口，未安装启动器的机器会启动失败。请勿将项目目录加入 PATH。
4. 使用状态栏的 **Interrupt** 查看服务和任务。启用 Full 会安装两个用户级服务。先完成 V2 的身份配置和隔离验证，关闭使用启动器的客户端。若 Codex 已经占用安装锁，请先恢复设置并关闭其他相关窗口，再操作服务。停用只执行排空流程，仍有工作时需等待并重试。

## 恢复及卸载

在最初修改设置的宿主执行 **恢复原来的 Codex 设置**。若备份丢失，请手动还原用户设置中的 chatgpt.cliExecutable。停用 Full 后，分别在各宿主运行 **移除本插件创建的原生链接**，最后卸载扩展。卸载本身不会还原设置、删除链接或停用服务。

已在 Linux 回环 Remote SSH 中验证原生链接与 Full 连接。未准备启动器时官方扩展不会自动回退。跨机器、Windows 和 macOS 尚待验收。使用 CLI 管理服务时沿用其默认状态目录或宿主的 INTERRUPT_V2_HOME。不会迁移旧会话或任务。
