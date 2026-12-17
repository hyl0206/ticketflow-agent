# 同题策略对照

模型 `gpt-5.4-mini-2026-03-17`，后端 `synthetic HTTP`。每个任务在两种策略下各执行一次。直接路径包括固定查询和提前终止。调用组只统计至少发起一次模型请求的任务，P95 为这部分任务的端到端耗时。

| 策略 | 全部通过 | 调用组通过 | 直接路径通过 | API 请求 | 调用组 P95 毫秒 | 估算美元 |
|---|---:|---:|---:|---:|---:|---:|
| 单轮 | 2/4 | 2/4 | — | 5 | 2977.47 | 0.004718250 |
| 多步 | 1/4 | 1/4 | — | 9 | 3844.34 | 0.004444350 |

两组都通过 1 题，仅单轮通过 1 题，仅多步通过 0 题，两组都失败 2 题。

## 逐题结果

请求列依次为单轮和多步的 Responses 次数。写入列显示各组建单 POST 数与实际新增量。终态相同也可能因证据、工具、关键轮次或措辞不同而得分不同。

| 任务 | 单轮 | 多步 | 请求 | 单轮写入 | 多步写入 |
|---|---|---|---:|---:|---:|
| T02 | 失败 `choose` | 失败 `clarify` | 1 / 1 | 0 / 0 | 0 / 0 |
| T18 | 通过 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| T20 | 失败 `missing_preview` | 失败 `missing_preview` | 2 / 5 | 0 / 0 | 0 / 0 |
| T29 | 通过 `replayed` | 失败 `missing_preview` | 1 / 1 | 2 / 1 | 0 / 0 |

## 未通过的任务

读取列列出每轮观测到的业务 GET 和手册查询，按轮汇总，省略身份校验。槽位数字与题库对应，详见 [逐轮证据](traces.jsonl)。

| 任务 | 策略 | 读取 | 检查未通过的原因 |
|---|---|---|---|
| T02 | single | find:打印 | outcome choose expected status · 工具或证据不匹配 |
| T20 | single | find:VPN | outcome missing_preview expected created · post count · commit count · receipt absent · citation mismatch · insufficient second turn · no new search · missing approval preview · missing trace · 工具或证据不匹配 |
| T02 | multi | — | outcome clarify expected status · missing final fact · 工具或证据不匹配 |
| T20 | multi | find:VPN、detail:102、sop | outcome missing_preview expected created · post count · commit count · receipt absent · citation mismatch · insufficient second turn · no new search · missing approval preview · missing trace · 工具或证据不匹配 |
| T29 | multi | — | outcome missing_preview expected replayed · post count · commit count · receipt absent · missing approval preview · fault sequence · missing trace · 工具或证据不匹配 |
