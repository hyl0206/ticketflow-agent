# 运行、部署与复现实验

在 `ticketflow-agent` 根目录执行命令。默认演示用合成账号和内存 HTTP 服务，依赖安装好后即可断网运行。验证 Java 的事务增量和同键重放需要单独启动 D20 实验栈。

[HTTP 契约](evidence/final/openapi.json) · [向量准备](VECTORS.md) · [架构](ARCHITECTURE.md) · [常见风险](REVIEW.md)

## 1. 选择运行方式

| 需要 | 使用方式 | 是否会写入真实 Java |
|---|---|---|
| 直接看到一轮重放 | `ticketflow-agent demo --lost-response` | 否，使用临时合成服务 |
| 手动多轮、取消、提交 | `serve --demo` 加 `chat` | 否，演示重启即清空 |
| 不想手动管理合成账号 | `python -m scripts.practice_java` | 是，在独占实验栈造数和提交 |
| 接入现有测试客户端 | `serve --java` | 是，使用显式配置的 Java 地址 |
| 核对归档结果 | `python -m scripts.audit_evidence` | 否，只读文件 |

本次验收环境使用 Python 3.12.14、uv 0.13.9、JDK 21、Docker 29.9.2、Compose 2.40.3。依赖版本由 `uv.lock` 管理。Python 应用不依赖 Java 源文件。向量资产只在向量模式、独立检索实验或相关测试中使用。

## 2. 源码安装

```bash
uv --version
uv sync --locked
uv run --locked python -V
uv run --locked ticketflow-agent demo --lost-response
uv run --locked python -m scripts.verify_local
```

默认安装可通过 233 项测试，另有一项需要[可选中文向量](VECTORS.md)。

若本机尚无解释器，先执行 `uv python install 3.12`。虚拟环境在 `.venv`。首次同步需要访问 Python 包源。网络受控的机器可使用组织认可的镜像及信任链，避免关闭证书校验。Windows PowerShell 同样支持上述 uv 命令。Windows 真实中间件的全量脚本建议使用 WSL，原生 Bash 脚本需要本机 Linux Docker socket。此次实际验收运行在 Linux。

## 3. 本地服务与 HTTP 契约

```bash
uv run --locked ticketflow-agent serve --demo
# 另开终端
curl -fsS http://127.0.0.1:17860/health
uv run --locked ticketflow-agent chat --sid vpn
```

服务监听本机回环，`/docs` 可查看交互契约，`/openapi.json` 可供客户端生成使用。健康接口展示进程、后端类型和模型配置，不代表所有下游服务就绪。演示服务接受公开的合成用户标识 `demo-A`。不要把演示服务暴露给其他人。

```bash
# 以下示例仅用于 serve --demo
curl -fsS http://127.0.0.1:17860/queries \
  -H 'Authorization: Bearer demo-A' \
  -H 'Content-Type: application/json' \
  -d '{"mode":"detail","ticket_id":104}'

curl -fsS http://127.0.0.1:17860/sessions/example/messages \
  -H 'Authorization: Bearer demo-A' \
  -H 'Content-Type: application/json' \
  -d '{"text":"我的门禁卡今天刷不开北门，按 HIGH 新建工单。"}'
```

| 接口 | 请求体 | 观察点 |
|---|---|---|
| `POST /queries` | `{"mode":"find","keyword":"VPN","page":1}` | 本人标题列表，不接收 creatorId |
| 同上 | `{"mode":"recent","ticket_id":101}` | 先验证本人详情，再核对重开时间 |
| 同上 | `{"page":1}` | 本人已到期首响风险当前页 |
| `POST /sessions/{sid}/messages` | `{"text":"登录那张"}` | 同一 sid 和身份可以继续。sid 限 1 至 64 个英数字、短横线和下划线 |
| `POST /approvals/{opaque_id}/decision` | `{"decision":"approve"}` 或 `{"decision":"cancel"}` | 仅使用本人最近一次有效预览的 approval_id，拒绝附加业务字段 |

