# interrupt-mcp

interrupt-mcp 是一个供 Codex 使用的 Linux 本地 MCP 服务。Codex 可以启动工作进程，等待其事件，也可以在事件到达时恢复指定线程中已暂停的 Goal。进程在需要时发出自定义事件，例如构建完成时发出 `build.finished`，或在缺少输入时发出 `review.requested` 并附上具体问题。Linux 内核唤醒等待方，AI 根据事件和原对话决定下一步操作，必要时向用户提问。

## 安装

需要 Linux、Python 3.11 或更高版本，以及可从命令行运行的 Codex CLI。后台恢复 Goal 还需要支持 `thread/goal/get` 和 `thread/goal/set` 的 Codex App Server，以及可用的模型访问权限。

```sh
gh repo clone Fanby1/interrupt-mcp
cd interrupt-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
codex mcp add interrupt -- "$PWD/.venv/bin/python" "$PWD/interrupt.py" serve
codex mcp get interrupt
```

注册后打开新的 Codex 会话。请保留安装目录，Codex 会按注册的绝对路径通过 stdio 启动服务。卸载注册可运行 `codex mcp remove interrupt`。

## 在对话里试用

在已加载 `interrupt` 的 Codex 对话中输入：

> 用 interrupt 启动 demo 进程，等待它的事件。收到后告诉我事件名和进程生成的 receipt。

`start_process("demo")` 返回专属的 `channel`。AI 用这个值调用 `wait_for_event(channel)`。演示进程稍后生成随机回执并发送 `demo.ready`，等待中的工具调用随即返回。后续事件使用上一条事件的 `id` 作为 `after`。单次等待默认 30 秒，最长 40 秒；返回 `timeout` 后可以按原游标再次等待。长时间无人值守的任务也可以使用下文的一次性线程监听器。

## 接入自己的进程

有本地 shell 的 AI 可以先调用 `open_channel()`，再启动自己编写的任意工作进程，给它传入三个环境变量：把返回的 `channel` 赋给 `INTERRUPT_CHANNEL`，把 `emitter` 赋给 `INTERRUPT_EMITTER`，把 `state_dir` 赋给 `INTERRUPT_STATE_DIR`。在工作进程自己的判断分支里执行：

```sh
"$INTERRUPT_EMITTER" emit review.requested '{"question":"两个候选版本都通过了检查，要发布哪一个？","versions":["a","b"]}'
```

事件名由进程指定，负载是 JSON，最大 64 KiB。AI 也可以直接用 `start_process(job)` 启动预先配置的程序，服务会自动传入这三个变量。命令按参数数组执行。要添加一个可复用的任务，在 `~/.config/interrupt-mcp/jobs.json` 中登记实际可执行文件和参数，例如：

```json
{"build": ["/usr/bin/python3", "/absolute/path/to/build_worker.py"]}
```

`demo_worker.py` 是一个可运行的发送端示例。通道和事件存放在 `~/.local/state/interrupt-mcp/<channel>/` 下，工作进程的标准输出和错误输出写入同目录的 `worker.log`。每个通道使用 SQLite 分配递增 ID，Linux inotify 通知等待读取的进程。先发后等、断开后重读都能取回已有事件。事件会保留到用户清理通道目录。

## 在原对话已经空闲时恢复 Codex

在已加载新版 MCP 的对话里，调用 `resume_on_event(thread_id, channel, after=0)` 可启动一次性后台监听器。返回值中的 `log` 记录恢复结果、模型回复或错误。也可在原工作目录中启动命令行监听器。把 `THREAD_ID` 设为要继续的持久化 Codex 线程 UUID，`CHANNEL` 设为此次工作的通道。默认从 ID 0 之后开始读取；如已处理过部分事件，传入最后处理的 ID。例如在带有 systemd 用户会话的 Linux 上：

```sh
systemd-run --user --collect --working-directory="$PWD" --setenv="PATH=$PATH" \
  "$PWD/.venv/bin/python" \
  "$PWD/interrupt.py" resume-on-event \
  --thread "$THREAD_ID" --channel "$CHANNEL" --after 0
```

也可以直接在终端执行上面的 Python 命令。监听器等到下一条事件后通过 Codex App Server 加载指定线程，将事件和引导提交给该线程；对于暂停的 Goal，调用 `thread/goal/set` 恢复为 `active`，等待事件回合结束后退出。它需要同一用户的 Codex 配置和可用的模型访问权限；使用自定义 `CODEX_HOME` 或 `INTERRUPT_STATE_DIR` 时也要传入相同的环境值。监听器使用不包含历史回合的 `thread/read` 检查线程是否空闲；若当前回合仍在执行，则每两秒检查一次，空闲后再投递，同时在 resume 后再次检查。该检查不提供与其他客户端提交回合的原子互斥。同时在原对话内等待时直接使用 MCP 等待工具即可。重试监听器时可用 `--after` 控制重放。

