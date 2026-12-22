# TicketFlow Copilot

面向企业员工的 IT 报障助手。员工用自然语言查进度、找旧单、检索排障手册，核对草稿后再决定是否提交。[TicketFlow Java 服务](https://github.com/hyl0206/ticketflow)负责身份、工单状态与创建事务，Agent 负责多轮对话、工具调用和审批流程。

**Python 3.12 · FastAPI · LangGraph · OpenAI Responses API · SQLite · HTTPX**

[快速运行](#快速运行) · [工作流与源码](#工作流与源码) · [策略对照](#策略对照) · [写入与恢复](#写入与恢复) · [测试与复现](#测试与复现)

> 上次那个 VPN 问题又来了，别给我开重复单。

**报修前**，助手需要区分「登录失败」和「频繁掉线」，再查同类工单是否仍在处理。**提交后**，如果 Java 已经建单，客户端却没收到回执，助手需要取回原工单。

[混合策略](#策略对照)把明确报修的查重交给工作流，跨来源查询仍由规划器动态选工具。在离线对照中，多步与混合策略均通过 48/48 个任务，本地规划器调用从 87 次降至 30 次。[独立的 Java 联调](#写入与恢复)验证了丢失回执后两次提交只新增一张工单。

## 快速运行

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/) 后运行以下命令。首次安装依赖需要网络。演示使用合成账号、本地规则规划器和模拟 Java 服务，无需 API Key、Docker 或外部数据库。Windows PowerShell 下可先执行 `$env:PYTHONUTF8="1"`。

```bash
git clone https://github.com/hyl0206/ticketflow-agent.git
cd ticketflow-agent
uv run --locked ticketflow-agent demo --lost-response
```

助手先列出两张 VPN 旧单。员工选中登录故障，补充错误码 E101 和已尝试的步骤。助手读取旧单状态，重新查找同类工单，引用 [KB-01](src/ticketflow_agent/kb/sop-seed.md#kb-01-vpn-登录时一次性验证码过期)，再展示 HIGH 优先级草稿。脚本模拟员工确认，丢弃第一次成功回执，然后检查两次请求的键与正文是否相同，并输出核对结果。

```text
核对 › 创建请求 2 次，新增工单 1 张。
```

<details>
<summary>手动尝试改稿、批准和取消</summary>

```bash
# 终端一
uv run --locked ticketflow-agent serve --demo

# 终端二
uv run --locked ticketflow-agent chat --sid vpn
```

依次发送以下两条消息。

1. 上次那个 VPN 问题又来了，别给我开重复单。
2. 登录那张。E101，提示验证码过期。已经校时，换了新验证码还是失败。查下手册，如果原来那张关了，就按 HIGH 报修。

看到预览后，可以输入「把优先级改为 MEDIUM」。旧预览随即失效。输入 `/approve` 或 `/cancel` 会调用独立的审批接口。普通聊天消息里的「我确认」没有提交权限。可在 [Swagger UI](http://127.0.0.1:17860/docs) 查看接口。关闭演示服务会清空本次数据。

</details>

## 工作流与源码

模型只能选择 [4 个只读工具](src/ticketflow_agent/contracts.py#L90-L96)。每条消息最多执行 4 次工具调用和 8 次业务 GET，鉴权请求另计。写入只能由独立审批接口触发。

| 场景 | 系统如何决策 | 源码入口 |
|---|---|---|
| “上次那张单呢？” | 按用户和会话隔离候选，多个候选先澄清。每轮重新核验身份、目标与工单归属 | [会话与工具校验](src/ticketflow_agent/workflow.py) · [Java 客户端](src/ticketflow_agent/client.py) |
| “上次怎么处理的？现在又报 E202。” | 模型可按观察结果继续查历史和手册。日志若只有状态变更，回答会说明缺少维修依据 | [规划器](src/ticketflow_agent/planner.py) · [回答生成](src/ticketflow_agent/answers.py) |
| “这个错误该怎么处理？” | BM25 召回候选，可选中文 fastText 回退。按错误码、症状和停止条件校验引用，证据不足时拒绝给出操作步骤 | [检索器](src/ticketflow_agent/retrieval.py) · [版本化规则](src/ticketflow_agent/kb/sop-seed.policy.toml) |
| “旧单关了就再报修。” | 混合策略按需查详情、查本人同类单。活跃单引导跟进，已解决单提示重开，满足条件后才生成待确认预览 | [混合路由](src/ticketflow_agent/hybrid.py) · [预览条件](src/ticketflow_agent/creation.py#L93-L157) |

[架构与 LangGraph 状态图](docs/ARCHITECTURE.md) · [HTTP 接口定义](docs/evidence/final/openapi.json) · [审批边界测试](tests/test_hybrid_scope.py)

## 策略对照

### 为什么让程序负责查重？

[引入混合策略前的实验](docs/GPT.md)使用 `gpt-5.4-mini-2026-03-17` 和隔离的 [Java D20](https://github.com/hyl0206/ticketflow/tree/470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30) 测试了 48 个合成任务。单轮策略每条消息一次性选择工具，多步策略可以读取结果后再次规划。

| 历史 GPT 联调，每题各运行一次 | 单轮 | 多步 |
|---|---:|---:|
| 全部任务通过 | 39/48 | 37/48 |
| 其中实际调用模型的任务通过 | 27/36 | 25/36 |
| 工单与手册组合查询通过 | 3/6 | 5/6 |
| 带审批事件的任务实际进入审批 | 12/13 | 5/13 |
| 模型 API 请求总数 | 39 | 74 |

多步策略多完成了两道组合查询，但有 8 个审批场景未生成预览。以 [T20](eval/cases.jsonl#L32) 为例，助手查到手册后就结束了，未核实旧单与同类活跃单。系统拦住了写入，员工也没能完成报修。[逐题对照](docs/evidence/gpt/d20/paired.md) · [失败轨迹、延迟与费用](docs/GPT.md)

### 混合策略改变了什么？

`hybrid` 将明确报修的必要读取交给工作流，保留跨来源查询的动态规划。遇到词表外的故障对象，模型可以从用户原文提取关键词，程序再校验来源和查询范围。

| 新版离线回归，本地规则规划器 + 模拟 Java HTTP | 多步 | 混合 |
|---|---:|---:|
| 任务通过 | 48/48 | 48/48 |
| 经过规划器的任务 | 36/48 | 13/48 |
| 本地规划器调用总数 | 87 | 30 |
| 模拟建单 POST / 新增工单 | 11 / 6 | 11 / 6 |

另从中选取 13 个审批场景，模拟规划器跳过查询、直接拟单。多步组 13 次触发该故障，均未生成有效预览。混合组的这些请求由工作流直接处理，未调用故障规划器，13 个场景均按预期通过，涵盖取消、过期、撤权及回执丢失等情况。

**混合策略目前只完成了离线对照。** 本地规划器调用次数的变化不能换算成线上 Token、时延或费用降幅。演示默认使用 `hybrid`，连接 Java 时默认使用 `multi`，可设置环境变量 `STRATEGY=hybrid` 切换。[实验设计](docs/HYBRID.md) · [逐题结果与源码摘要](docs/evidence/hybrid/check.json) · [额外 12 个改写任务](docs/evidence/hybrid/transfer/report.md)

## 写入与恢复

LangGraph 检查点保存对话进度。另一个 SQLite 执行表保存预览快照、幂等键、尝试次数与回执。两者分开后，即使进程在 Java 提交后退出，恢复时仍可找回原请求。

1. **预览**　冻结标题、描述和优先级，5 分钟内有效。改稿后旧预览失效。
2. **确认**　重新核验身份和权限，通过条件更新领取执行权。Java 按用户、操作、幂等键和请求指纹判断是否重放。
3. **恢复**　遇到允许重试的故障，首次领取后 2 分钟内最多用原键和原文再试一次。结果仍不明确时记录 `UNKNOWN`，停止自动提交。

下图来自一次**模拟规划器 + 真实 Java D20** 的隔离联调。两次并发确认期间，测试代理丢弃了首次成功回执。重试取回工单 `#3044`，工单、审计、Outbox 与幂等记录各新增一条。

<picture>
  <source media="(max-width: 650px)" srcset="docs/diagrams/replay-small.svg">
  <img src="docs/diagrams/replay.svg" alt="Java 首次返回 201，代理丢弃回执。Agent 用相同幂等键重试，收到 200 和同一工单 3044。">
</picture>

[并发确认记录](docs/evidence/final/check_delivery.json) · [进程中断实验](docs/evidence/final/crash_delivery.json) · [Python 条件领取](src/ticketflow_agent/approvals.py#L167-L211) · [Java 事务重放](https://github.com/hyl0206/ticketflow/blob/470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30/src/main/java/com/ticketflow/creation/CreationTransactions.java#L36-L95)

## 测试与复现

以下命令不调用付费模型。复跑时请为 `--out` 指定新的文件名。

```bash
# 代码检查、类型检查、测试与覆盖率
uv run --locked python -m scripts.verify_local

# 多步与混合对照，包含提前结束规划的故障注入
uv run --locked python -m scripts.check_hybrid --out var/hybrid-check.json

# 只读核对历史 GPT 请求、用量、审批及数据库记录
uv run --locked python -m scripts.audit_online docs/evidence/gpt/d20
```

- **自动化测试**　默认安装通过 332 项，跳过 1 项预训练向量测试。按[向量准备说明](docs/VECTORS.md)加载资源后，[333 项测试通过，语句覆盖率 93.78%](docs/evidence/hybrid/python.json)。
- **检索复测**　8 条手册、28 个问题、6 种配置。[原实验](docs/evidence/m3/retrieval.md)中，BM25 在有依据的问题上首位命中 11/11，向量检索为 10/11，因此默认使用 BM25。向量回退在压力题中将正确引用从 3/4 提高到 4/4，仍未解决 U1、U2 的过度拒答。迁移检索规则后，[168 条结果](docs/evidence/hybrid/retrieval.json)与原实验一致。
- **进一步验证**　[运行与部署](docs/RUNBOOK.md) · [本地规则基线](docs/EVALUATION.md) · [同名会话并发读取](docs/READS.md) · [工程审查](docs/REVIEW.md)

## 适用边界

当前按单机、单工作进程设计。标题查重可能漏掉同义描述，幂等保护也只覆盖同一次已确认的操作。两次独立确认仍可能产生相似工单。未知结果需要人工核实。接入真实员工数据前还需补齐静态加密、数据保留策略和多副本恢复验证。
