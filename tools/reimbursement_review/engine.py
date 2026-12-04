"""Route a structured claim, review each expense line, and scan the whole claim."""

from collections import Counter
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from unicodedata import normalize

from tools.invoice_status import official_state

from .aggregate import validate_aggregation
from .policy import Policy
from .risk import scan
from .schema import validate_claim


TRAFFIC = {"city_transport", "courier", "private_car", "parking", "toll", "fuel"}
TAXI_METER_RECEIPT_TYPES = {"taxi_receipt", "出租车机打票", "出租车机打发票"}
TRAVEL = {"travel_transport", "travel_hotel", "travel_subsidy", "travel_other"}
LABELS = {
    "city_transport": "市内交通", "courier": "快递", "private_car": "私车公用",
    "parking": "停车", "toll": "过路费", "fuel": "加油费", "travel_transport": "城际交通",
    "travel_hotel": "出差住宿", "travel_subsidy": "出差补贴", "travel_other": "其他差旅",
    "hospitality": "招待", "general": "通用费用", "unclassified": "类别待核",
}
ALIASES = {
    "local_transport": "city_transport", "travel_local_transport": "city_transport",
    "市内交通": "city_transport", "市内交通费": "city_transport", "打车费": "city_transport",
    "差旅市内交通费": "city_transport",
    "快递费": "courier", "快递": "courier", "私车公用": "private_car",
    "私车公用补贴": "private_car", "里程补贴": "private_car",
    "parking_fee": "parking", "停车费": "parking", "过路费": "toll", "通行费": "toll",
    "travel": "travel_other", "差旅费": "travel_other", "差旅费报销": "travel_other",
    "差旅费用": "travel_other", "差旅其他费用": "travel_other", "travel_insurance": "travel_other",
    "差旅住宿": "travel_hotel", "差旅住宿费": "travel_hotel", "住宿费": "travel_hotel",
    "出差补贴": "travel_subsidy", "差旅补贴": "travel_subsidy",
    "出差津贴": "travel_subsidy", "差旅津贴": "travel_subsidy", "城际交通": "travel_transport",
    "城际交通费": "travel_transport", "差旅交通费": "travel_transport",
    "机票": "travel_transport", "机票费": "travel_transport",
    "火车票": "travel_transport", "火车票费": "travel_transport",
    "hospitality_meal": "hospitality", "hospitality_hotel": "hospitality",
    "hospitality_gift": "hospitality", "招待费": "hospitality", "业务招待费": "hospitality",
    "餐费": "hospitality", "招待餐费": "hospitality", "餐饮费": "hospitality",
    "高铁": "travel_transport", "高铁票": "travel_transport", "动车": "travel_transport",
    "动车票": "travel_transport", "酒店": "travel_hotel", "酒店住宿": "travel_hotel",
    "酒店费": "travel_hotel", "酒店住宿费": "travel_hotel",
    "网约车": "city_transport", "网约车费": "city_transport", "滴滴": "city_transport",
    "出租车": "city_transport", "出租车费": "city_transport", "地铁": "city_transport",
    "市内打车": "city_transport", "市内出租车费": "city_transport", "公交费": "city_transport",
    "etc": "toll", "etc通行费": "toll", "高速费": "toll", "路桥费": "toll",
    "加油费": "fuel", "油费": "fuel", "燃油费": "fuel", "燃料费": "fuel",
    "差旅费-差旅补贴": "travel_subsidy",
}
GENERAL_TYPES = {
    "办公": "office", "办公费": "office", "办公用品": "office", "办公用品费": "office",
    "水电费": "utilities", "水费": "utilities", "电费": "utilities", "办公水电": "utilities",
    "培训": "training", "培训费": "training", "会议": "meeting", "会议费": "meeting",
    "通讯费": "communication", "通信费": "communication", "电话费": "communication",
    "软件费": "software", "咨询费": "consulting", "福利费": "welfare",
    "公积金": "payroll_remittance", "公积金代缴": "payroll_remittance",
    "社保代缴": "payroll_remittance", "其他": "other", "其他费用": "other",
}
GROUP = {
    **dict.fromkeys(TRAFFIC, "traffic"),
    **dict.fromkeys(TRAVEL, "travel"),
    "hospitality": "hospitality", "general": "general", "unclassified": "unclassified",
}


def check(code, status, message):
    return {"code": code, "status": status, "message": message}