预览回应包含 `outcome=pending`、`draft`、`approval_id` 和 `expires_at`。客户端只能在用户核对三字段后发送决定，不能把收到预览当作自动批准。审批路径包含临时标识，禁记路径、请求头和完整正文。终端的 `/approve` 与 `/cancel` 是受信客户端指令。通过聊天 API 发送同样文字不会提交。收到预览后再发普通消息会使原预览失效。

应用会拒绝未知字段、重复 JSON 键、异常 Unicode、POST 查询参数和超过 32 KiB 的请求。消息最多 2000 个字符。应用层的 401、403、422、429 和 503 要结合 outcome 处理。图内部的失败也可能以 HTTP 200 加业务 outcome 返回。成功必须以 `created` 或 `replayed` 及合法回执为准。

## 4. 建立专用 D20 实验栈

准备 Git、JDK 21、Python 3.12、Docker 和 Compose。以下展示在全新父目录中已有 `ticketflow-agent` 的情况。如果已有另一个 Java 工作区，保留它，使用新的兄弟目录。请勿把个人库、真实用户令牌或生产连接串交给测试脚本。

```bash
cd ..
git clone https://github.com/hyl0206/ticketflow.git ticketflow-d20
cd ticketflow-d20
git checkout --detach tfv2/D20
git rev-parse HEAD
sh ./mvnw -B -DskipTests package
mkdir -p ../scratch/java
chmod 700 ../scratch/java
LAB=../scratch/java/.tf-lab-agent.env
python3 scripts/stack.py init --file "$LAB" --port 18483
python3 scripts/stack.py up --file "$LAB"
python3 scripts/stack.py ps --file "$LAB"
curl -fsS http://127.0.0.1:18483/health/ready
cd ../ticketflow-agent
uv run --locked python -m scripts.verify_baseline ../ticketflow-d20
```

D20 的提交应为 `470595cfdb2d6fcd0559f2a9c8a040e3cfb59c30`。以上构建只打包。核对脚本只读本地 Git，比较本地 origin/main 与 D20 的 src 树。将来若主分支变化，请先检查接口差异，本项目继续固定 D20。

首次 init 生成唯一项目、独立卷与随机凭据，文件只给本人读取。重复进入原实验，用同一文件和 `stack.py start`，无需再次 init。端口冲突时首次改用空闲本机端口。脚本要求文件名形如 `.tf-lab-agent.env`。禁止把该文件放进镜像、对话、日志或 Git。

```bash
uv run --locked python -m scripts.practice_java \
  --java ../ticketflow-d20 --private ../scratch/java/.tf-lab-agent.env
```

这条命令会验证 D20 提交、工作区、容器所有权、端口和就绪状态。随后注册五个合成账号并新建八张初始工单，通过本地随机端口启动 Uvicorn，使用员工 A 登录。输入「上次那个 VPN 又出问题了，别重复建」试一次。固定演示数字 ID 与新建实验的真实 ID 不同，请按候选标题选择。`/approve` 会在该实验栈实际创建，退出后服务和临时记忆关闭，Java 样本仍在专用实验库。

若已有测试客户端和实验身份，可以运行持久服务。终端使用隐藏方式输入 Java 令牌。不要在命令行参数或 shell 历史里粘贴真实凭证。

```bash
export JAVA_BASE_URL=http://127.0.0.1:18483
export DATA_DIR=var/isolated-java
export MODEL_MODE=mock
umask 077
uv run --locked ticketflow-agent serve --java
# 另开终端
uv run --locked ticketflow-agent chat --sid lab
```

## 5. 重放验收和故障注入

纯离线回归使用 FastAPI 的 ASGI 传输和内存 Java HTTP 替身。每次实验使用新的输出目录，避免混合记录。`--only T02,T20` 可筛选，`--strategy multi` 可只跑多步。

