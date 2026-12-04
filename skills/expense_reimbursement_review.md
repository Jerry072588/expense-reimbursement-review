# 费用报销审核输入与输出

审核入口位于 `tools/reimbursement_review/`。由技能从原件摘录业务事实、从原制度提取可执行条款，再由程序统一做费用分派、票据及金额核对、规则适用性检查和风险扫描。可复用已保存的 OA 导出和现有发票提取结果，按下面的字段转写。语义归类、证据引用和制度解释由技能执行。

第一次处理某主体时，先向用户取得适用期间的公司费用报销制度、附件及补充规定，形成该主体的 `rules.json` 后开展制度审核。可直接复用经确认且适用于本次的规则包。对原文无法确定的标准，集中列明需要用户确认的问题。

## 报销单

| 字段 | 约定 |
|---|---|
| `id`、`company_id`、`currency`、`claim_total` | 单号、实际支付主体标识、三字母币种和整单实报额。OA未填币种时保留空值 |
| `submitted_at` | OA 报销发起时间或日期。程序据此计算 `facts.submission_lag_days`，有 `facts.trip_end` 时还计算 `facts.days_after_trip_end`，具体时限由公司制度规则给出 |
| `claimant`、`payee` | 报销人 `id`、`name`、`department`、`grade` 对象，以及 OA 登记的收款人姓名。制度可读取 `claimant.grade` 等字段 |
| `payments`、`approved_amount`、`approved_amount_source` | 取得公司实际报销付款凭证时，填付款 `id`、`payee`、`amount`、`currency`、`source` 及可选 `account_ref`。审定金额和其独立依据单列 |
| `approved_payees` | 已备案对公账户列表，填 `name`、脱敏 `account_ref`、备案 `source`。实际收款人比对报销人或备案户名与账户组合 |
| `buyer_profiles` | 已确认的购方名称和税号列表，各项有 `name`、`tax_id` |
| `invoices` | 各票的 `id`、`number`、`type`、`invoice_date`、`seller_name` 或 `seller_tax_id`、`buyer_name`、`buyer_tax_id`、`currency`、`amount`（含税）、`source`（原件位置）。有独立查验结果时记录 `official_status` 和 `official_status_source` |
| `lines` | 各行的 `id`、`category`、`purpose`、`amount`、`occurred_at`、`evidence_refs`、`fact_status`、`invoice_ids`、`invoice_match` 及 `facts` |

- `occurred_at` 填实际事项的 ISO 日期或时间，条件允许时保留当地时区偏移。开票日期和报销发起日期另记。只有日期的项目可完成日期审核，缺时刻说明留在底稿。住宿可在 `facts` 填 `stay_start`、`stay_end`、`trip_start`、`trip_end` 核对范围。
- `fact_status` 为 `confirmed`、`conflict` 或 `unknown`，并引用证明该状态的原件位置到 `evidence_refs`。有票时，业务与发票对应情况填 `invoice_match: "matched" | "conflict" | "unknown"`。无法核实的数值保留空值。
- OA币种空白时，整单单列币种待确认，继续核对票据、业务事实和可比金额数值。金额数值一致只表示勾稽结果。涉及已知不同币种的合计或匹配，先核实折算依据。
- 一票分配到多个费用行时，每行使用 `invoice_allocations` 按票据 ID 给出实报份额，并引用分配、个人承担或退款依据。实报金额使用同币种、十进制字符串，保留两位小数。
- `amount_basis` 可选 `invoice`（按对应含税票额或有据实报份额）或 `subsidy`（按制度计算）。私车里程补贴默认为 `subsidy`，须有适用规则直接核对本次 `amount`，并核对应支持票据。在 `facts` 中提供里程及条款所需依据。
- 常规差旅补贴按薪资口径，报销审核跳过。OA 明确说明使用替票报销差旅补贴时，将说明位置填入 `facts.subsidy_replacement_ref` 和 `evidence_refs`，对应发票填入 `invoice_ids`；缺票时使用空数组，报告提示补票。该行只核发票、金额及票据风险。
- 出租车机打票填写 `type: "taxi_receipt"`，也兼容「出租车机打票」「出租车机打发票」。票面无购方栏时，购方名称和税号留空，程序跳过购方检查，继续核对票据金额和行程。网约车等开具的有购方栏电子发票按普通票据核对。
- 其他票据采用个人购方或原票未印购方时，按原件填 `buyer_mode: "personal" | "not_printed"`。公司规则包须有对应的 `invoice_buyer_personal` 或 `invoice_buyer_not_printed` 条款，并在 `when` 中限定费用类别、票种等适用范围。普通票据以配置的购方名称、税号成对核对。
- 已取得正式发票查验结果时，记录 `official_status` 和 `official_status_source`。适用查验但未取得结果时待补。号码系列可附 `invoice_code` 或 `series`。
- 报销单、发票、费用行、风险范围、付款及规则包校验已定义的字段名。自定义制度输入放在 `facts`，写错字段时按程序给出的 JSON 路径修正。

