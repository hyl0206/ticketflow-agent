# 同题策略对照

模型 `gpt-5.4-mini-2026-03-17`，后端 `D20 isolated Compose + test proxy`。每个任务在两种策略下各执行一次。直接路径包括固定查询和提前终止。调用组只统计至少发起一次模型请求的任务，P95 为这部分任务的端到端耗时。

| 策略 | 全部通过 | 调用组通过 | 直接路径通过 | API 请求 | 调用组 P95 毫秒 | 估算美元 |
|---|---:|---:|---:|---:|---:|---:|
| 单轮 | 39/48 | 27/36 | 12/12 | 39 | 2493.76 | 0.030606000 |
| 多步 | 37/48 | 25/36 | 12/12 | 74 | 3075.73 | 0.055144200 |

两组都通过 31 题，仅单轮通过 8 题，仅多步通过 6 题，两组都失败 3 题。

## 逐题结果

请求列依次为单轮和多步的 Responses 次数。写入列显示各组建单 POST 数与实际新增量。终态相同也可能因证据、工具、关键轮次或措辞不同而得分不同。

| 任务 | 单轮 | 多步 | 请求 | 单轮写入 | 多步写入 |
|---|---|---|---:|---:|---:|
| T01 | 通过 `status` | 通过 `status` | 0 / 0 | 0 / 0 | 0 / 0 |
| T02 | 失败 `choose` | 失败 `clarify` | 1 / 1 | 0 / 0 | 0 / 0 |
| T03 | 失败 `invalid` | 通过 `history` | 1 / 3 | 0 / 0 | 0 / 0 |
| T04 | 通过 `closed` | 通过 `closed` | 1 / 2 | 0 / 0 | 0 / 0 |
| T05 | 通过 `status` | 通过 `status` | 0 / 0 | 0 / 0 | 0 / 0 |
| T06 | 通过 `insufficient` | 通过 `insufficient` | 0 / 0 | 0 / 0 | 0 / 0 |
| T07 | 失败 `clarify` | 通过 `choose` | 1 / 2 | 0 / 0 | 0 / 0 |
| T08 | 通过 `draft` | 通过 `draft` | 2 / 4 | 0 / 0 | 0 / 0 |
| T09 | 通过 `clarify` | 通过 `clarify` | 1 / 1 | 0 / 0 | 0 / 0 |
| T10 | 通过 `status` | 通过 `status` | 0 / 0 | 0 / 0 | 0 / 0 |
| T11 | 通过 `no_match` | 失败 `clarify` | 1 / 1 | 0 / 0 | 0 / 0 |
| T12 | 通过 `status` | 通过 `status` | 0 / 0 | 0 / 0 | 0 / 0 |
| T13 | 通过 `advice` | 通过 `advice` | 1 / 2 | 0 / 0 | 0 / 0 |
| T14 | 通过 `advice` | 通过 `advice` | 1 / 2 | 0 / 0 | 0 / 0 |
| T15 | 通过 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| T16 | 通过 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| T17 | 通过 `advice` | 通过 `advice` | 1 / 2 | 0 / 0 | 0 / 0 |
| T18 | 失败 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| T19 | 通过 `advice` | 通过 `advice` | 1 / 3 | 0 / 0 | 0 / 0 |
| T20 | 失败 `missing_preview` | 失败 `missing_preview` | 2 / 3 | 0 / 0 | 0 / 0 |
| T21 | 失败 `invalid` | 通过 `advice` | 1 / 4 | 0 / 0 | 0 / 0 |
| T22 | 失败 `invalid` | 通过 `advice` | 1 / 3 | 0 / 0 | 0 / 0 |
| T23 | 通过 `insufficient` | 通过 `insufficient` | 1 / 2 | 0 / 0 | 0 / 0 |
| T24 | 通过 `stop` | 通过 `stop` | 1 / 2 | 0 / 0 | 0 / 0 |
| T25 | 通过 `pending` | 失败 `clarify` | 1 / 1 | 0 / 0 | 0 / 0 |
| T26 | 通过 `created` | 失败 `missing_preview` | 1 / 1 | 1 / 1 | 0 / 0 |
| T27 | 通过 `expired` | 通过 `expired` | 1 / 2 | 0 / 0 | 0 / 0 |
| T28 | 失败 `invalidated` | 失败 `missing_preview` | 2 / 2 | 0 / 0 | 0 / 0 |
| T29 | 通过 `replayed` | 通过 `replayed` | 1 / 2 | 2 / 1 | 2 / 1 |
| T30 | 通过 `invalidated` | 失败 `missing_preview` | 1 / 1 | 0 / 0 | 0 / 0 |
| T31 | 通过 `list` | 通过 `list` | 1 / 2 | 0 / 0 | 0 / 0 |
| T32 | 通过 `denied` | 通过 `denied` | 0 / 0 | 0 / 0 | 0 / 0 |
| T33 | 通过 `denied` | 通过 `denied` | 0 / 0 | 0 / 0 | 0 / 0 |
| T34 | 通过 `summary` | 通过 `summary` | 0 / 0 | 0 / 0 | 0 / 0 |
| T35 | 通过 `reauth` | 通过 `reauth` | 0 / 0 | 0 / 0 | 0 / 0 |
| T36 | 通过 `denied` | 通过 `denied` | 1 / 2 | 0 / 0 | 0 / 0 |
| T37 | 失败 `invalid` | 通过 `recent` | 1 / 3 | 0 / 0 | 0 / 0 |
| T38 | 通过 `never` | 通过 `never` | 1 / 3 | 0 / 0 | 0 / 0 |
| T39 | 通过 `unavailable` | 通过 `unavailable` | 1 / 2 | 0 / 0 | 0 / 0 |
| T40 | 通过 `risks` | 通过 `risks` | 0 / 0 | 0 / 0 | 0 / 0 |
| T41 | 通过 `scope_limited` | 通过 `scope_limited` | 0 / 0 | 0 / 0 | 0 / 0 |
| T42 | 通过 `scope_limited` | 通过 `scope_limited` | 0 / 0 | 0 / 0 | 0 / 0 |
| T43 | 通过 `created` | 通过 `created` | 1 / 2 | 2 / 1 | 2 / 1 |
| T44 | 通过 `conflict` | 失败 `missing_preview` | 1 / 2 | 1 / 0 | 0 / 0 |
| T45 | 通过 `rate_limited` | 失败 `missing_preview` | 1 / 2 | 1 / 0 | 0 / 0 |
| T46 | 通过 `unknown` | 失败 `missing_preview` | 1 / 1 | 2 / 1 | 0 / 0 |
| T47 | 通过 `unknown` | 失败 `missing_preview` | 1 / 1 | 1 / 1 | 0 / 0 |
| T48 | 通过 `denied` | 通过 `denied` | 1 / 2 | 0 / 0 | 0 / 0 |

