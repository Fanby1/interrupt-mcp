# 开发与测试

使用独立的 Python 3.11+ 虚拟环境及 Node.js 24。不要复用运行 V1 的虚拟环境。以下命令在仓库根目录执行。

```sh
python -m pip install .
python -m unittest discover -s tests
node --test vscode/test.js
```

设置 LAB_INTERRUPT 和 LAB_CODEX 为隔离环境的管理程序与原生 Codex 的绝对路径可启用集成测试。使用独立 HOME、CODEX_HOME 和 INTERRUPT_V2_HOME，避免触及在用的订阅和登录信息。

在 PATH 中提供 @vscode/vsce 3.9.2，执行 `bash vscode/package.sh` 生成 build 下的 VSIX。Windows 使用 Git Bash。分发包包含本项目和 pip 的 wheel。安装后的依赖由 pip 从 PyPI 获取。请勿提交生成产物或私有配置。

- src/interrupt_v2 提供 Python 服务、MCP 工具和 CLI。
- vscode 包含 VS Code 管理扩展及独立安装器。
- tests 和 experiments 分别存放单元测试和隔离实验。具体环境见[验证记录](docs/v2-validation.md)。
- 根目录旧版脚本和 systemd 目录仍由 V1 用户使用。

提交改动时请说明涉及的平台、复现步骤和测试结果。不要上传真实账号信息、模型凭据或原始会话日志。
