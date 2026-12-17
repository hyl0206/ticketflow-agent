# TicketFlow Copilot

企业 IT 报障与工单跟进 Agent。员工可以用自然语言查进度、找旧单、检索排障手册。身份和工单状态来自 [TicketFlow Java 后端](https://github.com/hyl0206/ticketflow/tree/470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30)。新建工单必须由员工核对草稿并独立确认。

**Python 3.12 · FastAPI · LangGraph · OpenAI Responses API · SQLite · HTTPX**

[快速运行](#快速运行) · [架构](docs/ARCHITECTURE.md) · [评测](docs/EVALUATION.md) · [联调](docs/RUNBOOK.md) · [已知限制](docs/REVIEW.md)

## 重试会多建一张工单吗？

> 上次 VPN 又出问题了，别重复建单。

系统需要处理两种不同的重复。

- **重复报修**。先查本人的旧单，区分「掉线」和「登录失败」，再根据状态决定跟进、提示重开或拟单。
- **重复提交**。员工双击确认，或者 Java 已提交但回执丢失时，同一份确认只能产生一张工单。

在隔离的 Java D20 环境中，同时发起两次确认，并让测试代理丢弃首次成功响应。两次 POST 返回同一工单 `#3044`，数据库只新增一条工单记录。

<picture>
  <source media="(max-width: 650px)" srcset="docs/diagrams/replay-small.svg">
  <img src="docs/diagrams/replay.svg" alt="Java D20 隔离联调。首次 201 丢失，原键重试得到 200，仍为工单 3044。工单、审计、Outbox 和幂等记录各增加一条。">
</picture>

[原始记录与数据库增量](docs/evidence/final/check_delivery.json) · [Python 条件更新](src/ticketflow_agent/approvals.py#L167-L211) · [Java 事务与重放](https://github.com/hyl0206/ticketflow/blob/470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30/src/main/java/com/ticketflow/creation/CreationTransactions.java#L50-L97)

## 快速运行

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后执行以下命令。首次安装依赖需要网络。演示使用本地规则规划器、合成账号和模拟 Java 服务，无需 API Key、Docker 或数据库。

```bash
git clone https://github.com/hyl0206/ticketflow-agent.git
cd ticketflow-agent
uv run --locked ticketflow-agent demo --lost-response
```

演示会查出两张 VPN 旧单。员工选中已关闭的登录故障单，说明已经校时换码。助手引用 [KB-01](src/ticketflow_agent/kb/sop-seed.md)，跳过已尝试的步骤，展示 HIGH 优先级草稿。脚本模拟员工确认和丢响应，最后核对两次请求的键与正文。

```text
核对 › 创建请求 2 次，新增工单 1 张。
```

<details>
<summary>手动对话，比较批准与取消</summary>

```bash
# 终端一
uv run --locked ticketflow-agent serve --demo

# 终端二
uv run --locked ticketflow-agent chat --sid vpn
```

依次发送以下两句。

1. 上次那个 VPN 问题又来了，别给我开重复单。
2. 登录那张。E101，提示验证码过期。已经校时，换了新验证码还是失败。查下手册，如果原来那张关了，就按 HIGH 报修。

看到草稿后，输入 `/approve` 或 `/cancel`。终端会向独立的确认接口发送决定。聊天消息里写「我确认」没有提交权限。也可在 [Swagger UI](http://127.0.0.1:17860/docs) 查看接口。演示数据随服务关闭清空。

</details>

## 从一次对话到一次写入

| 环节 | 关键约束 | 实现 |
|---|---|---|
| 身份 | 每次对话和审批都请求 `/api/auth/me`。查询限定本人，详情核对归属。记忆按用户与会话隔离。 | [身份核验](src/ticketflow_agent/client.py) |
| 规划 | LangGraph 按查询结果继续读、追问或结束。模型可调用 4 个只读工具，每条消息最多 4 次工具调用、8 次业务 GET，鉴权另计。 | [图编排](src/ticketflow_agent/workflow.py) |
| 引用 | BM25 检索 8 条 SOP，可选中文 fastText 向量回退。检查错误码、适用条件与停止条件，证据不足时拒绝给出操作步骤。 | [检索器](src/ticketflow_agent/retrieval.py) |
| 确认 | 图在预览处暂停。冻结标题、描述和优先级，5 分钟内有效。确认接口只收决定，改稿后旧预览失效。 | [预览校验](src/ticketflow_agent/creation.py) |
| 恢复 | SQLite 分开存储对话检查点和执行记录。首次发送后 2 分钟内最多再试一次。仍无法核实则保留 `UNKNOWN`，停止自动发送。 | [中断实验](docs/evidence/final/crash_delivery.json) |

[四个只读工具](docs/evidence/final/readonly-tools.json) · [OpenAPI](docs/evidence/final/openapi.json) · [LangGraph 状态图](docs/ARCHITECTURE.md#一条消息如何改变下一步)

## 评测结果

以下任务均使用**本地规则规划器和合成业务数据**。Java 组实际运行 Spring Boot、MySQL、Redis 和 RabbitMQ，部分故障由测试代理注入。[OpenAI 官方 SDK 适配器](src/ticketflow_agent/planner.py) 已做[模拟传输测试](tests/test_sdk_review.py)，尚未测量真实 GPT 的质量、时延或费用。

| 任务集 | 单轮规划 | 多步规划 |
|---|---:|---:|
| [模拟 Java 服务，正式回归](docs/evidence/final/offline/report.md) | 47/48 | 48/48 |
| [真实 Java D20，正式回归](docs/evidence/final/java/report.md) | 47/48 | 48/48 |
| [额外改写，模拟服务](docs/evidence/final/transfer/report.md) | 10/12 | 12/12 |

**多步规划的收益有多大？** [T02](eval/cases.jsonl#L14) 问「我想看看打印那个单到哪了」。单轮查到唯一候选后仍让员工选择，多步继续读详情，核对归属后回答「处理中」。在 D20 正式集上，多步平均每题的本地决策次数从 0.812 增至 1.812，只有这一题改变了结果。样本不足以证明普遍优势。

**为什么默认用 BM25？** 在 11 个有依据的手册问题中，BM25 首位命中 11 个，向量检索命中 10 个。换一组压力题，启用向量回退让正确引用从 3/4 提高到 4/4，但另有两条改写仍被过度拒答。[查看排名、引用与拒答对照](docs/evidence/m3/retrieval.md)

<details>
<summary>复跑测试、任务评测与轨迹核验</summary>

```bash
uv run --locked python -m scripts.verify_local
uv run --locked python -m eval.run --out var/run-01
uv run --locked python -m eval.report var/run-01
uv run --locked python -m scripts.audit_evidence
uv run --locked python -m scripts.build_tracebook
```

- [默认环境](docs/evidence/final/python-default.json) 233 项通过、1 项跳过。按[向量说明](docs/VECTORS.md)准备资源后，[完整测试](docs/evidence/final/python-suite.json) 234 项通过，语句覆盖率 93.49%。
- 回放请使用新输出目录。最后两条命令读取仓库内的归档记录，复算 [264 次任务](docs/evidence/final/audit.json)，并生成可离线打开的 `var/reading/TicketFlow-Traces.html`。
- 真实 Java 环境的建立、身份验证和故障注入见[实验手册](docs/RUNBOOK.md)。[同名会话并发读取](docs/READS.md)和 [Java 自有测试](docs/evidence/final/java-suite.json)分别统计。

</details>

## 适用边界

当前按单机、单工作进程设计。幂等保护以一次已确认的操作为单位。标题检索可能遗漏同义描述，两次独立确认仍可能创建相似工单。未知结果需要人工核实。接入生产数据前还需完善加密、保留期限和多副本恢复机制，详见[工程审查](docs/REVIEW.md)。