`thread/resume` 会返回历史回合，长研究线程可能超过 16 MiB。共享桥接的 WebSocket 接收、stdin 行读取和恢复器 stdout 行读取统一采用 128 MiB 上限，可通过正整数环境变量 `INTERRUPT_MAX_MESSAGE_BYTES` 配置。该上限限制单条消息，不是进程总内存限制；已有桥接进程需要重新连接才会采用新值，新启动的监听器直接生效。离线回归测试 `.venv/bin/python -m unittest -v test_large_delivery` 覆盖超过原上限的双向消息、完整模拟恢复以及等待活跃线程结束，不调用模型或更改真实 Goal。

订阅即表示请求在事件到达时恢复该线程已暂停的 Goal。普通线程也能接收事件。后台回复写入原线程，已打开的侧栏能否实时刷新尚未验证。

## 让客户端断开后仍能恢复 Goal

默认监听器会启动独立的 App Server。如果原 IDE 仍持有线程写入权，即使 Goal 已暂停，独立服务的 `thread/resume` 也可能报告 `already has an active writer`。要支持这种场景，让客户端和监听器从一开始就使用执行主机上的同一个常驻 App Server。已有线程切换后，原服务仍须释放线程，重启监听器本身无法完成迁移。

在有用户级 systemd 的 Linux 执行主机上，先完成上面的 MCP 安装，再从仓库根目录注册共享服务。注册会启动服务并为该用户启用自启动；重复注册可更新仓库和 Codex 可执行文件路径。升级扩展移除旧版二进制时，用新版 `codex` 重新注册并重启服务。

```sh
./bin/interrupt-server register
interrupt-server status
interrupt-server stop
interrupt-server start
interrupt-server restart
interrupt-server logs
interrupt-server connect  # 选择已有对话，也可追加线程 UUID
```

管理命令安装在 `~/.local/bin`。服务名为 `interrupt-mcp-shared.service`，只监听用户运行目录中的 Unix socket。用户开启 linger 时，systemd 可在开机时启动用户服务，SSH 断开后继续运行。可用 `loginctl show-user "$USER" -p Linger` 核对。首次从旧版临时单元注册会替换该服务；停止或重启会断开共享客户端并结束该服务中的运行中任务和监听器。共享服务会在下次启动时自动恢复待处理的事件订阅。

通过共享后端调用 `resume_on_event` 时，插件先把目标线程、通道、事件游标、数据目录和后端 socket 写入 `~/.local/state/interrupt-mcp/subscriptions.sqlite3`。服务重新启动后会等到 socket 可连接，再在原通道上恢复一次性监听。若发送端在服务停机期间已经写入事件，监听器会从原游标补读。成功投递并保存游标后删除订阅。使用命令行监听时，设置与服务一致的 `INTERRUPT_APP_SERVER_SOCKET` 可启用同样的恢复行为。

恢复依赖原事件目录和订阅数据库仍在磁盘上。服务不会重跑已停止的训练、监控或事件发送进程。如果服务在模型收到事件后、游标落盘前崩溃，该事件可能再次投递；涉及外部操作的任务应使用通道与事件 ID 去重。旧版已经启动的监听器需按原通道和游标重新订阅一次才能纳入恢复。

- **直接使用终端**：在执行主机的项目目录运行 `codex --remote "unix://$XDG_RUNTIME_DIR/interrupt-mcp/app.sock"`。另一台电脑可 SSH 登录同一主机并连接同一个 socket。
- **VS Code 实验接入**：在测试用的 VS Code 用户配置中，把 `chatgpt.cliExecutable` 指向执行主机上本仓库的 `bin/codex-shared` 绝对路径。扩展需能执行该文件，并能访问同一用户的运行目录。该配置是扩展标注的 development-only 应用级选项。适配器支持已测试版本的 stdio 启动参数；已通过隔离的真实 VS Code 窗口验证扩展调用适配器并完成初始化。线程恢复、回执和断线重连使用协议客户端验证；侧栏显示、桌面端共用 socket 和跨机 Remote SSH 仍需分别验证。还原时移除该配置，然后重新加载测试窗口。
- **Linux ChatGPT 桌面端**：当前测试版本支持通过本地启动环境变量 `CODEX_CLI_PATH` 指定 CLI。把它设为本仓库 `bin/codex-desktop-shared` 的绝对路径，完整退出后重开。适配器识别该版本的桌面 App Server 启动参数，通过 Unix socket 接入常驻服务，普通 CLI 调用仍交给桌面自带二进制。要持久生效，在用户级 `~/.local/share/applications/chatgpt.desktop` 中保留系统启动项并将 Exec 改为 `/usr/bin/env "CODEX_CLI_PATH=/绝对路径/bin/codex-desktop-shared" /usr/bin/chatgpt %U`。桌面专属工具依赖共享后端的配置；此处验证覆盖线程接入与读取。升级桌面端后应复查线程实际写入者。删除该用户启动项并重新打开应用可恢复系统默认配置。

