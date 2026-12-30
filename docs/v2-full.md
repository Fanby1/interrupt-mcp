# Full 隔离试运行

这个版本可以在独立目录中安装两个用户级服务。服务就绪只表示受管任务和内部连接可以使用。正式客户端路由保持原状，未验证的线程绑定、自动审批和 Goal 激活不会开放。暂时不要替换旧的 MCP 配置。

## 独立安装

按 [Local 安装说明](v2-local.md) 创建单独的 Python 环境。使用已安装包的 interrupt 命令。以下命令中的 PROFILE 和 CODEX 替换成用户私有目录与 Codex 原生可执行文件的绝对路径。Linux、macOS 的目录权限为 0700。Windows 选择本人账户下不共享的目录。安装期间保持 Python 环境和 Codex 路径可用。

```sh
interrupt --home PROFILE doctor --mode full
interrupt --home PROFILE enable full --codex CODEX
interrupt --home PROFILE status --json
interrupt --home PROFILE doctor --mode full
```

Linux 使用用户 systemd 单元，macOS 使用 GUI 会话内的 LaunchAgent，Windows 使用当前用户的计划任务。Session 采用独立的 PROFILE/codex。初次启动一般没有登录，doctor 将显示 account_identifiable 为 false。独立配置不复制账号凭据。

## 试用

以 `interrupt --home PROFILE mcp --mode full` 在隔离测试客户端中启动 stdio。可先运行 demo 并读取事件。受管任务通过独立系统任务启动。仅当目标已经在同一个 Session 里验证后，才可通过 `interrupt --home PROFILE bind THREAD_ID` 生成绑定。用户提供的线程 ID 本身不足以授权跨后端投递。

```sh
interrupt --home PROFILE runs list
interrupt --home PROFILE watches list
interrupt --home PROFILE deliveries list
```

列表默认最多 100 行，排查时结合 status 的未完成计数。请勿把运行目录或 endpoint 文件上传为日志。

## 维护和退出

- `maintenance draining` 拒绝新任务与订阅，继续已有工作。长时间等待事件的订阅可能使排空一直无法结束。
- `maintenance paused` 另行阻止新的投递提交和待启动任务领取。已发送请求仍需核对。此命令不终止 Worker。
- `maintenance open` 在核对完目标和积压后恢复接收。维护状态会跨重启保存。
- `disable full` 默认在存在未决工作时拒绝卸载。可指定 `--drain` 进入排空后再检查，或指定 `--pause` 保留积压并停用服务。活跃线程另行检查，未确认空闲时不能直接停机。

所有命令都使用相同的 `interrupt --home PROFILE` 前缀。停用后保留数据与维护状态。再次启用时检查返回的 gate，核实无误后显式恢复 open。对于未退出的 Worker，保留其引用的安装目录。停机前停止从客户端发起新的回合，当前线程检查尚不能排除检查后恰好新建回合的竞态。

## 手动升级两个 v2 服务

此流程只管理隔离的 v2 服务对。不要在旧版正式环境中运行。管理入口来自独立、固定的安装环境，其中需要支持 --python 的 pip。保留这个环境和运行中任务引用的所有版本目录。使用可信来源的本地 wheel，暂存会安装依赖并导入其中的 Python 模块。包摘要是追踪信息，不能证明来源可信。

1. 执行 `interrupt --home PROFILE stage WHEEL`，记录返回的 release。此时不停止服务。
2. 检查 status、doctor 和 deliveries list，暂停客户端发起的新回合。检查线程状态和开始替换之间仍有竞态。未完成投递、正在启动的任务或忙碌线程会阻止正常切换。已独立运行的 Worker 可以继续执行。
3. 执行 `interrupt --home PROFILE upgrade RELEASE`。执行器核对当前服务身份、控制协议和数据库版本，暂停新工作，创建经完整性检查的控制库副本，然后停止两个服务、以新解释器重新注册。客户端连接会短暂断开，需要重新连接。
4. 核对服务解释器、后端稳定身份与维护状态后恢复原有接收策略。再次执行 status 和 doctor。保留原有数据、运行目录及服务之前的解释器。
5. 若需切回上一版本，执行 `interrupt --home PROFILE rollback`。执行同样的前置检查，使用当前数据库。不会回放旧快照。
6. 如果管理进程意外退出并留下 switch.json，先保留日志和状态，再执行 `interrupt --home PROFILE recover`。停止服务前只恢复原接收策略，替换期间恢复原版本，提交之后只继续验证和启用候选版本。身份无法核实时保留维护状态，不能强行删除日志。

