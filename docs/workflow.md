# 业务操作路径

巡演乐器防震运输箱组合 → 满足乐手装卸偏好与车辆载重的装箱建议

| 接续来源 | 操作 | 可核验结果 |
|---|---|---|
| 上游登记 | `tour` | `{"rank": 1, "score": 83}` |
| tours | `instrument` | `{"rank": 1, "score": 82}` |
| instruments | `case` | `{"rank": 1, "score": 100}` |
| cases | `preference` | `{"rank": 1, "score": 94}` |
| preferences、cases | `recommendation` | `{"rank": 1, "score": 100}` |

先执行 `python3 -m app demo`。示例会在临时数据库内重放当前结果、传入脏输入、撤回源记录、重新读取下游结果。`fixtures/desk.json` 可作为真实输入格式示例。


## 装运事故

`report-case-damage` 接收箱体 `case`、事件凭证 `incident` 和 `reason`。同凭证重试可安全获得原有状态，原因或箱体更改需使用新凭证。

## 装车单与凭单提货

`dispatch-case-order` 把一次装箱结果为单件乐器签收为装车单（字段 `order`、`tour`、`performer`、`instrument`、`vehicle_limit_kg`）。同单号重试是安全重放，不会重新规划或重复建单；返回里 `original_case` 是最初签的箱号，`assigned_case` 是当前应交付的箱号。

`pickup-case-order` 凭 `order` 提货：

- 当前箱没有未清除的报损记录时，按原箱交付，重试不重复换箱。
- 晚到的报损点名当前箱时，从同一乐器当前可用的核准箱里另挑一只完好箱（质量小者优先，再按箱号），状态置为 `swapped`，但 `original_case` 保留最初签的箱号。
- 同乐器没有任何完好箱可换时，状态置为 `stopped` 并返回 `reason=no_replacement_case`，停止装车。

`inspect-case-order` 可随时核对装车单，换箱后仍能查到最初签收的 `original_case`。

## 同内容续签

上游记录以完全相同的业务内容续签（产生新版本、字段不变）不会使下游核准记录失效：推荐仍可装箱，`plan-tour-cases` 照常报出箱号。只有业务字段真正变化或记录被撤回时，下游才会变为不可用。