完整报销单示例，使用虚构票据和账户：

```json
{
  "id": "DEMO-20261012-01",
  "company_id": "DEMO",
  "currency": "CNY",
  "claim_total": "180.00",
  "submitted_at": "2026-10-12T10:00:00+08:00",
  "claimant": {"id": "E01", "name": "示例员工", "department": "行政", "grade": "专员"},
  "payee": "示例员工",
  "approved_amount": "180.00",
  "approved_amount_source": "审批单第2页审定金额",
  "payments": [
    {"id": "P1", "amount": "180.00", "currency": "CNY", "payee": "示例员工", "source": "付款凭证第1页"}
  ],
  "buyer_profiles": [{"name": "示例公司", "tax_id": "DEMO-TAX"}],
  "invoices": [{
    "id": "I1", "number": "DEMO-001", "type": "电子普通发票", "invoice_date": "2026-10-09",
    "seller_name": "示例供应商", "buyer_name": "示例公司", "buyer_tax_id": "DEMO-TAX",
    "currency": "CNY", "amount": "180.00", "source": "票据第1页",
    "official_status": "正常", "official_status_source": "查验回执第1页"
  }],
  "lines": [{
    "id": "L1", "category": "办公费", "purpose": "购买打印纸", "amount": "180.00",
    "occurred_at": "2026-10-09", "evidence_refs": ["OA明细第1行", "签收单第1页"],
    "fact_status": "confirmed", "invoice_ids": ["I1"], "invoice_match": "matched", "facts": {}
  }]
}
```

## 费用类型和规则模块

| 类别 | 规则提取及取证关注项 |
|---|---|
| `city_transport`、`courier`、`private_car`、`parking`、`toll`、`fuel` | 交通岗。提取适用人员和业务场景、行程/运单/用车材料、限额、计量和例外。即使发生在差旅或招待中，也使用这些类别 |
| `travel_transport`、`travel_hotel`、`travel_other` | 差旅岗。检查范围、申请、行程、时限、城际交通、酒店、核销及特批。按实际项目选择类别 |
| `travel_subsidy` | 常规差旅补贴跳过；OA 明确说明使用替票时，仅进入票据审核，缺票待补 |
| `hospitality` | 招待岗。通过 `facts` 区分餐费、礼品、住宿等，核预算、人数、适用标准及权限 |
| `general` | 通用岗。确认业务和发票对应，并运行公司适用规则。办公、会议、培训对应 `facts.expense_type` 的 `office`、`meeting`、`training` |

高铁、酒店、网约车、滴滴、ETC、加油费等常见名称可直接归类。无法识别的类别返回「类别待核」。已知业务按原始用途转写，混合报销从各行核对。

### 公司规则包

规则包按主体提供 `company_id`，`sources` 按来源 ID 提供原始 `title` 与 `text`，`rules` 提供可执行条款。检查项跨版本或条件分支沿用同一 `check_id`，每条规则用唯一 `id`。引用的 `quote` 必须出现在对应原文中，`locator` 定位页、条或段。可用 `required_checks` 按类别列出已在该公司制度中确认需要覆盖的检查项。

规则结构示例（合成公司及制度，仅演示格式）：

```json
{
  "company_id": "DEMO",
  "sources": {"policy_1": {"title": "示例制度", "text": "公出住宿每晚最高300元。"}},
  "required_checks": {"travel_hotel": ["hotel_cap"]},
  "rules": [{
    "id": "hotel_2026",
    "check_id": "hotel_cap",
    "category": "travel_hotel",
    "source_id": "policy_1",
    "quote": "公出住宿每晚最高300元。",
    "locator": "第1条",
    "effective_from": "2026-01-01",
    "when": {"currency": "CNY"},
    "field": "nightly_cost",
    "monetary": true,
    "operator": "max",
    "value": "300",
    "label": "每晚住宿金额"
  }]
}
```