数据库结构或协议不兼容的更新会被拒绝。暂存过程会保留安装目录，不自动清理。业务事件和 Worker 结果独立于 control.sqlite，不能用单份控制库备份代替完整的数据目录。

## 连接测试客户端

Session 在启动本机 Codex 时通过命令行配置独立的 Full MCP，避免修改已有客户端的全局注册。当前接入点如下。

- `interrupt --home PROFILE connect` 启动与该服务匹配的原生 Codex 终端，使用当前 Session 的认证地址。重连既有线程使用 `connect resume THREAD_ID`。请只在自己的交互终端中登录，勿发送凭据或终端环境。
- `interrupt --home PROFILE bridge` 为一个 App Server stdio 客户端提供独立 WebSocket 连接。每行一条协议消息，双向保留 ID。后端断开时退出，不重发请求。该入口使用 App Server 协议，不能当成 MCP stdio 入口。
- `interrupt --home PROFILE mcp --mode full` 供直接使用 MCP 的客户端注册。当前只支持 notify 动作，绑定必须由已验证的 Session 确认。没有可验证身份时仍可使用本地事件和受管任务。

升级时已有客户端可能断线，重新执行 connect 或重启对应的适配器。尚未完成 VS Code 和 Desktop 正式配置切换，也没有自动接管旧版线程。

## 选择第三方模型提供商

v2 支持显式选择独立的 Responses API 提供商。默认仍使用 ChatGPT 的用户与工作区身份。自定义模式不要求登录 ChatGPT，也不会在账户验证失败时自动启用。

在未启动服务的独立 PROFILE 中执行以下命令。CONFIG 是本机已有 Codex config.toml 的绝对路径。

```sh
interrupt --home PROFILE provider --config CONFIG
interrupt --home PROFILE enable full --codex CODEX
interrupt --home PROFILE doctor --mode full
```

确认 identity_source 为 provider_profile、binding_available 为 true。account_identifiable 只表示 ChatGPT 账户核对结果。第三方模式用显式选择的本地配置代替 ChatGPT 账号边界，核对后端 ID、提供商、HTTPS 地址、配置代次和目标线程的 modelProvider。无法识别提供商在同一份凭据背后自行进行的账户重映射。使用独立可信的本机用户环境。

配置需要设置 model、model_provider 以及对应的 model_providers 表。支持 wire_api 为 responses，requires_openai_auth 为 false，凭据由 experimental_bearer_token 或服务环境中的 env_key 提供。可配置 http_headers 或 env_http_headers。只支持 HTTPS，无内嵌用户名、查询串和片段。未支持的选项会造成显式错误。系统服务不一定继承终端的环境变量。

Session 从原配置读取当前选中的提供商。凭据通过子进程环境交给 Codex，不写入注册命令或 provider.json。该目录仅保存源路径、随机配置代次和带密钥的变化校验信息。不要共享运行目录、进程环境或原配置。变更地址、密钥或请求头后，原绑定受阻。重新选择会产生新的配置代次，旧订阅不会偷偷转移。使用隔离配置验证新绑定后再切换。

## 核对不确定投递

先运行 `deliveries list` 和 `deliveries inspect ID` 查看状态、线程、事件序号、最近 50 条记录和 revision。以下操作只在 blocked 或 uncertain 状态下接受，所有命令前面加上 `interrupt --home PROFILE`。

- `deliveries recheck ID --revision N` 重新核对原回合。提交前身份阻塞的任务在身份重新验证后可以继续排队。已提交但结果未知的任务只查证据。
- `deliveries associate ID --revision N --turn-id TURN` 只接受同一目标和完全匹配的原始输入。无法确认时继续保留未决状态。
- `deliveries abandon ID --revision N` 放弃本条未决投递，解除同线程队列阻塞。不会撤销已经发生的外部操作。
- `deliveries resend ID --revision N --accept-duplicate-risk` 仅用于明确接受重复执行风险的 uncertain 记录。使用新标记，保留旧输入和决策记录。服务维护期间拒绝重发。

每次操作后重新读取 revision。过期的决策将被拒绝。人工处理接口不暴露为 MCP 工具。

## 切换前盘点与数据保留

