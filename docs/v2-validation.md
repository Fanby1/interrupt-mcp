# v2 实验证据与切换门槛

[首次通过的三平台运行](https://github.com/Fanby1/interrupt-mcp/actions/runs/52473443191) 使用 Python 3.12、Codex 0.180.0、临时 CODEX_HOME 和独立的回环 WebSocket，未调用模型。

| 已验证 | Ubuntu | macOS | Windows |
|---|---|---|---|
| SQLite DELETE、WAL 各写入并查询 1000 行，目录产生通知 | InotifyObserver | FSEventsObserver | WindowsApiObserver |
| 强杀两个普通进程后，独立子进程仍能写结果 | 通过 | 通过 | 通过 |
| 连接 A 创建的临时线程出现在连接 B 的已加载列表 | 通过 | 通过 | 通过 |
| ThreadGoalSetParams 有条件版本参数 | 未发现 | 未发现 | 未发现 |

目录通知仅作冒烟测试，不能推出每次提交均能唤醒。线程可见不能推出共享写入、审批归属或断线后原线程接回。当前不开放自动激活。系统服务隔离需单测。

本机 Linux 单独执行 `.venv/bin/python experiments/systemd_survival.py` 通过。由临时 Delivery 单元创建独立 Worker 单元，强杀两个临时服务后 Worker 仍 active，收到继续信号并写出 42。未验证其他平台的服务停止语义。

## 切换门槛

- 保持 v1 原入口、两个服务、数据、客户端配置不变。用独立路径和身份安装候选版本，只在隔离配置中演练。
- 先验证 Local 和 Full 的安装、故障矩阵、目标客户端真实接回及审批。任何现有关键能力缺失时不自动切换。
- 维护窗口冻结新登记，核对旧任务、订阅、回执和活跃回合，存在未决项时继续排空。记录旧配置和启动入口，禁止两个写入者同时持有同一后端。
- 排空后停止旧入口，切到候选版本，先验证身份和只读健康检查，再放行新任务。放行前失败可还原旧入口。放行后须先核对新副作用再回退，禁止恢复过期快照或重放旧订阅。

## Local 安装与 stdio

[三平台 Local 验证](https://github.com/Fanby1/interrupt-mcp/actions/runs/52474024326) 在 Python 3.12 上从源码安装包，执行 interrupt init、真实 MCP stdio 工具调用、独立发布、过滤、幂等冲突、取消等待、启动和停止直接子进程、重启后历史回读。本地另以独立 Python 3.14 环境验证。操作见 [Local 试用](v2-local.md)。这些结果不覆盖 Full 服务。

## Full 的进程边界

[独立 Delivery 与 MCP 实验](https://github.com/Fanby1/interrupt-mcp/actions/runs/52476427997) 在三个系统中分别启动真实 stdio MCP 和独立的 Delivery 测试进程。登记订阅后强制结束 Delivery，确认 Full 工具拒绝降级启动，独立发布器写入事件，随后重启 Delivery。测试校验了补投内容、启动与订阅一并持久化、Runner 退出结果以及错误密钥被拒绝。后端是测试进程内部的记录器，Runner 采用普通进程隔离。此实验不证明登录会话下的服务隔离或真实模型投递。

Linux 本机使用独立安装的解释器运行以下实验。LAB_CODEX 指向本机 Codex 可执行文件。实验在用户目录创建临时私有配置，不读取正式服务的线程。每次随机命名两个 transient unit，先确认两者都 ready，停止实验 Session 后通过 Delivery 启动独立 transient Runner 并检查任务退出码。实测通过。

```sh
LAB_CODEX="$HOME/.local/lib/interrupt-mcp/codex" .venv-v2/bin/python experiments/linux_pair.py
```

开发期前台命令为 interrupt session --codex <绝对路径>、interrupt delivery、interrupt status --json 和 interrupt mcp --mode full。Session 使用独立的 v2 配置子目录和每次启动随机的 WebSocket 凭据。Delivery 的正式前台入口目前仅开放给已验证 systemd 用户单元的 Linux。其他平台测试使用显式测试宿主。不要将正式客户端配置切到这些实验入口。

[已安装的 Session 原生探测及 19 项测试](https://github.com/Fanby1/interrupt-mcp/actions/runs/52476954879) 在三端通过。真实 Codex 拒绝无令牌连接，两个认证客户端共享临时线程可见性，未登录时拒绝创建绑定。另以 WebSocket 模拟服务验证准备后切换工作区、活跃回合匹配、完整输入唯一性及历史核对。仍缺真实登录账户的原线程写入、审批归属、桌面断开和接回证据。

## 原生服务安装

[三平台原生服务验收](https://github.com/Fanby1/interrupt-mcp/actions/runs/52478795771) 在 Ubuntu、macOS 和 Windows 的独立日志里均记录了 23 项测试、原生任务隔离和真实服务对安装实验的通过结果，没有跳过系统服务测试。临时服务调用 systemd、launchd 或当前用户计划任务。隔离实验通过独立调度的 Worker 在停止两个模拟服务之后写出结果。安装实验另行验证真实 Session 和 Delivery 可启动、诊断、执行 demo、停用并保留数据库。Windows 采用单独的 Job Object 让 App Server 随 Session 结束。操作见 [Full 隔离试运行](v2-full.md)，取代上文早期仅 Linux 前台可用的限制。

未覆盖登录后自启动、机器重启、真实账号线程接回、用户审批、版本切换及活跃线程检查与新请求之间的竞态。安装不改变旧客户端路由。

## v2 版本切换

[跨版本实验](https://github.com/Fanby1/interrupt-mcp/actions/runs/52480199995) 的三个系统均通过 28 项测试，并分别记录了 2.0.0a1 → 2.0.0a2 → 2.0.0a1。旧包构建自 9cec410，新包构建自 8e0830a。真实服务对使用不同的独立解释器。实验验证了后端标识、运行中进程、重复请求返回的任务 ID、事件载荷与完成状态。Linux 本机额外设置 LAB_FAIL_INSTALL=1，注入候选 Session 已启动但 Delivery 注册失败的情形，验证原服务恢复和任务存活。

这些演练只覆盖隔离的 v2 版本，不代表 v1 正式客户端已经迁移。真实账号绑定、活动线程的独占写入、审批流、GUI 客户端重新接入和旧任务排空仍需验证。

## 客户端连接与身份边界

[三平台客户端实验](https://github.com/Fanby1/interrupt-mcp/actions/runs/52483570123) 三端分别执行 30 项测试。在 a2 服务运行期间，第一个独立 stdio 客户端通过真实 Codex App Server 调用 Full MCP 启动 demo，第二个连接验证相同临时线程可见，读取同一事件并核对 run_id 对应的通道。两个客户端都退出后等待任务完成，再回退到 a1。审批请求转发和拒绝通过模拟协议测试，未验证真实 GUI 的审批归属。

Linux 本机另行使用 experiments/live_reconnect.py 手动测试已有共享后端。首次连接只创建独立的临时工作区及新的持久测试线程。第二次连接发起一次真实模型调用后断开。第三次连接核对唯一回合、回合 ID 和随机回执，再归档测试线程。实验通过。脚本只在显式传入 --socket 时运行，消耗模型额度，不在 CI 运行。此证据属于已有后端，不证明 v2 已获得该账户身份。

独立 v2 配置下原生 CLI 实测可进入登录界面。已有自定义提供方没有返回活跃 ChatGPT 用户及工作区 ID，因而自动绑定仍受限。不能把配置名称、URL、令牌摘要或仅能连接 socket 当成已验证的账户身份。正式服务暂不切换。

## 第三方提供商与未决记录

[三端提供商探测](https://github.com/Fanby1/interrupt-mcp/actions/runs/52484761850) 在每端通过了 34 项测试，并通过真实 Codex 的 modelProvider/list 和 thread/read 核对测试提供商及临时线程。CI 使用不可访问的示例地址和虚构凭据，不发模型请求。

Linux 另以 experiments/provider_probe.py --live 使用本机明确选定的第三方配置。临时 Session 和 Delivery 完成绑定，首次客户端离线后发布随机回执，状态由 waiting 经 tracking 到 completed。接回同一线程后核对到一个完成的回合、相符的回合 ID 与模型回复。测试未操作正式线程，也没有激活 Goal。此结果解决了此前的第三方账户接口限制，不能替代桌面端或审批流实测。另在本机通过了三项人工决策测试，覆盖重新核对、显式重发与放弃。

## 调度与故障测试

[三平台负载实验及 46 项测试](https://github.com/Fanby1/interrupt-mcp/actions/runs/52486252681) 使用 100 个通道的 1000 个待匹配订阅。初始扫描后没有子进程。顺序发布 50 个不同事件，模拟后端收到 50 个投递，另有 950 个待匹配订阅。表中时间单位是毫秒，延迟从 publish 返回计至模拟后端 prepare 入口。额外 RSS 是相对测试进程初始化后的增量，空闲 CPU 只采样 3 秒。结果是单次托管机器测量，不含模型耗时，不作持续性能保证。

| 平台 | 初扫 | P50 | P95 | 额外 RSS (MiB) | 空闲 CPU |
|---|---:|---:|---:|---:|---:|
| Linux | 51.01 | 5.78 | 21.39 | 2.54 | 0.0% |
| macOS | 71.99 | 11.87 | 17.42 | 1.88 | 0.1% |
| Windows | 67.34 | 70.04 | 90.26 | 1.66 | 0.0% |

SQLite 页面上限触发真实 SQLITE_FULL，写锁超时测试检查提交前不能发送。另验证丢失目录通知的补扫、慢准备请求不阻塞其他线程、离线后端不能占满所有候选名额、取消等待释放数据库、封存保护和日志分段。另两项本机测试检查 v1 查询不改写数据库以及无法连接时拒绝判为空闲。

## Linux 真实终端接回

在独立 Python 环境额外安装 pexpect，运行 `python experiments/tui_probe.py --codex CODEX --config CONFIG` 可检查隔离工作目录中的真实终端线程。仅在明确要调用模型时追加 `--live`，会向选定提供商发送两个回合，可能计费。不要把个人配置上传到 CI。

Linux 本机 Codex 0.180.0-alpha.5.1 与第三方 Responses 提供商已通过。终端创建线程，完成首轮后退出，后台一次性订阅收到随机回执并投递，重新启动终端接回同一线程。屏幕出现回执，历史恰有两轮，末轮 ID 与投递记录一致，模型回复包含回执。此实验未覆盖真实审批、IDE、Desktop 或其他系统的交互式终端。

## 交互审批归属

Linux 原生 App Server 在两个连接同时接回同一线程时会向两边发送审批。新版增加交互网关。手动设置 LAB_CODEX 指向原生可执行文件后运行 `python experiments/approval_probe.py`。使用本地 Responses 固定应答与真实 App Server，两个独立协议客户端分别走 bridge 和 IDE 启动器。检查并发接回被拒、只有原连接收到匹配线程与回合的命令审批、拒绝后未生成标记文件、原连接退出后另一端可以接回。该实验不代表真实图形客户端已经验证。

## Linux VS Code 接入

VS Code 1.148.0 与 openai.chatgpt 26.1120.50957 在 Xvfb 中通过实际扩展宿主测试。安装 v2 包后，设置 LAB_CODEX 为原生 CLI 的绝对路径，在测试环境执行 `xvfb-run -a python experiments/vscode_probe.py`。脚本复制本机 Linux x64 扩展至临时目录，使用独立 HOME、用户设置、空工作区和 Codex 数据目录。只记录成功返回的方法名。已验证 initialize、account/read、config/read 和 thread/list。调用新建聊天命令尚未产生 thread/start，未证明编辑器内的真实回合、审批或重新接回。CI 单独验证同一组启动参数经系统服务安装与升级后的行为。

## Linux 图形客户端可见性复核

使用 Xvfb、临时 HOME 和回环 Responses 固定应答，分别对真实客户端创建独立的测试环境。先通过后端完成一个只读测试回合并断开创建连接，再启动客户端。测试在向客户端成功转发 thread/list 响应后比对临时线程 ID，不保存对话。两个实验都观察到 seeded_thread_visible。

- VS Code 1.148.0 + openai.chatgpt 26.1120.50957 使用上节命令。
- Desktop 26.1117.41037 + 随附 Codex 0.171.0-alpha.13 使用 `xvfb-run -a python experiments/desktop_probe.py`。脚本仅适用于 /usr/lib/chatgpt 下的 Linux 安装。启动配置读取走桌面自带 CLI，实验桥接仅测试共享协议，未启用 codex_app 和桌面 IPC。Desktop 会主动写入配置并请求安装插件，必须使用独立测试目录，不将此脚本用于正式路由。

Desktop 追加深链实验，将临时线程 ID 通过 codex://threads/<ID> 传入。观察到 thread/read 返回相同 ID，调用参数 includeTurns=false。增加 `--require-resume` 后，25 秒内未收到同一 ID 的成功 thread/resume 响应。读取元数据不计作接回。尚未验证从图形界面创建原始回合、断开后投递、回到同一线程和图形界面审批。两端继续保留受限状态。

## 旧入口维护演练

Linux 回归测试使用临时 HOME、真实 v1 路由、临时 Unix socket 和 SQLite 库。覆盖初检通过但锁内新增任务、空闲线程仍有活跃 Goal、已有启动请求持锁、维护期间旧订阅写入和 Worker 启动失败、路由返回重试错误、异常后同一连接恢复及数据库内容未改变。v2 自身停用、升级和回滚也会复查空闲线程上的 Goal。正式 v1 不参与故障注入。

## 后台审批接回

设置 LAB_CODEX 后执行 `python experiments/unattended_probe.py`。使用真实 Codex 和本地固定应答。初始连接关闭后，由 Delivery 投递一次事件。检查等待审批的回合 ID、健康状态和未执行的标记命令。随后连接交互网关，接回原线程，拒绝且只拒绝一次审批。确认最终回合 ID 一致、历史仅一轮、无标记文件。单元测试另覆盖调度器重建和长时间等待的记录数量。此实验未模拟真实用户在图形客户端中的点击。

Linux 本机 Codex 0.180.0-alpha.5.1 还通过了 `python experiments/unattended_probe.py --tui`。此模式需要 pexpect 和 Unix 伪终端。使用本地固定应答，由原生终端创建线程并完成首轮，退出后后台发起一次新回合，重新启动终端接回并看到待审批的标记命令。按 Esc 后后端记录 interrupted，Delivery 显示 turn_failed，历史共两轮，命令未执行。与协议客户端的 decline 不同，终端 Esc 取消整个回合。两个结果都不得自动重发。

## 三平台终端实测

[三平台原生终端实验](https://github.com/Fanby1/interrupt-mcp/actions/runs/52496438785) 使用 Codex 0.180.0，Linux 和 macOS 用 pexpect，Windows 用 pywinpty 2.0.15 驱动 ConPTY。三端日志均确认创建线程、完成首轮、退出后由 Delivery 投递、终端接回显示待审批命令、Esc 取消后只新增一个中断回合。独立协议客户端的 decline 路径也在三端通过。模型为回环固定应答。此结果只覆盖对应的测试版本和启动模式。使用 [本机终端验证](v2-full.md#在本机记录终端验证结果) 核对实际安装。

## 真实服务同时异常退出

[首次强停实验](https://github.com/Fanby1/interrupt-mcp/actions/runs/52498456997) 中 Windows Worker 写入事件成功，但原计划任务的失败重试策略在 145 秒内未恢复两个服务。调整为登录启动并每分钟触发一次，已运行时跳过重复启动。只应用于常驻的两个服务。

[修复后三平台复测](https://github.com/Fanby1/interrupt-mcp/actions/runs/52499344219) 使用 `experiments/crash_pair.py`，以 LAB_CODEX 指定原生可执行文件。实验自行创建临时私有目录并注册实际服务，核对服务 PID、命令行、临时目录和后端父进程，再强停 Session 和 Delivery。在管理端点重新发布前，独立 Worker 写入事件并退出。服务自动恢复后核对后端身份、旧进程退出、维护暂停、原请求重试、Worker 完成证据和唯一排队投递，最后取消测试订阅并卸载测试服务。

| 平台 | 从强停到确认恢复的单次耗时 |
|---|---:|
| Ubuntu | 3.69 秒 |
| macOS | 8.31 秒 |
| Windows | 58.55 秒 |

本次使用合成目标，投递保持暂停，未向模型发送消息。耗时包含检查轮询和任务结果核对，不能作为恢复时间上限。机器断电、重启和注销后保活不在此次实验范围内。

## 换版过程中管理进程异常退出

[三平台换版中断演练](https://github.com/Fanby1/interrupt-mcp/actions/runs/52501156862) 在真实用户服务和存活的 Worker 上执行。设置 LAB_CRASH_SWITCH=1 后，install_pair.py 在独立管理进程注入以下退出点。

| 退出点 | 恢复结果 |
|---|---|
| 已移除旧 Delivery，旧 Session 尚在 | 重新注册旧服务对，恢复原接收策略 |
| 已提交新版，尚未开放入口 | 阻止无关维护请求提前开放，recover 继续启用新版 |
| 新版已恢复接收，管理进程未清除日志 | 登记一个新任务，再执行 recover，重试返回同一任务 ID，任务完成 |

Linux、macOS、Windows 均验证原 Worker 存活、同一后端身份与请求去重。控制库不从旧备份回放。Linux 本机另用同一候选包的两个独立安装环境演练第三方 profile 升级和回滚，检查暂停策略、终端诊断与绑定可用性，未发送真实模型请求。此处仅覆盖 v2 版本之间的切换。

## 暂停注册和切换前盘点

[三平台验证](https://github.com/Fanby1/interrupt-mcp/actions/runs/52502653331) 使用 23d3249。各平台运行 68 项测试，Linux 专用项目在其他系统跳过。实际注册服务前设置暂停，核对注册后的接收策略、终端证据、双服务强停恢复以及换版中断恢复。

Linux 实机另用第三方配置和隔离安装目录生成计划、复查、暂停卸载并重新注册，再次复查仍匹配。暂停期间新任务被拒绝。Desktop 审批验证、旧订阅、回执及活动线程仍阻止正式切换。候选已停用，旧服务和入口保持原样。

## Linux MCP 注册回退实验

安装候选包后执行 `python experiments/registration.py`。临时用户目录中运行仓库的 v1 脚本与已安装的 v2 Full MCP，逐次启动真实 stdio 子进程并读取工具列表。检查 5 → 8 → 5、重复执行、拒绝覆盖已变更的注册、保留其他表的修改、CRLF 和行内表。实机配置另在私有临时副本上验证替换并逐字节还原，未运行副本中的其他命令。

实验模块仅处理已离线且独占的普通文件，原子替换后权限为 0600。日志只保存路径和两组命令参数。外部编辑器仍可在最终检查和替换之间写入，须先退出。该单项实验不停止旧服务，不处理在途任务或客户端重连。工具枚举不证明后台投递和审批可用。

## Linux 图形客户端在线时的待审批投递

在上述两个 Xvfb 环境分别运行以下命令。使用测试环境中的 pexpect、回环模型和临时 profile。VS Code 需要前述 LAB_CODEX。

```sh
xvfb-run -a python experiments/desktop_probe.py --pending-approval --require-resume
xvfb-run -a python experiments/desktop_probe.py --terminal-handoff
xvfb-run -a python experiments/vscode_probe.py --terminal-handoff
```

先完成一个测试回合，关闭创建连接，登记一次性订阅并发布事件。Delivery 进入 waiting_on_approval 后启动图形客户端。第一项严格检查要求 Desktop 成功接回并收到对应线程和回合的审批请求。本机实验中 Desktop 可以读取元数据，25 秒内未满足此条件，命令超时退出。单独使用 --pending-approval 仅检查可见性。没有终端接手时，清理阶段显式中断临时回合。

后两项在 Linux 本机均通过。实验保持原图形连接在线，确认原连接尚未接回线程，再启动真实终端接回。终端显示测试命令，按 Esc 取消。核对转发的审批、取消响应、Delivery 最终状态和历史中的两个回合。要求末轮 ID 等于后台投递回合 ID，状态为 interrupted，待审批标志消失，测试标记文件不存在。终端取消须在清理之前生效。此实验不允许第二个客户端抢占已被持有的线程。它无法验证图形界面创建回合或处理审批，不能解除正式切换限制。

## Linux 离线入口中断恢复

在独立环境中安装当前版本，指定 LAB_CODEX 为原生 Codex 绝对路径，运行 `python experiments/offline_routes.py`。需要可用的 systemd 用户会话。演练使用真实 v2 服务、独立的 SQLite 测试库、临时 MCP 配置和启动器。两个模拟旧服务通过旧启动器执行 sleep，另有独立的测试定时器。该脚本只操作 interrupt-drill- 前缀的临时单元。

本机验证待办阻止演练。空闲后持有安装锁、旧更新锁、路由锁、登记目录锁和 SQLite 写事务，记录原启动器链接、注册片段、单元摘要、启用链接、运行状态及候选服务标识。以下各阶段用 os._exit 模拟管理进程消失，重新获取锁后回退，再重复恢复确认无操作。

- 移除自启动链接后、停止定时器后、停掉第一个旧服务后。
- 替换 MCP 注册后、切换终端入口后。
- 恢复终端入口后、恢复 MCP 后、恢复服务后。

终端入口切换后同时重启两个候选服务，确认 PID 变化且仍暂停。未完成日志阻止交互连接和开放接收。改动注册参数时恢复被拒，修复后保留无关编辑。先恢复旧启动器与 MCP，再恢复服务和定时器。每轮核对测试库字节和旧入口状态，不恢复数据库快照。

本机另以 `LAB_LEGACY=1` 运行同一脚本，需要仓库中已有 v1 的 .venv。临时用户目录中使用真实 v1 登记表结构、启动脚本、更新激活检查、共享路由器、原生 App Server 和投递监督进程。测试定时器仍由演练提供。模拟订阅和单独一条未决回执分别阻止切换。八处中断和正常回退均已验证，恢复后通过旧公共套接字执行初始化和线程列表请求。预置在临时目录的 codex-next 始终未被激活。启动脚本会追加 MCP 的环境变量，必须先恢复原配置中的完整注册，否则原生后端会因缺少传输配置而退出。

此处只覆盖开放前的离线演练。未验证外部编辑器并发写入、旧客户端退出或断电。生产切换还需核对账号、已验证客户端、在途任务和路由快照，处理旧服务启动依赖，以及开放后发生的新工作。

[9f680c6 三平台运行](https://github.com/Fanby1/interrupt-mcp/actions/runs/52507653387) 的 Ubuntu 日志覆盖模拟旧单元的八处中断及正常回退。macOS、Windows 运行通用测试与 v2 探针。后续增加的真实旧服务模式、v1 表结构与单独回执阻塞检查在 Linux 本机验证。

## 隔离入口开放后的恢复与显式回退

同一 Linux 脚本继续演练两种中断。此处使用临时测试单元。完成旧单元停用、入口替换和身份复核后，先持久化 committed，再由 Delivery 在控制库写事务内校验本次事务标识，开放接收。恢复程序只继续启用新版。若入口、单元或候选服务标识变化，保留日志等待核对。已结束事务的延迟请求无法重新开放暂停的服务。

| 中断点 | 本机验证 |
|---|---|
| 已提交，尚未开放 | 向前恢复，使用新注册的真实 MCP 入口启动任务，保留结果 |
| 已开放，管理进程尚未清理日志 | 通过新 MCP 入口启动持续运行的 Worker，等待进程写下启动记录再恢复，按相同请求 ID 重试只返回原任务。启动记录和事件均只有一条 |
| 明确决定回退后，尚未恢复旧入口 | 重新核对工作记录、候选身份和空闲状态后恢复旧入口，保留新版控制库和去重结果 |

显式回退要求独立的暂停与核对。测试拒绝开放状态、暂停但 Worker 仍在运行、使用任务发生前的旧清单，以及延迟到达的开放请求。核对清单包含全部任务、订阅、投递的 ID、状态及退出码或关联 ID，不含提示词。演练仅验证临时任务的结果，无真实模型副作用，无法代替实际切换时对外部效果和未决审批的人工核对。

Linux 离线实验使用独立的测试提供商配置，原生后端只查询配置和线程，不向该地址发送模型请求。开放前、提交后恢复和回退均核对后端与账号或提供商配置代次。已提交后替换测试凭据，恢复拒绝开放并保留日志，恢复原测试配置后成功继续。日志不记录测试令牌。

cutover rehearse 单元测试覆盖持有安装锁、从私有后端复查、初检后出现待办、身份变化及无法还原的启动器。本机使用独立候选和实际第三方配置做只读初检，计划匹配，终端证据有效。旧订阅、未决回执、活动线程与未验证的 Desktop 阻止进入冻结阶段。

本机正向验证命令为 `LAB_LEGACY=1 LAB_CODEX=/absolute/path/to/codex python experiments/locked_plan.py`，要求 Linux 用户级 systemd、仓库 v1 虚拟环境、已安装 v2 的测试解释器和 pexpect。在独立目录运行真实 v1 路由和投递监督进程、v2 双服务与终端审批实验。测试脚本将 systemd 单元及 scope 名称映射到临时命名空间，启动和停止操作仅允许本次实验创建的单元，配置和套接字指向临时目录。空闲时初检得到 snapshot_idle，锁内复查得到 rehearsed_idle，释放锁后再次通过公共套接字访问旧服务。该结果只覆盖隔离的终端环境。

[95c7edf 三平台验证](https://github.com/Fanby1/interrupt-mcp/actions/runs/52510456394) 各平台运行 71 项测试，系统专用项按平台跳过。Ubuntu 额外验证了凭据变化阻止开放、提交后与开放后两次中断的向前恢复和核对后回退。双服务强停恢复单次耗时为 Ubuntu 3.72 秒、macOS 8.60 秒、Windows 57.08 秒。locked_plan.py 只在 Linux 本机单独执行。

## Linux 终端入口的 CLI 接入验证

locked_plan.py 进一步通过 CLI 解析入口执行 apply、review 和 return。缺少关闭客户端声明时拒绝切换。连接旧公共套接字且保持空闲时，即使声明已关闭客户端也会拒绝。断开后在临时服务间完成切换，实际启动新的 MCP 进程并枚举八个工具。暂停后验证过期清单被拒，按当次清单回退后逐字节核对配置，验证旧后端私有协议与公共套接字。该脚本不修改真实用户的旧服务和配置。测试使用临时用户目录，未覆盖有 Desktop 或 VS Code 共享适配器的正式切换。

## Local 实际 stdio 进程测量

在独立安装环境运行 `python experiments/local_load.py`。使用含中文和空格的临时目录、真实 Local MCP 子进程、50 次顺序等待。每次先发出 event_wait，50 毫秒后从测试进程调用发布函数，从函数返回计时至客户端收到结果。记录 MCP 进程总 RSS，空闲 CPU 采样 3 秒。另暂停该子进程，按相同发布 ID 重试一次并发布第二个事件，恢复后检查两次读取顺序、超时游标、无重复事件及退出。此处模拟进程暂停，未使整台机器休眠。

Linux 本机使用 300ab0b 独立安装，单次运行 P50 为 2.51 毫秒，P95 为 7.51 毫秒，空闲 CPU 为 0.0%，RSS 为 63.62 MiB，恢复到第一次返回耗时 2.67 毫秒。总计 52 个不同事件，重复事件为零。测试不含模型和后台投递，不代表其他系统的实测表现。

[300ab0b 三平台验证](https://github.com/Fanby1/interrupt-mcp/actions/runs/52512799781) 各平台运行 74 项测试，系统专用项按平台跳过。Ubuntu 已加入 locked_plan.py，日志确认实际 CLI 切换与回退、公共套接字恢复、提交和开放后中断的向前恢复均通过。三平台双服务强停恢复单次计时分别为 Ubuntu 3.68 秒、macOS 8.29 秒、Windows 58.27 秒。Local 的单独延迟脚本只在本机运行。

## Linux Desktop 原线程接回与拒绝权限

Desktop 26.1117.41037 和自带 Codex 0.171.0-alpha.13 在独立虚拟显示器上通过。此前仅用深链打开新配置时停在首次设置。完成引导后，发现客户端恢复线程会同时提交 ID 和历史文件路径。网关仅接受本连接从 thread/read 或 thread/list 获得的同一 ID 对应路径，移除路径后按 ID 仲裁。直接按路径恢复、路径不符、附带历史和其他客户端已占用均拒绝。

在装有候选包的独立 Python 环境、可交互的隔离 X11 显示器上运行 `python experiments/desktop_roundtrip.py`。在 100 秒内完成引导，在 Codex 中发送 `warmup gui`。测试关闭首个客户端并发布一次事件，等待后台回合进入 waiting_on_approval，再自动打开原线程。150 秒内在 deny-test 写权限提示上选择拒绝。脚本核对同一审批请求的权限响应为空、原首轮 ID 不变、仅新增一个匹配投递的回合、目录为空且投递完成。拒绝后回环模型正常结束。超时清理不能作为拒绝证据。

该实验使用临时 HOME、回环模型和实验启动器。未覆盖 Desktop 专属 IPC、正式启动器切换与回退、其他操作系统或真实第三方服务的图形客户端审批。保留正式切换限制。

### 安装包内的 Desktop 启动器

将实验脚本内的临时 shell 适配器移除后，使用独立环境安装的 interrupt-desktop-codex 和 CLI 的 desktop 子命令重复上述实验，通过。另以 `xvfb-run -a python experiments/desktop_probe.py --terminal-handoff` 验证 Desktop 仅列出线程时，终端能接回、独占审批并取消，回合为 interrupted。两项实验均使用临时服务和配置，未替换系统默认入口。

### Linux VS Code 扩展原线程接回

使用 VS Code 扩展 openai.chatgpt 26.1120.50957 和 Codex 0.180.0-alpha.5.1 实测通过。指定 LAB_CODEX 和 LAB_EXTENSION 为原生可执行文件与已安装扩展目录的绝对路径，在独立显示器运行 `python experiments/desktop_roundtrip.py --vscode`。使用 /usr/share/code/code、独立用户数据目录、复制的扩展和空工作区。首次在 Codex 侧栏发送 `warmup gui`，应用退出后由 Delivery 投递。重启后在侧栏选择唯一的线程（可能显示 New chat），核对 Worker event 和临时标记命令，点击 Deny。

扩展新建线程使用的模型配置不支持 request_permissions，测试改用 exec_command 请求审批。确认 thread/resume 返回原 ID、同一回合的审批收到 decline、原生后端报告用户拒绝、approval-marker 未创建、历史只有原首轮和唯一后台回合、投递完成。该实验只使用本地回环响应，不接管用户现有扩展配置，未覆盖 Windows、macOS 或默认入口切换。

### 图形客户端记录与运行服务核对

Linux 分别以 Desktop 内置 Codex、VS Code 模式的独立 Codex 执行 --record-home 实验。每次完成拒绝审批及回合核对后，在对应目录以 --paused 注册独立 systemd 用户服务。两次 doctor 均仅将对应客户端标为 verified_in_isolation，另外两项为 untested。随后分别 disable full --pause 并移除临时服务。另一次 Desktop 在最终核对前退出，记录保留 pending。单元测试覆盖扩展内容变化、重测中途更新、运行模式不明和已验证客户端仍不能自动切换默认入口。

### Linux 终端与 Desktop 共用同一候选配置

以 Desktop 自带 Codex 重跑 unattended_probe.py --tui，在同一候选目录保存终端与 Desktop 两条独立记录。注册暂停的服务后 doctor 同时识别两者，VS Code 仍为 untested。使用现有第三方模型配置只读核对提供商身份，cutover prepare 和 check 返回 plan_matches=true。仍有旧工作和 desktop_route_unsupported，未执行 apply。临时服务已停用。这些结果没有覆盖两个客户端同时写入、真实第三方模型的图形审批或用户默认入口。

### Linux Desktop 启动文件回退实验

在有对应旧入口的 Linux 设备上执行 `python experiments/desktop_routes.py`，依赖 desktop-file-validate 和 gio。实验只读取 ~/.local/share/applications/chatgpt.desktop，复制到临时目录再替换唯一的已知 Exec 行，保留 %U。通过 GIO 启动参数记录器，验证线程深链与带转义字符和查询串的 HTTPS 链接分别作为两个参数到达。链接未打开，未发起网络请求。重复应用和重复回退均通过，原文件内容和权限恢复，模拟外部编辑时拒绝覆盖。实验未启动真实应用，尚未纳入离线切换事务。

[客户端验收记录三平台回归](https://github.com/Fanby1/interrupt-mcp/actions/runs/52521880289) 在 Ubuntu、macOS、Windows 各运行 79 项单元测试，并通过各平台隔离实验。Linux 图形界面及 GIO 实验单独在本机执行。

### Linux Desktop 联合切换与恢复

在原有 offline_routes.py 临时服务演练中加入 Desktop 文件。分别在替换后和恢复后强制退出，重启管理器恢复，核对原文件、MCP、终端和服务。外部编辑后恢复被拒且日志保留。验证提交后向前恢复和显式回退。GIO 参数实验使用同一入口编辑模块。

本机以 LAB_LEGACY=1、LAB_CODEX=/usr/lib/chatgpt/resources/codex、LAB_DESKTOP_RECORD 指向当前构建通过 desktop_roundtrip.py 生成的 desktop-probe.json，在隔离 Xvfb 环境执行 experiments/locked_plan.py。安装包和适配器使用生成验收记录时的同一个虚拟环境。使用真实旧脚本、独立单元、临时 HOME、测试提供商配置和临时 .desktop 文件。核实 CLI 的 apply 同时切换两个入口，从新 Exec 启动真实应用并发现使用候选目录的适配器子进程。关闭后验证八个 MCP 工具，执行 review、return，逐字节核对入口并重新连接旧服务。该步骤只验证启动与回退，接回和拒绝审批在独立图形实验中验证。未改用户的实际默认入口。

[联合切换回归](https://github.com/Fanby1/interrupt-mcp/actions/runs/52524448834) 三个平台各运行 81 项单元测试，Ubuntu 额外通过 desktop 和 desktop-restored 两处强制中断恢复及隔离服务切换。CI 中的 Desktop 文件为测试样本，图形应用仅在本机验证。

固定版候选 174838f 在独立虚拟环境安装后，用内置 Codex 重跑终端与 Desktop 验收。真实旧环境只做盘点。候选使用选定的第三方配置，以暂停状态注册，prepare 和 check 均识别终端与 Desktop，plan_matches=true。旧订阅、回执、活动单元和忙碌线程阻止继续，随后停用候选并保留计划。没有切换用户默认入口。

### 分辨 v1 监听状态

Linux 下用 `python experiments/legacy_drain.py` 只读检查默认订阅库、事件库和 /proc/locks。按订阅游标后的首个事件匹配回执，只输出分组计数。listener_lock 表示该订阅对应文件上观察到排他锁，cursor_lock 是线程在该通道共用的游标锁。单独用 preflight --receipts 核对回合状态。锁表和数据库采样并非原子操作，未观察到锁不能证明任务可删除。此命令不改变切换门槛。用临时 SQLite 数据和实际 flock 检查过乱序事件、其他事件的回执、锁持有与释放及缺少回合 ID。

### 从客户端创建的线程调用 Full MCP

unattended_probe.py 和 desktop_roundtrip.py 现在共用 thread_tools.py。终端、Desktop 或 VS Code 创建线程并断开后，测试通过独立 App Server 连接在原线程上调用 mcpServer/tool/call。绑定仍由 Session 核验。使用 channel_open 和 watch_once 建立订阅，断开后以同一请求 ID 重试，要求返回相同的订阅 ID。按工具返回的 publish_argv 两次独立发布相同事件，两次均返回 seq=1。原客户端接回处理审批后，watch_get 须与 Delivery 直接查询的终态完全一致，历史只能多出一个后台回合。

本机 Linux 终端、Desktop 和 VS Code 均通过，测试使用回环模型。MCP 请求由测试连接明确发起，未验证远端模型会自主选择这些工具。此前生成的接回验收记录不单独证明工具调用。

[三平台回归](https://github.com/Fanby1/interrupt-mcp/actions/runs/52527254079) 在 Ubuntu、macOS 和 Windows 各运行 81 项单元测试，均通过 Full MCP 订阅重试、重复发布、原生终端接回审批和最终序号核对。图形客户端仅在 Linux 单独验证。

### 只读核对旧回执的可见操作

Linux 下使用安装候选包的 Python 运行 `python experiments/legacy_receipts.py`。仅读取默认套接字对应的回执，最多 50 条，每条最多查询 15 页，每页 10 轮。精确匹配线程与回合 ID，再统计用户消息中整行事件标识的出现次数及已返回的各类记录条数。未找到回合时输出 unknown，未识别的记录类型归为 other。只读调用 thread/turns/list，不恢复线程、不调用工具、不读取事件载荷库、不改订阅。消息正文只在内存中用于匹配，不写入报告。

本机一个中断回合匹配到一次标识，可见一条用户消息和一条助手消息。未出现工具记录不能证明没有外部效果，也不构成归档或重放授权。模拟测试核对分页、相同标识但不同回合、错误事件号、输出脱敏和只读方法。

### 三平台进程暂停与恢复

[GitHub Actions 52529686323](https://github.com/Fanby1/interrupt-mcp/actions/runs/52529686323) 的三个系统各运行 81 项单元测试，并运行 local_load.py 和 full_resume.py。后者使用独立的用户级服务、测试绑定以及暂停提交的 Delivery。每次提交后轮询 watch_get，约每 10 毫秒查询一次。50 个顺序样本后仅挂起两个测试服务进程，重试同一发布 ID 并再发布一个新事件，恢复后检查三个订阅的匹配关系。53 条订阅对应 52 条排队投递，两个重叠订阅共享一条投递，取消其一不影响另一条。三平台均无重复入队。没有提交给模型。

| 平台 | 模式 | P50 毫秒 | P95 毫秒 | 恢复毫秒 | RSS MiB | 空闲 CPU % | 最老未决订阅秒 |
|---|---|---:|---:|---:|---|---|---:|
| Ubuntu | Local | 2.79 | 8.60 | 3.52 | 58.27 | 0.0 | — |
| macOS | Local | 15.90 | 20.30 | 13.35 | 58.30 | 0.0 | — |
| Windows | Local | 11.85 | 19.09 | 6.88 | 56.76 | 0.0 | — |
| Ubuntu | Full | 12.42 | 12.60 | 15.47 | 31.84 / 33.94 | 0.0 / 0.7 | 4.43 |
| macOS | Full | 16.99 | 31.38 | 51.90 | 33.23 / 35.53 | 0.0 / 0.3 | 5.10 |
| Windows | Full | 46.36 | 63.31 | 48.24 | 36.61 / 34.03 | 0.0 / 0.5 | 8.41 |

Local 从写入返回计至等待者收到结果，恢复测到第一次返回。Full 计至查询确认已排队，恢复测到全部三个订阅核对完毕。Full 的资源数值依次为 Session、Delivery 两个进程，不含 App Server、MCP 或 Worker。最老未决订阅时长包含 3 秒空闲采样和人为暂停提交。结果仅代表单次运行，未使宿主机睡眠。Windows 的 CREATE_NO_WINDOW 子进程可能附带系统控制台宿主。实测进程为 System32/conhost.exe，测试核对路径和随 MCP 退出，拒绝其他额外进程。

### Linux 虚拟机冷启动后恢复

在 Ubuntu 26.04 x86_64 上用 QEMU 10.2.1 的 TCG、Linux 7.0.0-48-generic、1536 MiB 内存和独立 64 MiB ext4 虚拟盘连续三轮通过。使用基于 /usr/bin/python3 的候选虚拟环境，需 cpio、静态 /usr/bin/busybox、mkfs.ext4、ldd、qemu-system-x86_64 和可读的内核镜像（内建 virtio-blk、ext4、串口控制台）。运行 `VM_KERNEL=/absolute/path/to/vmlinuz python experiments/reboot_vm.py`。非系统安装可设置 VM_QEMU、VM_LIB、VM_BIOS、VM_DATA 指定程序、库、固件和 QEMU 数据目录。脚本构建一次性 initramfs，不使用宿主文件系统挂载或网卡。

首次启动在虚拟盘上登记两个任务。一个 Worker 写入事件后仍在运行，另一个 Runner 已持久化成功结果，控制库尚未核对。同步虚拟盘后，宿主测试程序只强停该 QEMU 进程，再用同一虚拟盘启动，确认内核 boot_id 改变。重试两个请求仍返回原 ID。两次核对后无退出证据的任务为 unknown，停止请求没有写入终止标记，Worker 启动记录只有一条。已有结果的任务恢复为 completed，退出码 0。补扫两次只有一条匹配投递。此前另一次观察到 PID 被复用，创建时间不符时也返回 unknown。

本实验使用包内 Control、Runs、Runner、Dispatcher 和 ProcessHost，独立验证跨内核重启的持久状态。未测试断电导致的未落盘数据损坏、用户登录后系统服务自启动、macOS 或 Windows 整机重启。

### Linux 原生 Unix 套接字与插件自动发现

使用安装了项目依赖的 Python，LAB_CODEX 指向绝对路径。普通模式运行
`python experiments/native_socket.py`。插件模式将 LAB_CODEX 指向
openai.chatgpt-26.1120.50957-linux-x64/bin/linux-x86_64/codex，运行
`xvfb-run -a python experiments/native_socket.py --vscode`。使用临时 HOME、
CODEX_HOME、空工作区和本地 Responses 固定应答。无需启动系统 daemon。

Codex 0.171.0-alpha.13.2 和 0.180.0-alpha.5.1 默认 stdio 启动时未观察到
控制套接字，显式 --listen unix:// 创建
`$CODEX_HOME/app-server-control/app-server-control.sock`。实验在该路径放置
透明字节转发器记录连接，将流量转至 --listen unix://PATH 的独立服务端
（套接字权限 0600）。两个 WebSocket 客户端连接同一服务，第二个接回空闲线程
并启动回合，第一个收到对应完成通知。断开全部连接后新连接追加回合，重新接回
核对三个回合 ID 和顺序。app-server proxy --sock 接受 HTTP Upgrade 并返回
101，直接写入逐行 initialize 在 3 秒内未返回有效 JSON。

正向连接检测通过后清空记录，再使用原版 VS Code 扩展副本、同一 CODEX_HOME、
无 chatgpt.cliExecutable 的临时设置激活侧栏和新建聊天。观察到扩展启动
app-server --analytics-default-enabled，未连接默认套接字。仅覆盖该版本启动阶段。
本实验直接调用 turn/start 模拟投递，未经过 Full 的网关、身份与审批路由或
订阅去重。不得将控制套接字直接作为已授权的生产投递入口。

### VS Code 按主机选择 CLI

VS Code 1.148.0，设置 LAB_CODEX 为 Linux x64 扩展内 bin/linux-x86_64/codex
的绝对路径，运行 `xvfb-run -a python experiments/vscode_routes.py`。
26.1120.50957 在两个隔离用户数据目录分别配置不同的绝对路径，两个真实扩展
宿主分别读取并启动预期程序，工作区内冲突值无效。设置 LAB_PATH_ROUTE=1 后
用 26.1218.102019 重测，两个实例使用相同的 interrupt-codex 命令名，通过
PATH 启动已安装的适配器，各自按默认用户状态目录中登记的路径定位不同启动器，两者均转发至各自副本的内置 Codex。两版插件清单中
chatgpt.cliExecutable 都是 application，远程设置不能单独覆盖。
实验使用本地图形实例模拟两种宿主环境，没有建立 Remote SSH 连接。实际使用前
需确认扩展运行位置及宿主 PATH，避免从工作区或不可信目录解析命令。

使用 LAB_FULL_PATH_ROUTE=1 执行 vscode_probe.py，26.1120.50957 经 PATH 找到 interrupt-codex，Full 模式通过初始化、配置读取和预置线程可见性检查。

### VS Code 管理扩展 0.1.0

在仓库根目录运行 `LAB_INTERRUPT=/absolute/path/to/interrupt node --test vscode/test.js`。
覆盖取消、原生链接、设置备份恢复、拒绝移除已替换的链接，以及真实 V2 登记和离线状态查询。
打包时在 vscode 目录运行 `vsce package --no-dependencies --skip-license`，本次使用
Node 24.22.1 和 vsce 3.9.2。已确认 Marketplace Publisher ID 为 `Fanby1`，正式发布前仍需核对授权和许可。

在带有 V2 两个命令的测试 PATH 中设置 LAB_CODEX 为官方插件内置程序的绝对路径，
运行 `xvfb-run -a python experiments/vscode_extension.py /absolute/path/to/package.vsix`。
Linux VS Code 1.148.0 已安装本地 VSIX，激活后枚举全部命令，核对官方程序、
启动器和管理程序的发现结果，并核对检查操作保持原设置。该实验没有对真实服务执行
启停，没有验证真实 SSH 或其他平台。插件不参与正式旧路由切换。

### Linux Remote SSH 回环验证

VS Code 1.148.0、Remote SSH 0.128.0、远端 openai.chatgpt 26.1218.102019
和 Fanby1.interrupt-mcp 0.1.0。使用仅监听 127.0.0.1 的临时 OpenSSH、
独立密钥、固定 known_hosts、单独的本地用户数据和远端 HOME。
远端预置匹配版本的 VS Code Server 和扩展，设置 remote.SSH.useExecServer=false，
指定 Linux。只在本地用户设置写入 chatgpt.cliExecutable 为 interrupt-codex。
远端测试扩展确认 remoteName 为 ssh-remote、设置继承成功，并调用 interruptMcp.inspect。

- 无 V2，预置远端 ~/.local/bin/interrupt-codex 原生符号链接。官方日志收到
  Initialize，进程实际可执行文件为远端插件内置 Codex。
- 移除链接后重新连接。管理扩展仍能检查环境，官方扩展报告 Failed to spawn，
  没有自动选择内置程序。仅检查扩展激活结果会漏报此故障。
- 在相同远端 PATH 提供 V2 两个命令，使用 vscode_probe.seeded_session
  和回环模型。网关观察到 initialize、config/read、thread/list 及预置线程 ID。

同一 Linux 用户下的真实 SSH 连接，未覆盖不同机器、自动部署、远端确认对话框、
真实模型投递和审批。退出后已关闭临时服务并删除密钥。

### VS Code 0.2.0 Local 自动安装

在有 Python、pip 和 vsce 的构建环境执行 `sh vscode/package.sh`。使用前述扩展实验环境，
设置 LAB_AUTO_INSTALL=1，运行 `xvfb-run -a python experiments/vscode_extension.py build/interrupt-mcp-0.2.0.vsix`。
Linux 隔离用户目录、PATH 仅含 /usr/bin:/bin，系统 Python 3.14 无 pip 和 ensurepip。
真实 VSIX 启动后自动创建单独的虚拟环境并登记 interrupt-local。按配置原样启动 stdio，
初始化成功，返回 channel_open、event_wait、run_start、run_get、run_stop。
再次运行安装脚本返回 ready。设置 LAB_CODEX 和 LAB_INTERRUPT 后执行 node --test vscode/test.js，
验证同名禁用条目原样保留，未创建虚拟环境。关闭开关的常规 VSIX 安装实验通过。
本轮未做远程自动安装和其他系统安装验收。

### VS Code 0.3.0 安装模式和重新初始化

默认 autoInstall=false、installMode=local、autoReload=false，均为 machine 作用域。
在上述 Linux 实验中设置 LAB_AUTO_RELOAD=1（可用 LAB_PIP_CACHE 指向独立的 pip 缓存副本）。
运行 experiments/vscode_extension.py，传入 build/interrupt-mcp-0.3.0.vsix。
按真实窗口的扩展宿主日志检查两次激活，等待 10 秒确认未产生第三次激活，
再按登记的 stdio 命令检查五个工具。未保存文档、安装已就绪和 Full 尚未接入时
不自动重载的分支由 Node 测试覆盖。窗口重载不能保证保留所有运行中的会话。

Linux Full 安装器单独使用临时 HOME、INTERRUPT_V2_HOME 和 CODEX_HOME，
系统用户管理器使用实际 XDG_CONFIG_HOME，临时 PATH 含私有 ~/.local/bin。
执行 python3 -I vscode/install.py CODEX full，首次 installed，重复 ready，
interrupt-codex --version 成功，两个服务均 ready。用该环境的 interrupt disable full --drain
排空并清理注册，再执行安装检查得到 stopped。未修改全局编辑器入口。此实验没有
覆盖远端 Full 自动安装、Windows 和 macOS，或真实业务切换。

### 0.3.1 三平台 VS Code 扩展宿主

[真实 VS Code 矩阵](https://github.com/Fanby1/interrupt-mcp/actions/runs/52712148415)
在 Ubuntu x64、macOS arm64 和 Windows x64 分别打包 VSIX，安装官方 openai.chatgpt
和本扩展。三端实测均为 VS Code 1.151.1、Codex 26.1218.102019。在隔离的用户数据、
扩展目录和 CODEX_HOME 下，真实扩展宿主发现 Codex 二进制，自动登记 interrupt-local，
并成功激活官方扩展。此处检查注册条目和扩展激活，不推断模型已自主调用工具。

首次实验发现插件内置 CLI 在 macOS 和 Windows 上的目录前缀为 macos 和 windows。
0.3.1 按官方布局发现文件，并保留 darwin 和 win32 路径查找。
macOS 测试工具也已改为在旧版 Electron 路径不存在时读取 CFBundleExecutable。
测试入口为 .github/workflows/vscode-host.yml。后续运行使用当时的稳定版 VS Code
和 Marketplace 提供的官方扩展，可在日志查阅实际版本。

本矩阵不覆盖真实账号、Full 在桌面端重新接回与审批、跨主机 SSH、WSL 或容器。
自动重载次数仍由 Linux 的独立 Xvfb 实验检查。

[同一提交的三平台安装器与后端回归](https://github.com/Fanby1/interrupt-mcp/actions/runs/52712148367)
另行解包各平台 VSIX，以真实 Codex CLI 检查重复安装、保留无关配置、原生服务启动、
排空和停用后不自动重启。通过 stdio 初始化列出 Local 5 个、Full 8 个工具。
Windows 跳过仅适用于 Unix 原生符号链接的 Node 测试。入口为 experiments/vsix_platform.py。