### 按 SSH 主机隔离 VS Code 配置

在发起 SSH 的电脑上保留普通 VS Code 的默认 Codex 设置。仅给使用共享后端的 SSH 别名分配独立的 VS Code 用户数据目录。将本仓库的 `code_shared_ssh.py` 放在发起端，在该电脑的本地终端执行（替换 SSH 别名、项目目录和远端适配器路径）：

```sh
python3 code_shared_ssh.py my-linux /srv/projects/my-project --adapter /srv/tools/interrupt-mcp/bin/codex-shared
```

脚本首次为该别名创建 `~/.interrupt-mcp/vscode-ssh/<别名>/User/settings.json`，并以 `code --user-data-dir ... --remote ssh-remote+<别名>` 打开窗口。重复启动会保留该窗口已有设置。仅用这个专用窗口打开该别名；其他服务器照常从普通 VS Code 窗口连接。如果以前在普通用户设置中写过 `chatgpt.cliExecutable`，先将那一项移到专用配置。发起端需安装桌面 VS Code、Remote - SSH 及 Codex 扩展。

项目、Codex 登录、MCP 和事件监听器都应位于持续在线的执行主机。SSH 断开后，后台工作依赖该主机的服务、网络、凭据和运行中的监听器；需要交互批准的操作仍需要客户端处理。仅在笔记本上运行监听器时，笔记本关机会中断监听。

以下测试通过 IDE 适配器调用已注册的 MCP，各自创建独立线程并使用模型。第一条让客户端保持连接；第二条在事件前断开，并从新连接读回原线程的回执。第三条使用独立的临时 systemd 服务，验证停服、离线发送事件、重新启动和补投全过程：

```sh
python3 test_shared_server.py
python3 test_shared_server.py --disconnect
.venv/bin/python test_shared_server.py --restart
```

## 测试 Goal 暂停、恢复和事件传递

在拥有测试线程的 Codex App Server 连接上，客户端向 `thread/goal/set` 传入 `threadId`、`status` 和 `origin`。测试使用 `origin: "automatic"`，先设为 `paused`，收到 `demo.ready` 后设为 `active`。每次写入后用 `thread/goal/get` 核对状态和原目标文本。单独测试一个初始即为暂停状态的线程时，两个本机版本都在恢复后的三秒观察窗口内发出了 `turn/started`。已有回合正在运行时，不能依靠新的回合通知判断恢复是否成功。

Goal 状态请求不携带工作进程的消息。测试另外通过同一 `threadId` 的 `turn/start` 发送引导和完整事件，并核对该回合的最终回复。监听器和测试共用同一段引导，说明 `name` 是事件名、`id` 是通道内的序号、`payload` 是进程数据，要求按原任务处理并保留引用值。例如，接收端的原任务可以是“收到 demo.ready 后，报告事件名和 payload.receipt”。发送端应把实际回执放入 `payload.receipt`，接收端无需推测结果。

运行下列命令会创建独立测试线程并调用模型。第一条验证完整的暂停、恢复和回执传递，第二条单独观察从暂停状态恢复时是否启动回合。也可把二进制路径换成 `/usr/lib/chatgpt/resources/codex`。

```sh
python3 test_goal_events.py "$(command -v codex)"
python3 test_goal_events.py "$(command -v codex)" --initially-paused
```

## 本机验证范围

| 入口或行为 | 实测结果 |
|---|---|
| VS Code 扩展自带的 Codex 0.173.0-alpha.4.1 | 通过 App Server 实际调用两个工具；另用该版本的模型会话收到并回答了随机回执 |
| ChatGPT 桌面程序自带的本地 Codex 0.171.0-alpha.13 | 同样通过 App Server 调用和模型回答测试；覆盖桌面安装包的本地 Codex 后端 |
| 已空闲的持久化线程 | 新事件触发一次恢复，原线程中的模型回答了第二个事件的随机回执 |
| 已暂停的 Goal | 通过已注册的 MCP 订阅事件，后台监听器恢复了独立测试线程的 Goal，模型准确返回事件名和随机回执 |
| 并发与重读 | 16 个并发发送均取得唯一 ID 并按序读回；同游标可重读，最后一个 ID 之后的等待正常超时 |
| 普通 ChatGPT 聊天及桌面、VS Code 的图形界面 | 未做界面端到端验证。按本地部署要求，未开放端口或建立公网隧道 |

命令行模型冒烟测试仅对该次测试的 `start_process` 和 `wait_for_event` 设置批准，日常会话沿用客户端原有审批配置。复测本地客户端的 MCP 调用可运行：

```sh
.venv/bin/python test_clients.py "$(command -v codex)"
.venv/bin/python test_clients.py /usr/lib/chatgpt/resources/codex
```