def text(value):
    return value.strip() if isinstance(value, str) else ""


def key(value):
    return "".join(normalize("NFKC", text(value)).casefold().split())


def money(value):
    if isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and 0 <= amount <= Decimal("9999999999999.99"):
            return amount if amount == amount.quantize(Decimal(".01")) else None
    except (InvalidOperation, ValueError):
        pass
    return None


def records(value, name):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError(f"{name}必须是由对象组成的数组。")
    return value


def unique_ids(rows, name):
    ids = [text(row.get("id")) for row in rows]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError(f"{name}需要非空且唯一的编号。")


def string_list(value):
    if not isinstance(value, list):
        return []
    return [text(item) for item in value if text(item)]


def stated_currency(value):
    return text(value).upper()


def datestr(line):
    """Use the actual activity date, never the invoice or submission date."""
    occurred = text(line.get("occurred_at"))
    try:
        return (date.fromisoformat(occurred) if len(occurred) == 10
                else datetime.fromisoformat(occurred.replace("Z", "+00:00")).date())
    except ValueError:
        return None


def category_name(value):
    return normalize("NFKC", text(value)).removeprefix("费用报销-").removeprefix("其他费用-").strip().casefold()


def classify(value):
    category = category_name(value)
    if not category:
        return "unclassified"
    if category in GENERAL_TYPES:
        return "general"
    normalized = ALIASES.get(category, category)
    return normalized if normalized in LABELS else "unclassified"


def collect_invoices(rows):
    """Consolidate repeat copies by known number and seller, retaining conflicts."""
    unique_ids(rows, "票据")
    invoices, aliases, signatures = {}, {}, {}
    for row in rows:
        invoice_id = text(row["id"])
        seller = key(row.get("seller_tax_id")) or key(row.get("seller_name"))
        number = key(row.get("number"))
        signature = (seller, number) if seller and number else None
        canonical = signatures.get(signature) if signature else None
        if canonical is None:
            invoices[invoice_id] = dict(row, id=invoice_id, conflicting_copies=False,
                                        currency=stated_currency(row.get("currency")))
            if signature:
                signatures[signature] = invoice_id
            canonical = invoice_id
        else:
            first = invoices[canonical]
            for field in ("amount", "currency", "buyer_name", "buyer_tax_id", "invoice_date", "official_status"):
                previous, current = first.get(field), row.get(field)
                if previous in (None, "") or current in (None, ""):
                    continue
                consistent = money(previous) == money(current) if field == "amount" else key(previous) == key(current)
                if not consistent:
                    first["conflicting_copies"] = True
        aliases[invoice_id] = canonical
    return invoices, aliases


def collect_lines(rows, aliases, currency):
    unique_ids(rows, "费用明细")
    lines = []
    for row in rows:
        ids = string_list(row.get("invoice_ids", []))
        allocations = row.get("invoice_allocations", {})
        facts = row.get("facts", {})
        if not isinstance(allocations, dict):
            raise ValueError("票据分配金额必须按票据编号提供。")
        if not isinstance(facts, dict):
            raise ValueError("费用事实必须按字段提供。")
        facts = dict(facts)
        subtype = GENERAL_TYPES.get(category_name(row.get("category")))
        if subtype:
            facts.setdefault("expense_type", subtype)
        normalized = {}
        for ref, amount in allocations.items():
            canonical = aliases.get(ref, ref)
            if canonical in normalized:
                raise ValueError("同一费用行对同一张发票只能分配一次金额。")
            if ref not in ids:
                raise ValueError("分配金额对应的发票需要先关联到费用行。")
            normalized[canonical] = amount
        lines.append(dict(row, id=text(row["id"]), category=classify(row.get("category")),
                          category_input=text(row.get("category")),
                          currency=stated_currency(row.get("currency")) or currency, facts=facts,
                          invoice_ids=list(dict.fromkeys(aliases.get(ref, ref) for ref in ids)),
                          invoice_allocations=normalized))
    return lines