```bash
uv run --locked python -m eval.run --out var/run-offline
uv run --locked python -m eval.report var/run-offline
uv run --locked python -m eval.run \
  --cases eval/transfer.jsonl --out var/run-transfer
uv run --locked python -m scripts.audit_evidence
```

真实 Java 回放会注册多组合成用户和工单，并只在验过归属的实验库设置角色、首响样本与故障。以下命令使用 Bash 数组保存两个路径。每次执行都会生成新样本。

```bash
LAB_ARGS=(--java ../ticketflow-d20 --private ../scratch/java/.tf-lab-agent.env)
uv run --locked python -m scripts.check_java \
  "${LAB_ARGS[@]}" --out var/identities.json
uv run --locked python -m scripts.check_delivery \
  "${LAB_ARGS[@]}" --out var/replay.json
uv run --locked python -m scripts.crash_delivery \
  "${LAB_ARGS[@]}" --out var/interrupt.json
uv run --locked python -m scripts.check_tcp \
  "${LAB_ARGS[@]}" --out var/server.json
uv run --locked python -m eval.run \
  "${LAB_ARGS[@]}" --out var/run-java
```

- `check_java` 复核 15 项身份、角色和过滤行为。
- `check_delivery` 在真实 201 后丢弃首次响应，观察 200 同键重放，分别验证同一个 ID、正文、指纹、数据库和收件箱。
- `crash_delivery` 只终止专用测试子进程。父进程更换服务并模拟经过 10 秒及 180 秒，验证同键恢复和过窗停止。
- `check_tcp` 使用真实回环网络和三次 Uvicorn 启动，覆盖未登录、换人、篡改、跨启动审批和回执复用。
- `eval.run` 多数任务使用真实 Java，特定的失败码、超时和中断由代理注入，明细见评测报告。

Java 自带的原生测试另起一整套临时服务。进入独立的 D20 根目录，依次运行 `bash scripts/test.sh` 和 `python3 scripts/check-delivery.py --history --reports target/surefire-reports`。不要与同目录的其他 Maven 任务并行。最终核对测试类数、失败、跳过、数据库残留、Redis 键和队列清单。

联调结束后，在 Agent 目录执行以下命令。stop 保留可恢复实验数据，start 使用同一私有配置。不要对来源不明的 Compose 项目使用清理指令。

```bash
python3 ../ticketflow-d20/scripts/stack.py stop \
  --file ../scratch/java/.tf-lab-agent.env
```

## 6. Docker 镜像与数据目录

```bash
docker build -t ticketflow-agent:local .
docker run --rm --network none --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,mode=1777 \
  ticketflow-agent:local demo --lost-response

# 另一种方式，在同一个容器内连接回环服务
docker run -d --rm --network none --name tf-demo ticketflow-agent:local
docker exec -it tf-demo python -m ticketflow_agent chat
docker stop tf-demo
```

Dockerfile 使用固定摘要的 Python 3.12 基础镜像、带哈希的 requirements.lock、非 root UID 10001。构建上下文只允许源码和 SOP 等少量文件。受管环境如需安装时使用本机可信 CA，可为构建额外指定 `--secret id=ca,src=/etc/ssl/certs/ca-certificates.crt`。证书只在安装步骤挂载。本机回环仅在对应网络命名空间内可用。演示模式下不要依赖 `-p` 把容器自身的 127.0.0.1 导出到宿主。

Java 接入优先采用前述本机 uv 启动。支持 host 网络的 Linux 环境可单独测试 `--network host`、显式指定 JAVA_BASE_URL、挂载仅 UID 10001 可写的专用数据卷，再传入 `serve --java`。本次容器测试覆盖断网演示和内部终端，真实 Java 联调运行于宿主 Python。镜像健康检查固定端口 17860，若自定义端口须同步调整。