`interrupt preflight` 在 Linux 主机上只读检查默认 v1 订阅库、用户级独立单元和共享后端的已加载线程。只报告计数，不显示事件载荷和线程正文。存在待处理订阅、回执、活动单元、忙碌线程或无法核实的状态时退出码为 2。snapshot_idle 只描述采样时刻，正式切换仍需冻结新工作并复查。它不会切换客户端或停止任何服务。

受管 Worker 日志保留 worker.log 和 worker.log.1 两段，每段不超过 4 MiB。写日志失败时继续排空管道并在结果中记录问题。Local 直接启动的子进程不使用此 Runner。

清理需要 Delivery 在线，以下命令使用相同的 `interrupt --home PROFILE` 前缀。

1. 确认所有外部发布者已经退出，执行 `seal CHANNEL_ID` 永久封存通道。不能封存仍有未结束受管任务、订阅或未决投递的通道。封存后可回读，不能追加或注册新订阅。
2. `prune --dry-run` 预览最多 100 个候选通道，不删除任何数据。
3. `prune --channel CHANNEL_ID` 复查引用后删除该通道事件库，清空控制库内关联的投递输入及任务参数快照。保留封存标记、去重和审计记录。之后 event_wait 返回 gone。日志、备份、任务目录及其他文件不在删除范围内。操作不可撤销。

### 实验性 IDE 启动器与切换保护

VS Code 统一使用命令名。先在每个扩展宿主安装 V2，确认扩展进程的 PATH 能从可信安装目录找到 interrupt-codex。不要把当前目录或项目目录加入搜索路径。只在隔离实例中验证以下用户设置，未安装启动器的宿主会启动失败。

```json
{"chatgpt.cliExecutable": "interrupt-codex"}
```

每个宿主独立登记原生 Codex 的绝对路径。插件更新导致路径变化时重新登记。默认使用与 interrupt 相同的用户状态目录。若使用自定义目录，在扩展宿主启动前将 INTERRUPT_V2_HOME 设为与管理命令一致的绝对路径。

```sh
interrupt vscode-native --codex /absolute/path/to/codex
```

没有 Full 注册时，启动器使用已登记的原生程序和原有参数。关闭该宿主的客户端后，可用以下命令启用共享服务。

```sh
interrupt enable full --codex /absolute/path/to/codex --vscode
```

Full 注册优先。未启用 VS Code 支持、服务中断、维护或启动失败时不会自动改为原生执行。按维护流程关闭客户端并完成 `interrupt disable full --drain` 后，下次启动使用已登记的原生程序。两种模式不迁移线程。恢复插件默认入口只需删除该用户设置。此设置属于 application，远端不能单独覆盖，同一宿主的多个连接默认共用选择。

在隔离的编辑器进程中设置 INTERRUPT_V2_HOME 为绝对路径，使用安装环境中的 interrupt-codex（Windows 为 interrupt-codex.exe）作为实验 CLI。默认支持版本查询、app-server 和 app-server --analytics-default-enabled。使用独立测试目录执行 `interrupt --home PROFILE enable full --codex CODEX --vscode` 时，Session 还会启用实测扩展指定的 code_mode_host 和 windows_sandbox_service 两项功能。启动器只接受已验证的这一组额外参数。该选项会影响此 Session 下所有客户端。请保留日常配置。

新版 connect、bridge 和该启动器的协议连接共同持有安装器共享锁。先关闭这些客户端再升级或停用。安装器占用期间拒绝新连接，存在未完成的 switch.json 时先 recover。安装器逐页检查已加载线程。该保护仅覆盖使用新版入口且启动器存活的连接，旧客户端、绕过入口的直接连接或启动器异常退出后残留的子进程仍需手工确认断开。

### 交互线程与审批

新版 Session 为 connect、bridge 和 interrupt-codex 提供独立认证的交互入口。不同线程可并行。一个线程同时只允许一个交互连接持有，第二个客户端必须等原连接退出，或确认取消订阅成功后再按 ID 接回。按路径或历史重建的接回请求不受支持。后台投递不代答用户批准。旧版 Session 不支持此入口，需配套使用新版客户端与服务。原生内部连接不适合作为客户端入口。

### Linux v1 切换前演练

先执行 `interrupt preflight`。只读盘点会检查待办、投递回执、独立任务单元、忙碌线程及空闲线程上仍在运行的 Goal。缺少必要的数据源或无法检查时保留阻塞状态。

