# 同名会话下的并发读取实验

一位员工问「看看工单 #3050 的进度」，另一位在同名会话问「看看工单 #3053 的进度」。两人下一轮都只发「它现在什么状态？」。怎样同时验证对象没有串、没有复用旧状态、尾延迟有没有恶化？

这是一项补充实验，独立于 48 条任务回归。应用与测试代码仍为 `eval-v4`。使用 [固定脚本](../scripts/read_benchmark.py) 和真实 Uvicorn、Spring D20、MySQL 等隔离服务，不注入异常。状态查询走确定性路径，96 条计时消息的本地规划次数和模型请求数都为 0。

## 测量结果

| 同时发送的上限 | 消息 | 指代追问 | 工单和状态核对 | Java GET / POST | P50 毫秒 | P95 毫秒 | 观察到的消息数 / 秒 |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 48 | 24 | 48/48 | 96 / 0 | 72.036 | 87.850 | 12.96 |
| 4 | 48 | 24 | 48/48 | 96 / 0 | 71.065 | 112.358 | 35.83 |

数据见 [96 条观测明细](evidence/final/read-benchmark.json)。每一条都带独立运行编号和两个真实 Java 响应的追踪号，两个 GET 依次是本人认证和工单详情。测试程序比对本轮查询目标、返回文字中的唯一 ID、预期业务状态和实际 GET 操作序列。统计区间内没有发送建单请求。计时前由专用夹具注册合成身份、创建初始工单并推进到目标状态，这部分会真实写入实验库。

## 方法和限制

- 使用单个 Uvicorn 进程与本机 HTTPX 客户端，共用一个异步事件循环。Uvicorn 再经本机 TCP 访问专用 D20。打开本地审计与 SQLite 检查点。客户端计时从准备发送开始，到收到响应体结束。
- 预热 8 条消息，随后按并发上限 1、4、4、1 的顺序测四块。每块 3 批，每批 4 个对话，各有两轮。先按 A、B、A、B 顺序查 ID，再反向追问。A、B 使用同一对会话名，A 在两个会话里查询不同对象。每批换会话名。第二轮开始前等待本批第一轮全部完成。
- 单条延迟取两块合并后 48 个值的最近秩，P95 是从小到大第 46 项。吞吐用 48 除以两块实测墙钟时间之和。并发时请求时间有重叠，不能把各次耗时相加作分母。
- 两组的中位数接近。4 个在途请求时，等待网络、检查点等操作有重叠，单位时间内完成更多消息，但慢请求的尾部耗时增加。实验没有单独隔离 Java、SQLite、锁竞争或事件循环开销，不能据此给某个组件定责。
- 单台机器、低并发、短时、两位合成员工、同一种读取路径。没有流量爬坡、长稳压测、模型等待和真实员工行为，不能将结果写成生产 QPS 或系统服务等级。前文看见的是本次真实生成的工单 ID，重跑时会变化。

## 只读复算

在项目根目录运行。下列代码只读归档，无需启动任何服务。

```python
import json
import math
from pathlib import Path

report = json.loads(Path("docs/evidence/final/read-benchmark.json").read_text("utf8"))
for width in [1, 4]:
    runs = [b for b in report["blocks"] if b["in_flight"] == width]
    rows = [row for block in runs for row in block["observations"]]
    assert all(row["observed_ticket"] == row["expected_ticket"] for row in rows)
    assert all(len(row["get"]) == 2 and row["posts"] == 0 for row in rows)
    times = sorted(row["total_ms"] for row in rows)
    seconds = sum(block["wall_ms"] for block in runs) / 1000
    print(width, times[math.ceil(0.95 * len(times)) - 1], round(len(rows) / seconds, 2))
```

## 重新实验

先按[运行手册第 4 节](RUNBOOK.md)建立并检查专用栈。不要连接个人数据库或生产环境。一个批次只需下面一次命令，实验结束后按手册停止自己生成的栈。

```bash
uv run --locked python -m scripts.read_benchmark \
  --java ../ticketflow-d20 --private ../scratch/java/.tf-lab-agent.env \
  --out var/reads-01.json
```

## 如何解释结果

**并发 4 就是 4 个工作进程吗？** 这里只有一个 Uvicorn 进程，每批至多四个请求同时等待。并发等待并不保证 Python 字节码并行计算。

**同名会话不串读，为什么还要每轮查 Java？** 记忆只能告诉你在说哪张单，权限和状态都可能变化。必须再查当前身份和本人详情。实验里每个指代追问也都有两个不同的 Java 追踪号。

**单线程为什么能处理并发？** 协程在网络等待和异步检查点处交还事件循环。不同会话可以交错推进，同一会话有锁保护。短时同步 SQLite 操作和同一锁槽的碰撞仍会阻塞，单次实验无法估算极限容量。
