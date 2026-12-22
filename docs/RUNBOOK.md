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
| 核对 GPT 用量和审批轨迹 | `python -m scripts.audit_online docs/evidence/gpt/d20` | 否，只读文件 |
| 核对本地规则归档 | `python -m scripts.audit_evidence` | 否，只读文件 |

历史 Java D20 联调在 Linux 上运行，使用 Python 3.12.14、uv 0.13.9、JDK 21、Docker 29.9.2、Compose 2.40.3。混合策略离线复测使用 Windows、Python 3.12.16 和 uv 0.14.0。依赖版本由 `uv.lock` 管理。Python 应用不依赖 Java 源文件。向量资产只在向量模式、独立检索实验或相关测试中使用。

## 2. 源码安装

在 Windows PowerShell 下可先执行 `$env:PYTHONUTF8="1"`，确保中文输入输出使用 UTF-8。

```bash
uv --version
uv sync --locked
uv run --locked python -V
uv run --locked ticketflow-agent demo --lost-response
uv run --locked python -m scripts.verify_local
```

默认安装可通过 332 项测试，另有一项需要[可选中文向量](VECTORS.md)。加载向量后共通过 [333 项测试](evidence/hybrid/python.json)。

若本机尚无解释器，先执行 `uv python install 3.12`。虚拟环境在 `.venv`。首次同步需要访问 Python 包源。网络受控的机器可使用组织认可的镜像及信任链，避免关闭证书校验。Windows PowerShell 同样支持上述 uv 命令。Windows 真实中间件的全量脚本建议使用 WSL，原生 Bash 脚本需要本机 Linux Docker socket。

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

纯离线回归使用 FastAPI 的 ASGI 传输和内存 Java HTTP 替身。每次实验使用新的输出目录，避免混合记录。`--only T02,T20` 可筛选，`--strategy hybrid` 可只跑混合策略。`--strategy both` 对照单轮与多步，`--strategy compare-hybrid` 对照多步与混合。要同时模拟规划器提前结束，可运行 `uv run --locked python -m scripts.check_hybrid --out var/hybrid-check.json`，详见[实验设计](HYBRID.md)。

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
| MODEL_MODE / STRATEGY | mock / multi | 连接 Java 时模型可选 mock 或 openai，策略可选 single、multi 或 hybrid。演示固定为 mock + hybrid |
| SEARCH_METHOD | bm25 | 可选 dense 或 fallback，后两项需要 VECTOR_PATH |
| ALLOW_ROLE_SHORTCUTS | true | 设 false 禁用按号和风险快捷查询，适合角色频繁变化的环境 |
| TOOL_LIMIT / READ_LIMIT | 4 / 8 | 每条消息的只读决策和业务请求上限 |
| HTTP_TIMEOUT / MODEL_TIMEOUT / TURN_TIMEOUT | 5 / 15 / 40 | 秒。消息处理和审批是不同的请求 |
| RECOVERY_BACKOFF | 0.25 | 符合资格的二次尝试之前的退避秒数 |
| AUDIT_ENABLED | true | 是否写受限本地审计 |
| OPENAI_MODEL | gpt-5.4-mini | 在线模型名。已验证的固定快照见下文，访问权限取决于 API 项目 |
| ALLOW_PAID_API / OPENAI_MAX_REQUESTS | false / 0 | 显式授权和有限请求上限缺一不可 |

在线适配器还要求从可信密钥管理注入 `OPENAI_API_KEY`。请勿写进命令、配置样例、截图或检查点。默认禁止收费请求。测试时建议先确认可用额度，再用一条脱敏合成样例核对请求和账单。评测命令还要求同时指定 `--model openai` 和 `--confirm-paid`。在线应用不会在配置缺失时静默降为模拟。请求次数上限按进程计算，重启不会保存余额。精确金额还需独立的计费控制。禁用外部链路追踪和代理的请求正文日志。

### 无费用复核

以下命令只读本地归档文件，使用 Python 3.12 标准库。逐例核对实际调用次数、token、审批与业务写入，再按同一任务比较两种策略。详见[真实模型评测](GPT.md)。历史 `scripts.audit_evidence` 和 `scripts.build_tracebook` 仍然只处理早期本地规则实验。

```bash
python3.12 -m scripts.audit_online docs/evidence/gpt/d20
python3.12 -m scripts.compare_online docs/evidence/gpt/d20
python3.12 -m scripts.compare_online --totals docs/evidence/gpt/*/
```

### 付费复现

以下仅供已自行批准费用、已配好 OpenAI 密钥和独立实验栈的使用者。命令会产生真实费用。使用项目专属凭据，由受信环境注入 `OPENAI_API_KEY`。不要把密钥填进命令。代码在首次请求前检查授权开关、每进程请求数和固定快照。先用模拟 Java 运行一条开发题。在独立 Bash 子进程内启用开关，退出后不改变当前终端的默认设置。

```bash
(
  set -e
  umask 077
  export OPENAI_MODEL=gpt-5.4-mini-2026-03-17 ALLOW_PAID_API=true
  export OPENAI_MAX_REQUESTS=5 MODEL_TIMEOUT=45 TURN_TIMEOUT=170
  uv run --locked python -m eval.run --model openai --confirm-paid \
    --ledger var/online/budget.sqlite --budget-usd 5 \
    --only D02 --strategy multi --out var/online/smoke
)
```

确认 `usage.json` 和单价后，如需完整复现实验，先按第 4 节启动专用 D20，在相同的子进程模板中将 `OPENAI_MAX_REQUESTS` 设为 `330`，将最后一行的筛选与输出参数替换成以下参数。所有付费批次都必须指向同一个台账，且各自使用新输出目录。只在有授权时执行。

```bash
--split test --strategy both --java ../ticketflow-d20 \
  --private ../scratch/java/.tf-lab-agent.env --out var/online/d20
```

改写组使用模拟 Java，去掉 Java 参数，改为 `--cases eval/transfer.jsonl --split transfer --strategy both --out var/online/transfer`。开发集使用 `--split dev --strategy both`。重复诊断使用 `--split test --only T02,T18,T20,T29 --strategy both`，每次另选输出目录。正式组先单轮后多步，两个策略串行执行。当前网络、账户及缓存情况会影响结果。先前版本及其代码标识见[在线报告](GPT.md)。

**计费边界**　`--ledger` 和 `--budget-usd` 配套使用，仅支持指定快照与标准档。命令示例中的 5 美元是该台账的累计上限。每次发送前预留 1 美元，在成功核对模型、档位、用量后以整数纳美元结算。输入按至多 40 万 token 和输出 1,200 token 保守计算，一次请求按本实验参考价最多约 0.306 美元。SDK 不自动重试，禁用计费的托管工具。剩余额度不足预留时停止。发生异常或用量未知时暂停该批，未结算的预留仍占用额度。应先核实调用和账单，保留原始目录，无需重复发请求来核对结果。

改路径、删除台账或其他 API 客户端都会绕开这份局部计量。未传这对参数的其他调用只受各自的请求数和授权开关控制。运行前核实服务价格与实际计费规则，模型价格变化后要重新检查保留金额与计算方式。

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
