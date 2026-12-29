# 试用 Local

在实验分支的仓库根目录执行。使用单独的虚拟环境，避免改变现有服务的依赖。Python 需要 3.11 或更高版本。

Linux 和 macOS

```sh
python3 -m venv .venv-v2
.venv-v2/bin/python -m pip install .
.venv-v2/bin/interrupt init --mode local
```

Windows PowerShell

```powershell
py -3 -m venv .venv-v2
.\.venv-v2\Scripts\python.exe -m pip install .
.\.venv-v2\Scripts\interrupt.exe init --mode local
```

init 输出 home 和 mcp 参数数组。第一项是可执行文件，其余项是参数。在单独的 MCP 测试配置中按 stdio 接入，不替换现有 interrupt。若自定义 INTERRUPT_V2_HOME，初始化与启动服务时传入相同的绝对目录。Local 不会注册系统服务。

## 验证一次完整调用

1. 调用 run_start，传入 `{"job":"demo","params":{"receipt":"test-42"},"request_id":"demo-1"}`。
2. 将返回的 channel_id 传给 event_wait，设置 name 为 demo.ready、after 为 0。结果中的 payload 应包含原 receipt。
3. 使用 next_after 继续等待，超时不推进位置。重启 MCP 后仍可用原 channel_id 从 0 回读。run_get、run_stop 和启动请求去重只在原 MCP 实例内有效。

## 配置自己的任务

在 home 下创建 UTF-8 编码的 jobs.json。每个任务为固定参数数组，首项必须是绝对可执行路径。脚本由明确指定的解释器运行。demo 为保留任务。

```json
{"build":["/usr/bin/python3","/absolute/path/build.py"]}
```

参数经 INTERRUPT_PARAMS 环境变量传入，内容为 JSON。任务只继承有限环境，执行目录继承 MCP。以下代码可放入任务脚本。

```python
import json
import os
import subprocess

publish = json.loads(os.environ["INTERRUPT_PUBLISH"])
params = json.loads(os.environ["INTERRUPT_PARAMS"])
subprocess.run(
    [*publish, "build.finished", "finish-1"],
    input=json.dumps({"target": params.get("target")}).encode("utf-8"),
    check=True,
)
```

外部脚本可直接使用 channel_open 返回的 publish_argv 作为 publish。最后两个参数分别为事件名和本次逻辑事件的唯一标识。重试应复用相同标识和内容。发布器从 stdin 读取 UTF-8 JSON，规范化后上限 64 KiB，成功时输出 seq。保留发布描述引用的程序路径，直到所有使用它的任务完成。

Local 只对直接启动的子进程发停止请求，无法保证终止整个进程树。仅运行可信本机程序，目录和通道 ID 不构成同账户代码之间的安全隔离。
