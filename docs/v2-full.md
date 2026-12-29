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