在维护窗口执行 `interrupt preflight --rehearse`。首次盘点有阻塞项时返回 2，freeze_attempted 为 false。只有初检空闲时才短暂独占 v1 更新锁、公共路由入口、工作登记目录和订阅库写事务，再从私有后端复查。复查期间新请求可能收到可重试的维护错误。结束时回滚空事务、释放锁，服务与配置均保持原样。

rehearsed_idle 只描述锁内复查结果。命令结束后旧入口会重新接收工作。已在运行的旧 MCP 进程未加载新增的目录锁，正式切换前仍需退出这些旧客户端并在锁内重新核对。外部自行启动的进程和绕过路由的直接连接不受保护。不得根据一次演练自动停用旧服务。

`interrupt preflight --receipts` 会额外查询默认 v1 后端的回合历史，在内存中按线程与回合 ID 精确匹配。只输出状态计数，不记录消息内容。每次最多核对 50 条，每条最多查询 15 页、每页 10 轮。interrupted 或 failed 表示已接收但未正常完成，不能据此推断没有副作用。unknown 表示未找到或状态无法识别，uninspected 包括其他后端、无回合 ID 或超出核对上限的记录。诊断不会重发、清除订阅或激活 Goal，已有回执仍须核对。

### 后台回合等待人工处理

`status` 的 delivery.action_required 汇总等待审批和等待输入的投递。用 `deliveries list` 查看优先列出的待处理记录，按 thread_id 在原客户端接回，或使用同一 profile 的 `connect resume THREAD_ID`。核实命令、工作目录和权限后自行决定。后台不会代为批准。若已有交互客户端持有线程，请在该客户端处理。

`watch_get` 和 `deliveries inspect ID` 保持 tracking 状态，并在后端报告等待时附带 action_required，值为 waiting_on_approval 或 waiting_on_input。等待不算投递失败，不会重复发送。completed 仅表示回合正常结束，拒绝命令后模型也可以正常结束回合。已追加到现有回合的 steer 仅跟踪至 accepted。

### 在本机记录终端验证结果

在仓库根目录使用当前 v2 安装的 Python。实验依赖按系统单独安装，Linux 和 macOS 使用 pexpect，Windows 使用 pywinpty。将环境变量 LAB_CODEX 指向与目标 Session 匹配的原生 Codex 可执行文件。运行以下命令，PROFILE 替换为要记录结果的私有 v2 目录。

```sh
python experiments/unattended_probe.py --tui --record-home PROFILE
interrupt --home PROFILE doctor --mode full
```

自检在一次性目录启动独立服务、终端与本地固定应答，不使用目标 profile 的聊天记录或模型凭据。仅把验证结果写入 PROFILE/terminal-probe.json。重测开始后旧通过结果失效。测试失败或中断会保留 incomplete。doctor 的 clients.terminal.state 为 verified_in_isolation 表示当前平台、Python、关键依赖、新版代码、Codex 二进制摘要与运行中的服务匹配这次隔离实验。启用 --vscode 的模式未纳入此实验。stale 或 unmatched 需要检查版本和启动模式。结果供诊断使用，不授予投递权限，不证明真实账号、IDE、Desktop 或自动恢复 Goal 的可用性。

### 异常退出后的恢复

Delivery 报告 recovering 时仅接受健康检查。它先核对已发起任务的证据，启动文件监听或降级为轮询，再完成首次订阅补扫。随后恢复排队任务与新的请求。可使用 `status` 检查 gate、last_scan 和 degraded。暂停状态跨进程重启保留。

在 `runs list` 中，running 需要 Runner 与 Worker 的进程身份和创建时间都匹配。进程退出但结果尚未写入时可能短暂报告 unknown 和 awaiting_result，稍后会复查。身份冲突、无法确认启动或结果状态与退出码矛盾时，保留任务目录和日志，不会因缺少可靠证据而自动重跑。不要仅凭旧 PID 终止进程。

Windows 的两个常驻计划任务采用当前用户登录触发和每分钟一次的重复触发。实例已运行时系统忽略重复启动。若只在任务管理器中结束服务进程，它可能在下一次触发时恢复。需要停用时请使用 `interrupt --home PROFILE disable full` 并检查返回状态。一次性 Worker 不使用周期触发。已按早期实验版本注册的任务需在安全维护窗口重新注册，更新代码本身不会重写已有任务。

### 换版中断时的处理

