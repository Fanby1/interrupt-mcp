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