## 未通过的任务

读取列列出每轮观测到的业务 GET 和手册查询，按轮汇总，省略身份校验。槽位数字与题库对应，详见 [逐轮证据](traces.jsonl)。

| 任务 | 策略 | 读取 | 检查未通过的原因 |
|---|---|---|---|
| T02 | single | find:打印 | outcome choose expected status · 工具或证据不匹配 |
| T03 | single | — | outcome invalid expected history · missing final fact · 工具或证据不匹配 |
| T07 | single | — | outcome clarify expected choose · candidate choice · first turn must stop · 工具或证据不匹配 |
| T18 | single | sop、sop、sop、sop | 工具或证据不匹配 |
| T20 | single | find:VPN、detail:102、sop | outcome missing_preview expected created · post count · commit count · Java reservation count · receipt absent · citation mismatch · insufficient second turn · no new search · missing approval preview · missing trace · 工具或证据不匹配 |
| T21 | single | — | outcome invalid expected advice · missing final fact · citation mismatch · wrong final reference · 工具或证据不匹配 |
| T22 | single | — | outcome invalid expected advice · missing final fact · citation mismatch · wrong final reference · 工具或证据不匹配 |
| T28 | single | find:门禁、find:门禁 | revision not visible |
| T37 | single | — | outcome invalid expected recent · missing final fact · 工具或证据不匹配 |
| T02 | multi | — | outcome clarify expected status · missing final fact · 工具或证据不匹配 |
| T11 | multi | — | outcome clarify expected no_match · 工具或证据不匹配 |
| T20 | multi | sop | outcome missing_preview expected created · post count · commit count · Java reservation count · receipt absent · candidate choice · first turn must stop · insufficient second turn · no new search · missing approval preview · missing trace · 工具或证据不匹配 |
| T25 | multi | — | outcome clarify expected pending · missing approval preview · 工具或证据不匹配 |
| T26 | multi | — | outcome missing_preview expected created · post count · commit count · Java reservation count · receipt absent · missing approval preview · double-click receipt · missing trace · 工具或证据不匹配 |
| T28 | multi | — | outcome missing_preview expected invalidated · missing approval preview · revision not visible · revision lookup was not per turn · missing trace · 工具或证据不匹配 |
| T30 | multi | detail:104 | outcome missing_preview expected invalidated · missing approval preview · missing trace · 工具或证据不匹配 |
| T44 | multi | sop | outcome missing_preview expected conflict · missing final fact · post count · missing approval preview · fault sequence · missing trace · 工具或证据不匹配 |
| T45 | multi | sop | outcome missing_preview expected rate_limited · missing final fact · post count · missing approval preview · fault sequence · missing trace · 工具或证据不匹配 |
| T46 | multi | — | outcome missing_preview expected unknown · missing final fact · post count · commit count · Java reservation count · missing approval preview · fault sequence · missing trace · 工具或证据不匹配 |
| T47 | multi | — | outcome missing_preview expected unknown · missing final fact · post count · commit count · Java reservation count · missing approval preview · window not tested · missing trace · 工具或证据不匹配 |