升级、回退和恢复使用同一个安装锁。管理端会核对磁盘控制库版本、备份版本和完整性，并在恢复接收前复查两个服务的解释器、后端身份和接收策略。普通 maintenance 命令无法绕过尚未结束的切换。控制库缺失、版本不符或恢复时服务身份不符时，保留已有切换日志供排查。

出现 switch.json 时先检查 status，使用原管理环境执行 `interrupt --home PROFILE recover`。如果已提交新版且接收策略已生效，恢复将保留此后接收的任务，继续完成新版登记。不要删除日志、手动覆盖控制库或重新发送已受理的请求。

### 从 Linux v1 准备切换

在独立私有目录中选定提供商并完成本机终端实验后，使用以下命令。不要把旧数据目录当作 PROFILE。

```sh
interrupt --home PROFILE enable full --paused --codex CODEX
interrupt --home PROFILE cutover prepare
interrupt --home PROFILE cutover check
```

--paused 在注册第一个系统服务前就把 Delivery 设为暂停，阻止自动领取和提交。该选项不禁止显式连接终端。准备期间保持候选环境空闲。检查只接受身份可验证、未加载线程、无未决工作的暂停候选服务。

prepare 在候选目录保存 cutover-plan.json。记录已识别的旧 MCP 命令和脚本路径、启动入口和服务文件摘要、系统服务状态、候选版本与后端身份。不会复制整份 Codex 配置、模型密钥或对话。check 对照快照重新盘点，没有快照或检测到变化时拒绝继续。重复 prepare 不覆盖原快照。该文件用于核对，不能代替原配置，仍须保留原文件和旧程序。

存在未验证的旧客户端、旧任务、订阅或回执时退出码为 2。即使结果为 snapshot_idle 也不会停服务或改写路由，正式切换需要在维护窗口持锁复查。当前仅识别默认 Linux 用户级入口，外部脚本、远程客户端和自定义配置须另行检查。暂时结束演练可用 `disable full --pause`，保留候选数据与暂停策略。

### 切换计划的锁内演练

准备好计划后，在维护窗口运行 `interrupt --home PROFILE cutover rehearse`。先检查原计划、候选服务身份和接收状态、客户端验证记录、旧任务与回执，同时确认 MCP 注册格式、终端软链接和 systemd 单元能按原样恢复。任一条件不满足时退出码为 2，freeze_attempted 为 false，旧入口不冻结。

演练全程持有候选安装锁。只有初检通过时才额外获取旧更新锁、路由锁、工作登记目录锁和订阅库空写事务，重新读取服务与配置并从私有后端复查线程。在此期间旧客户端可能收到短暂维护错误。结果为 rehearsed_idle 时各锁已释放，旧系统继续正常接收工作。此命令不会启动切换、改写入口或自动关闭客户端。它不能替代正式切换时的锁内复查。

### Linux 终端和 Desktop 入口切换与恢复

适用于通过本机验收的默认终端入口，以及同时使用已知 Linux Desktop 共享入口的 v1 安装。使用固定版本的独立 v2 管理环境。旧 VS Code 共享入口仍被拦截。切换不迁移旧线程、任务、订阅和历史。使用新版时从新线程开始。保留旧程序、服务文件、数据和所有候选目录。

有 Desktop 时，需在同一候选目录用内置 Codex 完成终端和 Desktop 两种验收。只支持单一 Exec、通过 /usr/bin/env 指定 codex-desktop-shared、以 /usr/bin/chatgpt %U 启动的用户级普通文件。候选路径仅支持 ASCII 字母、数字及 / . _ -。应用使用独立数据目录，首次打开需重新完成引导。旧线程深链不会迁移。切换会保存 Exec、模式和文件摘要，核对原适配器及候选启动器。外部改动导致恢复中止时保留日志。切换和回退期间禁止同时编辑入口或重启应用，文件核对与替换之间仍存在竞态。

先执行 prepare、check 和 rehearse。安排维护窗口，退出连接旧服务或候选服务的客户端、MCP 进程和可能改写配置的编辑器，暂停外部启动脚本。--clients-closed 表示操作者已核实这一点。程序会检查已知套接字和 Python MCP 命令行，无法发现全部自定义客户端，也无法阻止外部程序绕过锁重新启动。存在阻塞项时不要执行切换。

```sh
interrupt --home PROFILE cutover apply --clients-closed
```