def buyer_check(invoice, buyers, line, policy):
    name, tax_id = key(invoice.get("buyer_name")), key(invoice.get("buyer_tax_id"))
    if not name and not tax_id and key(invoice.get("type")) in TAXI_METER_RECEIPT_TYPES:
        return [], []
    if (name, tax_id) in buyers:
        return [], []
    mode = text(invoice.get("buyer_mode"))
    special = {"personal": "invoice_buyer_personal", "not_printed": "invoice_buyer_not_printed"}
    if mode not in special:
        status = "difference" if buyers and name and tax_id else "pending"
        message = ("发票购方名称与税号的组合不在本单已确认的购方范围内。"
                   if status == "difference" else "请补充发票购方名称、税号或已确认的购方资料。")
        return [check("invoice.buyer", status, message)], []
    # A declared exception still needs its own source-backed corporate rule.
    exception = dict(line, facts={
        **line["facts"], "expense_category": line["category"],
        "invoice_type": invoice.get("type"), "buyer_name": invoice.get("buyer_name"),
        "buyer_mode": mode,
    })
    checks, requests = policy.check(special[mode], exception, datestr(line))
    if not checks and not requests:
        requests = [{**check("invoice.buyer_exception_rule", "pending", "请回查本票购方例外的适用条款。"),
                     "line_id": line["id"], "category": special[mode]}]
    if ((mode == "personal" and not name) or not checks or requests
            or any(item["status"] != "pass" for item in checks)):
        return [check("invoice.buyer_exception", "pending", "请核实本票购方例外的适用条件和制度依据。")], requests
    return [], []


def amount_basis(line):
    if line["category"] == "travel_subsidy":
        return "invoice"
    supplied = text(line.get("amount_basis"))
    if supplied:
        return supplied
    return "subsidy" if line["category"] == "private_car" else "invoice"


def review_scope(line):
    if line["category"] != "travel_subsidy":
        return "full"
    ref = text(line["facts"].get("subsidy_replacement_ref"))
    if ref in string_list(line.get("evidence_refs")):
        return "invoice_only"
    return "excluded"


def policy_checks(line, policy, aggregation_context):
    checks, requests = policy.check(line["category"], line, datestr(line), aggregation_context=aggregation_context)
    if amount_basis(line) == "subsidy" and not any(
        item.get("checked_field") == "amount" and item.get("operator") in {"equals", "max", "one_of"}
        and not item.get("aggregate_scope")
        for item in checks
    ):
        finding = check("policy.subsidy_amount", "pending", "请确认能够核对本次实报补贴金额的适用制度依据。")
        checks.append(finding)
        requests.append({**finding, "category": line["category"], "line_id": line["id"]})
    return checks, requests


def official_check(invoice):
    type_name = key(invoice.get("type"))
    status = text(invoice.get("official_status"))
    source = text(invoice.get("official_status_source"))
    checkable = type_name not in TAXI_METER_RECEIPT_TYPES and (
        type_name in {"电子普通发票", "电子专用发票", "普通发票", "专用发票", "digital_invoice"}
        or type_name.startswith(("数电", "电子发票", "全电发票"))
        or ("增值税" in type_name and "发票" in type_name)
    )
    if not (status or checkable):
        return []
    state = official_state(status)
    if not source:
        return [check("invoice.official", "pending", "请补充本票的官方查验记录及来源。")]
    if state == "valid":
        return []
    if state == "invalid":
        finding = check("invoice.official", "difference", f"官方查验状态为「{status}」，请核对原票及处理记录。")
    elif state == "partial":
        finding = check("invoice.official", "pending", "发票已部分红冲，请核对冲减凭证和剩余有效金额。")
    else:
        finding = check("invoice.official", "pending", "请确认本票的官方查验结果。")
    return [{**finding, "source": source}]


