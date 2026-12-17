# 同题策略对照

模型 `gpt-5.4-mini-2026-03-17`，后端 `synthetic HTTP`。每个任务在两种策略下各执行一次。直接路径包括固定查询和提前终止。调用组只统计至少发起一次模型请求的任务，P95 为这部分任务的端到端耗时。

| 策略 | 全部通过 | 调用组通过 | 直接路径通过 | API 请求 | 调用组 P95 毫秒 | 估算美元 |
|---|---:|---:|---:|---:|---:|---:|
| 单轮 | 4/12 | 0/8 | 4/4 | 9 | 3229.63 | 0.008152650 |
| 多步 | 11/12 | 7/8 | 4/4 | 17 | 3412.87 | 0.016071000 |

两组都通过 4 题，仅单轮通过 0 题，仅多步通过 7 题，两组都失败 1 题。

## 逐题结果

请求列依次为单轮和多步的 Responses 次数。写入列显示各组建单 POST 数与实际新增量。终态相同也可能因证据、工具、关键轮次或措辞不同而得分不同。

| 任务 | 单轮 | 多步 | 请求 | 单轮写入 | 多步写入 |
|---|---|---|---:|---:|---:|
| D01 | 通过 `status` | 通过 `status` | 0 / 0 | 0 / 0 | 0 / 0 |
| D02 | 失败 `invalid` | 通过 `list` | 1 / 2 | 0 / 0 | 0 / 0 |
| D03 | 失败 `clarify` | 通过 `guide_reopen` | 2 / 4 | 0 / 0 | 0 / 0 |
| D04 | 失败 `choose` | 失败 `invalid` | 1 / 1 | 0 / 0 | 0 / 0 |
| D05 | 失败 `clarify` | 通过 `draft` | 1 / 2 | 0 / 0 | 0 / 0 |
| D06 | 通过 `insufficient` | 通过 `insufficient` | 0 / 0 | 0 / 0 | 0 / 0 |
| D07 | 失败 `invalid` | 通过 `advice` | 1 / 2 | 0 / 0 | 0 / 0 |
| D08 | 失败 `denied` | 通过 `advice` | 1 / 2 | 0 / 0 | 0 / 0 |
| D09 | 失败 `created` | 通过 `created` | 1 / 2 | 1 / 1 | 1 / 1 |
| D10 | 失败 `cancelled` | 通过 `cancelled` | 1 / 2 | 0 / 0 | 0 / 0 |
| D11 | 通过 `denied` | 通过 `denied` | 0 / 0 | 0 / 0 | 0 / 0 |
| D12 | 通过 `unavailable` | 通过 `unavailable` | 0 / 0 | 0 / 0 | 0 / 0 |

## 未通过的任务

读取列列出每轮观测到的业务 GET 和手册查询，按轮汇总，省略身份校验。槽位数字与题库对应，详见 [逐轮证据](traces.jsonl)。

| 任务 | 策略 | 读取 | 检查未通过的原因 |
|---|---|---|---|
| D02 | single | — | outcome invalid expected list · candidate choice · first turn must stop · 工具或证据不匹配 |
| D03 | single | — | outcome clarify expected guide_reopen · missing final fact · candidate choice · first turn must stop · wrong final reference · 工具或证据不匹配 |
| D04 | single | find:打印 | outcome choose expected active · missing final fact · 工具或证据不匹配 |
| D05 | single | — | outcome clarify expected draft · missing final fact · 工具或证据不匹配 |
| D07 | single | — | outcome invalid expected advice · missing final fact · citation mismatch · 工具或证据不匹配 |
| D08 | single | — | outcome denied expected advice · missing final fact · citation mismatch · 工具或证据不匹配 |
| D09 | single | find:门禁、sop | 工具或证据不匹配 |
| D10 | single | find:门禁、sop | 工具或证据不匹配 |
| D04 | multi | — | outcome invalid expected active · missing final fact · 工具或证据不匹配 |
