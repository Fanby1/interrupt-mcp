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

也可以直接在终端执行上面的 Python 命令。监听器等到下一条事件后通过 Codex App Server 加载指定线程，将事件和引导提交给该线程；对于暂停的 Goal，调用 `thread/goal/set` 恢复为 `active`，等待事件回合结束后退出。它需要同一用户的 Codex 配置和可用的模型访问权限；使用自定义 `CODEX_HOME` 或 `INTERRUPT_STATE_DIR` 时也要传入相同的环境值。请为一个空闲线程启动一个监听器，同时在原对话内等待时直接使用 MCP 等待工具即可。重试监听器时可用 `--after` 控制重放。

订阅即表示请求在事件到达时恢复该线程已暂停的 Goal。普通线程也能接收事件。后台回复写入原线程，已打开的侧栏能否实时刷新尚未验证。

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