- 字段 `amount` 和 `currency` 取费用行本身，其他检查字段取 `facts`。`when` 支持值相等、允许值数组及 `eq / in / min / max / gt / lt` 条件。带日期规则核实际发生日期，起止日均包含。实际事实缺失时，先提示补证。
- 比较支持 `required`（有值）、`equals`、`one_of`（允许值数组）、`max` 和 `min`。有明确豁免条款时可用 `not_applicable`。用 `basis_field` 和 `rate` 表达里程等乘法标准。金额上限使用 `amount`，或对每晚住宿费等其他金额字段标注 `monetary: true`，以启用接近限额提示。
- 对规则提取，逐项对照原文条件、单位、证据、例外和数值。对缺字段、失效、没有适用分支或同一项目重叠冲突的规则，按 `policy_rechecks` 回查。字面引用校验用于确认存在出处，提取岗负责判断结构化含义与原文一致。
- 修订包使用相同公司及原文依据，提供受影响费用行所需的完整适用条款。程序只复算产生回查请求的行，其他费用沿用本次已有结果。来源中仍缺公司标准时，保留制度待确认结论。

金额上限规则可加 `aggregate: {"scope":"claim|person_month|trip|budget","categories":[...]}`。类别数组缺省时用当前规则类别。整单累计使用本单明细；个人月度使用报销人 ID 和实际发生月；出差及招待预算分别使用 `facts.trip_id`、`facts.budget_id`。历史范围通过报销单的 `aggregation` 提供：

- `history` 每行含 `company_id`、`claim_id`、`line_id`、`category`、`currency`、`amount`、`source`，并按范围填写 `claimant_id` 与 `occurred_at`、`trip_id` 或 `budget_id`。
- `coverage` 每项含 `company_id`、`scope`、`key`、`currency`、`categories` 和覆盖凭据 `source`。月度键为 `["员工ID","2026-10"]`，出差和预算键各为一个标识的数组。覆盖不足保留待核。同范围、同主体、同币种的本单及历史数据由程序累计。

### 风险扫描

`risk` 可提供 `time_zone`（IANA 时区或固定偏移）、`night_start`、`night_end`、`night_categories`、`calendar_region`、`working_dates`、`holiday_dates`、`near_limit_ratio` 与 `prior_invoices`。默认夜间为 22:00 至次日 06:00，适用于市内交通和招待。中国大陆日历覆盖 2024–2027 年的放假和调休，可用公司日期覆盖。其他地区可指定 `calendar_region: "weekly"` 并提供当地日历。票据连号、同销方同日多票、提前开票、接近金额上限和行程日期疑点作为风险线索，报告单列。

输出对每个费用行保留 `risk_scan`。可核实的业务解释记在该行 `facts.risk_time_explanation`，其引用同时填 `facts.risk_time_evidence_ref` 与该行 `evidence_refs`。风险岗还按 `focus_codes` 回看前岗已提疑点的原件。额外发现记在该行 `risk_observations` 数组，每项填写 `status`（`pass`、`pending`、`difference`）、面向人阅读的 `summary` 和已登记的 `evidence_refs`。夜间或非工作日是待核实信号，结论结合对应活动证据。

## 运行与交付

在项目根目录执行，示例中路径替换为本次已取得的证据和规则：

```powershell
$companyCode = 'DEMO'
$claimNo = 'DEMO-20261012-01'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$reportDir = Join-Path '成果/报销审核' $companyCode
New-Item -ItemType Directory -Path $reportDir -Force | Out-Null
python -B -X utf8 -m tools.reimbursement_review --claim work/claim.json --rules work/rules.json --report (Join-Path $reportDir "$claimNo-$stamp.md") --audit-json "work/$companyCode-$claimNo-$stamp-audit.json"
```

需要复算时加 `--refreshed-rules work/revised-rules.json`，并使用新的输出文件名。输出目录须已存在。报告用于人读，底稿记录费用分派、政策回查和风险扫描。最终发布给审核人的内容取报告，主审可按原件将差异改写成更具体的意见。