def precheck(line, invoices, shared_counts, buyers, currency, policy):
    checks, requests = [], []
    ids = line["invoice_ids"]
    basis = amount_basis(line)
    if basis not in {"invoice", "subsidy"} or (basis == "subsidy" and line["category"] != "private_car"):
        checks.append(check("invoice.basis", "pending", "请确认本项金额按票据实报还是按适用补贴标准计量。"))
        basis = "invoice"
    if not ids and (basis == "invoice" or line["category"] == "private_car"):
        message = ("OA已注明使用替票报销差旅补贴，请补充对应发票。"
                   if line["review_scope"] == "invoice_only"
                   else "请补充本项对应的发票或经确认适用的票据依据。")
        checks.append(check("invoice.missing", "pending", message))
    amounts = []
    reliable = True
    ticket_currencies = {invoices[invoice_id]["currency"] for invoice_id in ids if invoice_id in invoices}
    known_currencies = (ticket_currencies | {currency, line["currency"]}) - {""}
    if len(known_currencies) > 1:
        checks.append(check("invoice.currency", "pending", "本项费用或票据涉及不同币种，请提供换算依据。"))
        reliable = False
    elif currency and "" in ticket_currencies:
        checks.append(check("invoice.currency", "pending", "请核对本项票据币种。"))
        reliable = False
    for invoice_id in ids:
        invoice = invoices.get(invoice_id)
        if not invoice:
            checks.append(check("invoice.reference", "pending", "本项关联的票据尚未取得，请补充原件。"))
            reliable = False
            continue
        if invoice["conflicting_copies"]:
            checks.append(check("invoice.copy_conflict", "pending", "同一张票的不同副本内容冲突，请核对原件。"))
            reliable = False
        if not text(invoice.get("source")) or not text(invoice.get("number")) or not text(invoice.get("invoice_date")):
            checks.append(check("invoice.fields", "pending", "请核实票据来源、票号或开票日期。"))
        checks.extend(official_check(invoice))
        buyer_checks, buyer_requests = buyer_check(invoice, buyers, line, policy)
        checks.extend(buyer_checks)
        requests.extend(buyer_requests)
        face = money(invoice.get("amount"))
        if face is None:
            checks.append(check("invoice.amount", "pending", "请核实原票价税合计。"))
            reliable = False
        if basis == "subsidy":
            continue
        allocation = line["invoice_allocations"].get(invoice_id)
        if allocation is None and shared_counts[invoice_id] > 1:
            checks.append(check("invoice.allocation", "pending", "本票关联多行，请提供各行实报金额的分配依据。"))
            reliable = False
        elif allocation is not None:
            share = money(allocation)
            if share is None or face is None:
                checks.append(check("invoice.allocation", "pending", "请核对本项票据分配金额。"))
                reliable = False
            elif not 0 < share <= face:
                checks.append(check("invoice.allocation", "difference", "本项分配额超出票面范围。"))
                reliable = False
            elif not string_list(line.get("evidence_refs")):
                checks.append(check("invoice.allocation", "pending", "请提供部分报销或金额分配的来源依据。"))
                reliable = False
            else:
                amounts.append(share)
        elif face is not None:
            amounts.append(face)
    if ids and reliable and basis == "invoice" and line["_amount"] is not None:
        actual = sum(amounts, Decimal(0))
        claimed = line["_amount"]
        status = "pass" if actual == claimed else "difference"
        message = (f"对应票据金额 {actual:.2f}，本项申报 {claimed:.2f} {currency}。" if currency
                   else f"对应票据数值 {actual:.2f}，本项申报数值 {claimed:.2f}。")
        checks.append(check("invoice.reconcile", status, message))
    return checks, requests


def fact_checks(line):
    checks = []
    if line["category"] == "unclassified":
        raw = line["category_input"]
        message = f"费用类别「{raw}」待核，请确认实际用途和适用类型。" if raw else "请确认本项费用的实际用途和类型。"
        checks.append(check("expense.category", "pending", message))
    if line["_amount"] is None:
        checks.append(check("expense.amount", "pending", "请确认本项实际申报金额。"))
    refs = string_list(line.get("evidence_refs"))
    if line.get("fact_status") == "conflict":
        checks.append(check("expense.fact", "difference" if refs else "pending",
                            "报销说明与支撑材料存在冲突，请核实实际事项。"
                            if refs else "申报事项存在未核实的冲突。"))
    elif line.get("fact_status") != "confirmed" or not refs or not text(line.get("purpose")) or datestr(line) is None:
        checks.append(check("expense.fact", "pending", "请补充本项实际事项、发生日期及对应材料。"))
    else:
        checks.append(check("expense.fact", "pass", "本项业务事实有对应材料。"))
    if line["invoice_ids"]:
        relation = line.get("invoice_match")
        if relation == "conflict":
            checks.append(check("expense.invoice_relation", "difference" if refs else "pending",
                                "请核对发票项目与实际报销事项之间的差异。"))
        elif relation != "matched" or not refs:
            checks.append(check("expense.invoice_relation", "pending", "请确认票据项目是否对应本项支出。"))
    return checks


