# Interrupt MCP

[中文](README.md) · English　|　[VS Code Marketplace](https://marketplace.visualstudio.com/items?itemName=Fanby1.interrupt-mcp) · [Download VSIX](https://github.com/Fanby1/interrupt-mcp/releases/tag/vscode-v0.3.2)

Let Codex pick up where it left off when a task finishes. For example, ask it to run your test suite, wait for an event from the test script, and investigate the failures. In Full mode, the background services can deliver the result to the original conversation even after you close the editor.

## Try a task

1. On the machine that runs Codex, install Python 3.11+ with venv and the [Codex](https://marketplace.visualstudio.com/items?itemName=openai.chatgpt) and [Interrupt MCP](https://marketplace.visualstudio.com/items?itemName=Fanby1.interrupt-mcp) extensions for VS Code.
2. Click **Interrupt** in the status bar. Select **安装或检查选定的 MCP 模式** (install or check the selected mode). The default mode is Local. The first installation downloads dependencies from PyPI.
3. Reload the window and send this prompt to Codex.

> Use interrupt-local to start the built-in demo job with params {"receipt":"hello"} and request ID demo-1. Wait for the demo.ready event and tell me the value of receipt.

If Codex replies with `hello`, it started the job and received the event. You can now [connect your own script](docs/v2-local.md#配置自己的任务).

## Choose a mode

| | [Local](docs/v2-local.md) | [Full](docs/v2-full.md) |
| --- | --- | --- |
| Best for | Waiting for results in the current conversation | Receiving events while the editor is closed |
| Runtime | Starts on demand, no background services | Two per-user services manage sessions and delivery |
| MCP tools | 5 tools for jobs and events | 8 tools, including one-shot subscriptions, status and cancellation |

You can select a different mode for each SSH host. Full uses a separate Codex profile. See the [extension settings](vscode/README.md) for setup and the [host guide](docs/vscode.md) for recovery.

## Project resources

- [Architecture](docs/v2-architecture.md) · [Test results](docs/v2-validation.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
- [Changelog](vscode/CHANGELOG.md) · [Report an issue](https://github.com/Fanby1/interrupt-mcp/issues)
- Upgrading from V1? [Drain pending work and verify the cutover plan](docs/v2-full.md) first. The [V1 Linux guide](docs/v1-linux.md) covers the original installation.