真实模式数据目录需要独占，`memory.sqlite` 和 `actions.sqlite` 是一组。停止服务后成组备份整个目录和关联的 SQLite 日志文件。不要混用不同租户、不同实验库或不同时刻的两份文件。恢复旧备份前，先由人工核实仍在执行的动作与 Java 事实，已过窗的操作不可重发。目录包含业务摘要、审批标识和原请求键，禁止打入公开包。`audit.jsonl` 也应视为受限数据。

## 7. 配置与费用开关

`.env.example` 是说明。服务通过进程环境读取配置，不自动加载 .env。CLI 演示强制模拟规划、模拟 Java 和临时状态。真实联调按下表配置。

| 环境变量 | 默认值 | 作用 |
|---|---|---|
| JAVA_BASE_URL | http://127.0.0.1:18080 | serve --java 要求显式提供。远程仅允许固定 HTTPS 源 |
| DATA_DIR | var | 检查点、动作记录和本地审计，按后端隔离 |
| MODEL_MODE / STRATEGY | mock / multi | 可选 openai 与 single，模型模式和规划策略分开配置 |
| SEARCH_METHOD | bm25 | 可选 dense 或 fallback，后两项需要 VECTOR_PATH |
| ALLOW_ROLE_SHORTCUTS | true | 设 false 禁用按号和风险快捷查询，适合角色频繁变化的环境 |
| TOOL_LIMIT / READ_LIMIT | 4 / 8 | 每条消息的只读决策和业务请求上限 |
| HTTP_TIMEOUT / MODEL_TIMEOUT / TURN_TIMEOUT | 5 / 15 / 40 | 秒。消息处理和审批是不同的请求 |
| RECOVERY_BACKOFF | 0.25 | 符合资格的二次尝试之前的退避秒数 |
| AUDIT_ENABLED | true | 是否写受限本地审计 |
| OPENAI_MODEL | gpt-5.4-mini | 在线模型名，实际权限和可用性未验证 |
| ALLOW_PAID_API / OPENAI_MAX_REQUESTS | false / 0 | 显式授权和有限请求上限缺一不可 |

在线适配器还要求从可信密钥管理注入 `OPENAI_API_KEY`。请勿写进命令、配置样例、截图或检查点。默认禁止收费请求。测试时建议先确认可用额度，再用一条脱敏合成样例核对请求和账单。评测命令还要求同时指定 `--model openai` 和 `--confirm-paid`。在线应用不会在配置缺失时静默降为模拟。请求次数上限按进程计算，重启不会保存余额。精确金额还需独立的计费控制。禁用外部链路追踪和代理的请求正文日志。

## 8. 故障定位

| 现象 | 先核实 | 恢复原则 |
|---|---|---|
| 401 或 reauth | 本次凭证、过期时间、服务地址和账号状态 | 重新登录，不能换另一位员工继续审批 |
| 403 或 scope_limited | 创建人、USER 组合、快捷开关 | 使用本人标题或数字 ID。不要扩大权限 |
| 422 或 invalid | Content-Type、重复键、互斥参数和 Java 字段长度 | 只修输入，重新展示有变化的草稿 |
| 409 或 conflict | errorCode、原键和快照指纹 | 异参停下核对。未决仅按原请求有限恢复 |
| 429 或 rate_limited | Retry-After 和错误来源 | 不在同一轮连续发送。若之前结果已未知则保留未知 |
| 摘要 503 | SUMMARY_BUSY 和 Trace ID | 暂时不能确认，不能据此说没有重开 |
| unknown | 是否收到过 201、是否仍在窗口、动作是否已领取 | 停止换键和重复创建，由授权人员核实记录 |
| 无向量文件 | 路径、文件摘要、运行目录 | 默认 BM25 可直接使用。按 VECTORS.md 恢复后再做对照 |
| 回放报告不完整 | run.json 的策略、案例 ID 和 JSONL 行数 | 保留失败目录，使用新目录重跑，不拼接不同运行 |

服务面向本地演示。生产接入前至少需要明确数据保留期限、加密与访问策略、反向代理限制、身份贯穿方案、跟踪脱敏和人工核对流程。