def claim_checks(lines, active_lines, invoices, currency, total):
    if not active_lines:
        return []
    checks = []
    active_currencies = {line["currency"] for line in active_lines if line["currency"]}
    mixed = len(active_currencies | ({currency} if currency else set())) > 1
    if not currency:
        message = ("OA未填写币种，且费用行涉及不同币种，请确认申报币种和折算依据。" if mixed
                   else "OA未填写币种，请确认本次报销币种。")
        checks.append(check("claim.currency", "pending", message))
    elif mixed:
        checks.append(check("claim.currency", "pending", "费用行与整单币种不同，请提供已确认的折算金额和依据。"))
    if not mixed:
        available_currencies = {line["currency"] for line in lines if line["currency"]}
        amounts = [line["_amount"] for line in lines]
        if total is None or any(line["_amount"] is None for line in active_lines):
            checks.append(check("claim.amount", "pending", "请核对整单金额及纳入审核的各项实报金额。"))
        elif len(available_currencies | ({currency} if currency else set())) <= 1 and None not in amounts:
            line_total = sum(amounts, Decimal(0))
            message = (f"费用行实报合计 {line_total:.2f}，整单申报 {total:.2f} {currency}。" if currency
                       else f"费用行实报合计数值 {line_total:.2f}，整单申报数值 {total:.2f}。")
            checks.append(check("claim.amount", "pass" if line_total == total else "difference", message))
    attached_refs = {ref for line in lines for ref in line["invoice_ids"]}
    if set(invoices) - attached_refs:
        checks.append(check("claim.unassigned_invoices", "pending", "存在尚未对应到费用行的票据，请核对是否用于本次报销。"))
    return checks


def payment_checks(case, currency):
    payments = case.get("payments", [])
    if not payments:
        return []
    unique_ids(payments, "付款凭证")
    claimant = case.get("claimant") or {}
    claimant_name = key(claimant.get("name"))
    stated_payee = key(case.get("payee"))
    recorded_accounts = {(key(row.get("name")), key(row.get("account_ref"))) for row in case.get("approved_payees", [])
                         if key(row.get("name")) and key(row.get("account_ref")) and text(row.get("source"))}
    findings = []
    supported = [row for row in payments if text(row.get("source"))]
    if len(supported) != len(payments):
        findings.append(check("payment.source", "pending", "请补充付款凭证的原始来源。"))
    for row in supported:
        name, account = key(row.get("payee")), key(row.get("account_ref"))
        if not name or (not claimant_name and (name, account) not in recorded_accounts):
            findings.append(check("payment.payee", "pending", "请核实报销人和实际收款人，或提供已备案对公账户的依据。"))
        elif (stated_payee and name != stated_payee) or (name != claimant_name and (name, account) not in recorded_accounts):
            findings.append({**check("payment.payee", "difference", "付款凭证收款人与已确认的收款对象不一致。"),
                             "source": text(row["source"])})
        else:
            findings.append(check("payment.payee", "pass", "实际收款对象已核对。"))
    approved = money(case.get("approved_amount"))
    approval_source = text(case.get("approved_amount_source"))
    paid = [money(row.get("amount")) for row in supported]
    paid_currencies = {stated_currency(row.get("currency")) for row in supported}
    if approved is None or not approval_source:
        findings.append(check("payment.amount", "pending", "请提供独立的审定金额及其依据，以便核对实际付款。"))
    elif len(supported) != len(payments) or any(value is None or value <= 0 for value in paid):
        findings.append(check("payment.amount", "pending", "请补充或核实实际付款金额及凭证。"))
    elif not currency or paid_currencies != {currency}:
        findings.append(check("payment.currency", "pending", "请核对付款与审定币种及适用折算依据。"))
    else:
        actual = sum(paid, Decimal(0))
        status = "pass" if actual == approved else "difference"
        findings.append({**check("payment.amount", status, f"实付合计 {actual:.2f}，审定金额 {approved:.2f} {currency}。"),
                         "source": approval_source})
    return findings


