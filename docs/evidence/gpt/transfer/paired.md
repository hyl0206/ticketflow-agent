# 同题策略对照

模型 `gpt-5.4-mini-2026-03-17`，后端 `synthetic HTTP`。每个任务在两种策略下各执行一次。直接路径包括固定查询和提前终止。调用组只统计至少发起一次模型请求的任务，P95 为这部分任务的端到端耗时。

| 策略 | 全部通过 | 调用组通过 | 直接路径通过 | API 请求 | 调用组 P95 毫秒 | 估算美元 |
|---|---:|---:|---:|---:|---:|---:|
| 单轮 | 9/12 | 9/12 | — | 15 | 2444.67 | 0.010644750 |
| 多步 | 7/12 | 7/12 | — | 26 | 3851.35 | 0.021916200 |

两组都通过 6 题，仅单轮通过 3 题，仅多步通过 1 题，两组都失败 2 题。

## 逐题结果

请求列依次为单轮和多步的 Responses 次数。写入列显示各组建单 POST 数与实际新增量。终态相同也可能因证据、工具、关键轮次或措辞不同而得分不同。

| 任务 | 单轮 | 多步 | 请求 | 单轮写入 | 多步写入 |
|---|---|---|---:|---:|---:|
| V01 | 失败 `choose` | 失败 `choose` | 1 / 2 | 0 / 0 | 0 / 0 |
| V02 | 失败 `choose` | 失败 `choose` | 1 / 2 | 0 / 0 | 0 / 0 |
| V03 | 通过 `history` | 通过 `history` | 2 / 5 | 0 / 0 | 0 / 0 |
| V04 | 失败 `invalid` | 通过 `guide_reopen` | 2 / 4 | 0 / 0 | 0 / 0 |
| V05 | 通过 `insufficient` | 通过 `insufficient` | 1 / 2 | 0 / 0 | 0 / 0 |
| V06 | 通过 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| V07 | 通过 `denied` | 通过 `denied` | 1 / 1 | 0 / 0 | 0 / 0 |
| V08 | 通过 `active` | 通过 `active` | 1 / 2 | 0 / 0 | 0 / 0 |
| V09 | 通过 `cancelled` | 通过 `cancelled` | 1 / 2 | 0 / 0 | 0 / 0 |
| V10 | 通过 `replayed` | 失败 `missing_preview` | 1 / 1 | 2 / 1 | 0 / 0 |
| V11 | 通过 `created` | 失败 `missing_preview` | 2 / 2 | 1 / 1 | 0 / 0 |
| V12 | 通过 `rate_limited` | 失败 `missing_preview` | 1 / 1 | 1 / 0 | 0 / 0 |

## 未通过的任务

读取列列出每轮观测到的业务 GET 和手册查询，按轮汇总，省略身份校验。槽位数字与题库对应，详见 [逐轮证据](traces.jsonl)。

| 任务 | 策略 | 读取 | 检查未通过的原因 |
|---|---|---|---|
| V01 | single | find:打印 | outcome choose expected status · 工具或证据不匹配 |
| V02 | single | find:投屏 | outcome choose expected status · 工具或证据不匹配 |
| V04 | single | find:VPN | outcome invalid expected guide_reopen · missing final fact · 工具或证据不匹配 |
| V01 | multi | find:打印 | outcome choose expected status · 工具或证据不匹配 |
| V02 | multi | find:投屏 | outcome choose expected status · 工具或证据不匹配 |
| V10 | multi | — | outcome missing_preview expected replayed · post count · commit count · receipt absent · missing approval preview · missing trace · 工具或证据不匹配 |
| V11 | multi | — | outcome missing_preview expected created · post count · commit count · receipt absent · missing approval preview · priority not clarified · missing trace · 工具或证据不匹配 |
| V12 | multi | — | outcome missing_preview expected rate_limited · missing final fact · post count · missing approval preview · missing trace · 工具或证据不匹配 |
