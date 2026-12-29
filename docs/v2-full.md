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