def review(case, rules, refreshed_rules=None):
    """Review one claim without performing approval, payment or ledger writes."""
    validate_claim(case)
    claim_id, company_id = (text(case.get(field)) for field in ("id", "company_id"))
    if not claim_id or not company_id:
        raise ValueError("报销单须有单号和支付主体标识。")
    raw_currency = case.get("currency")
    currency = stated_currency(raw_currency)
    if ((raw_currency is not None and not isinstance(raw_currency, str))
            or (currency and (len(currency) != 3 or not currency.isascii() or not currency.isalpha()))):
        raise ValueError("已填写的报销币种须为三字母代码。")
    rows = records(case.get("lines"), "费用明细")
    if not rows:
        raise ValueError("至少提供一条费用明细。")
    invoices, aliases = collect_invoices(records(case.get("invoices", []), "票据"))
    lines = collect_lines(rows, aliases, currency)
    buyers = {(key(row.get("name")), key(row.get("tax_id")))
              for row in records(case.get("buyer_profiles", []), "已确认购方")
              if text(row.get("name")) and text(row.get("tax_id"))}
    policy = Policy(rules, company_id)
    refreshed = Policy(refreshed_rules, company_id) if refreshed_rules is not None else None
    aggregation = case.get("aggregation", {})
    validate_aggregation(aggregation)
    submission_date = datestr({"occurred_at": case.get("submitted_at")})
    for line in lines:
        line["_amount"] = money(line.get("amount"))
        line["review_scope"] = review_scope(line)
        line["checks"] = []
        actual_date = datestr(line)
        trip_end = datestr({"occurred_at": line["facts"].get("trip_end")})
        if submission_date and actual_date:
            line["facts"]["submission_lag_days"] = (submission_date - actual_date).days
        if submission_date and trip_end:
            line["facts"]["days_after_trip_end"] = (submission_date - trip_end).days
    active_lines = [line for line in lines if line["review_scope"] != "excluded"]
    aggregation_context = {
        **aggregation, "company_id": company_id, "claim_id": claim_id,
        "claimant": case.get("claimant") or {}, "lines": active_lines,
    }
    shared_counts = Counter(ref for line in active_lines for ref in line["invoice_ids"])
    requests, retried = [], []
    preliminary = {line["id"]: precheck(line, invoices, shared_counts, buyers, currency, policy)
                   for line in active_lines}
    for line in active_lines:
        invoice_checks, invoice_requests = preliminary[line["id"]]
        checks, missing = [], []
        full_review = line["review_scope"] == "full"
        category = line["category"]
        apply_policy = full_review and (
            GROUP[category] in {"travel", "hospitality", "traffic"}
            or (category == "general" and policy.has_rules(category))
        )
        if apply_policy:
            checks, missing = policy_checks(line, policy, aggregation_context)
        if refreshed is not None and (missing or invoice_requests):
            retried.append(line["id"])
            invoice_checks, invoice_requests = precheck(line, invoices, shared_counts, buyers, currency, refreshed)
            if apply_policy:
                checks, missing = policy_checks(line, refreshed, aggregation_context)
        requests.extend(invoice_requests)
        requests.extend(missing)
        line["checks"] = invoice_checks + (fact_checks(line) if full_review else []) + checks

    risk_context = case.get("risk", {})
    if not isinstance(risk_context, dict):
        raise ValueError("风险扫描配置须为对象。")
    risks = scan(active_lines, invoices, {**risk_context, "claim_id": claim_id, "submitted_at": case.get("submitted_at")})
    risk_by_id = {row["line_id"]: row["checks"] for row in risks}
    total = money(case.get("claim_total"))
    case_checks = claim_checks(lines, active_lines, invoices, currency, total)
    if active_lines:
        case_checks.extend(payment_checks(case, currency))
    output_lines = [
        {"id": line["id"], "category": line["category"], "label": LABELS[line["category"]],
         "purpose": text(line.get("purpose")), "occurred_at": text(line.get("occurred_at")),
         "evidence_refs": string_list(line.get("evidence_refs")),
         "reviewer": GROUP[line["category"]], "amount": (f"{line['_amount']:.2f}" if line["_amount"] is not None else None),
         "review_scope": line["review_scope"], "checks": line["checks"], "risk_checks": risk_by_id.get(line["id"], [])}
        for line in lines
    ]
    statuses = {item["status"] for item in case_checks}
    statuses.update(item["status"] for line in output_lines for field in ("checks", "risk_checks") for item in line[field])
    if requests:
        statuses.add("pending")
    status = "difference" if "difference" in statuses else "pending" if "pending" in statuses else "pass"
    if not active_lines:
        status = "not_applicable"
    return {"case_id": claim_id, "company_id": company_id, "currency": currency or None,
            "amount": f"{total:.2f}" if total is not None else None,
            "status": status, "checks": case_checks, "lines": output_lines,
            "policy_rechecks": requests, "policy_retried_lines": retried, "risk_scan": risks}