命令重新盘点并持锁复查。只有匹配已保存的切换计划、终端证据有效、服务身份正常且无未决工作时才停用旧服务和定时器、替换 MCP 注册、终端软链接及计划中的 Desktop 入口。返回 active 后，原 interrupt-server 启动器仅支持 connect 和 connect THREAD_ID，线程 ID 必须属于新版。后续维护使用独立的 interrupt 命令。active-route.json 存在时固定当前服务版本和提供商，直接换版、禁用和重新选择提供商会被拒绝。

如果管理器中断，在同一用户、环境和 PROFILE 下保持客户端关闭，执行以下命令。它只处理 offline.json，v2 包换版使用单独的 recover 命令。

```sh
interrupt --home PROFILE cutover recover --clients-closed
```

提交前恢复旧入口，提交后继续启用新版。明确回退过程中断时继续回退。身份、文件或待办发生变化时保留日志，先排查冲突。不要手动删除日志、恢复数据库快照或重放请求。

**显式回退**需要停止新工作并等待已提交工作结束。仍有未决结果时先核对投递及审批，在维护窗口关闭全部客户端，确保候选未加载线程。按顺序执行前四条命令，检查 review 返回的全部任务、订阅和投递清单以及外部效果。只有明确接受回退时才将本次 review 字段的值代入最后一条命令。

```sh
interrupt --home PROFILE maintenance draining
interrupt --home PROFILE status
interrupt --home PROFILE maintenance paused
interrupt --home PROFILE cutover review
interrupt --home PROFILE cutover return --clients-closed --review REVIEW_ID
```

清单、切换批次或身份变化会阻止回退。返回 restored 后旧入口重新可用，候选保留暂停状态与所有数据。用户会话运行时目录、原服务文件、锁和旧依赖必须保持可用。机器重启、注销或人工修改服务后的恢复尚未验证。

## Linux Desktop 独立入口

仅用于独立候选环境。使用安装了当前版本的虚拟环境，在新的私有 PROFILE 中选择模型提供商并启用 Full。Session 必须使用 Desktop 自带的 Codex。同一候选的终端也会使用该二进制。不要替换现有服务的 Codex。

```sh
interrupt --home PROFILE enable full --codex /usr/lib/chatgpt/resources/codex
interrupt --home PROFILE desktop
interrupt --home PROFILE desktop THREAD_ID
```

后两条分别打开界面和接回指定 UUID。使用 PROFILE/desktop 保存界面数据，PROFILE/codex 保存 Codex 配置，启动期间持有客户端共享锁。退出应用后再执行升级。该入口不修改 .desktop 文件，不接管旧线程。仅验证过 Linux Desktop 26.1117.41037 的共享 App Server 协议。应用专属 IPC 工具未启用。遇到未知启动参数会拒绝连接，避免意外启动第二个写入者。

## Linux 图形客户端验收记录

用安装候选版本的 Python 在可交互的独立显示器上执行。按[验收步骤](v2-validation.md)输入 warmup gui 并拒绝临时权限或命令。两个命令对应不同 Session 模式，分别选用匹配的候选目录。

```sh
python experiments/desktop_roundtrip.py --record-home DESKTOP_PROFILE
python experiments/desktop_roundtrip.py --vscode --record-home IDE_PROFILE
```

Desktop 使用应用自带的 Codex 和普通 Session。VS Code 需要 enable full --vscode，设置 LAB_CODEX 和 LAB_EXTENSION 为原生程序与扩展目录的绝对路径。当前只接受 ~/.vscode/extensions 下唯一的 openai.chatgpt-*-linux-x64 安装。测试使用一次性配置和回环模型，目标目录仅写入 desktop-probe.json 或 vscode-probe.json。重测开始后原结果失效。

运行 `interrupt --home PROFILE doctor` 查看 clients。verified_in_isolation 表示该客户端在隔离配置中接回原线程并拒绝审批，当前 Codex、适配器、客户端关键文件、系统环境、服务构建和启动模式匹配。检查 VS Code 时会读取整个扩展目录计算摘要。incomplete 表示测试未完成，stale 表示文件或环境变化，unmatched 表示服务或模式不匹配。缺少文件或安装无法识别时可能显示 unavailable。记录不证明实际账号、Desktop IPC、默认启动入口或多个客户端同时共用同一配置已经验收。不支持的入口会返回 desktop_route_unsupported 或 vscode_route_unsupported。
