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

## 发布 VS Code 扩展

Marketplace 的 Fanby1 发布者使用 [Trusted Publishing](https://code.visualstudio.com/api/working-with-extensions/publishing-extension#_publish-with-github-actions-and-trusted-publishing)。GitHub 仓库所有者为 Fanby1，仓库为 interrupt-mcp，工作流文件名为 publish-vscode.yml，Environment 留空。只有发布任务声明 id-token: write，不使用 PAT。

1. 在 vscode/package.json 更新版本，补充 vscode/CHANGELOG.md，运行构建及三平台验收。发布文件必须与测试的 VSIX 一致。
2. 在 build 目录运行 `sha256sum interrupt-mcp-X.Y.Z.vsix > ../releases/vscode-X.Y.Z.sha256`，将版本和校验文件提交到 main。
3. 在 GitHub 创建标签为 vscode-vX.Y.Z 的正式 Release。先上传 VSIX，确认附件完整后再公开 Release。普通后端标签、草稿和预发布不触发市场发布。
4. [发布工作流](https://github.com/Fanby1/interrupt-mcp/actions/workflows/publish-vscode.yml) 检查标签属于 main 历史、版本与当前 main 匹配、包校验值和扩展身份正确，再使用 OIDC 发布。需要补发时从 main 手动运行，填写不带前缀的版本号。

发布工作流会代表发布者操作 Marketplace，请保护工作流文件与 main 写入权限。若返回 401，请先核对信任策略和发布者，勿将令牌贴入日志或 Issue。
