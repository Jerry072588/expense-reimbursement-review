"""Human-readable report from an explicit subset of the review data."""

import html
import re


DECISIONS = {
    "pass": "已完成适用项目核对，建议提交审批",
    "pending": "部分事项需补充或确认",
    "difference": "发现差异，建议核实后再审",
    "not_applicable": "本次无适用审核项目",
}
FINDING_LABELS = {"difference": "差异", "pending": "待补", "signal": "风险线索"}


def plain(value):
    compact = " ".join(str(value).split())
    return re.sub(r"([\\`*_[\]{}|])", r"\\\1", html.escape(compact))


def findings(checks, status, unresolved_rules=None):
    result = {}
    for item in checks:
        if item["status"] != status:
            continue
        request = (unresolved_rules or {}).get(item["code"])
        message = plain((request or {}).get("public_message") or item.get("public_message") or item["message"])
        if item.get("source"):
            message += f" 依据《{plain(item['source'])}》。"
        if message:
            result[f"【{FINDING_LABELS[status]}】{message}"] = None
    return list(result)


def expense_heading(line, index, unit):
    heading = [plain(line["label"])]
    if line.get("amount") is not None:
        heading.append(f"{line['amount']}{unit}")
    if line.get("occurred_at"):
        heading.append(plain(line["occurred_at"].replace("T", " ", 1)))
    if line.get("purpose"):
        purpose = line["purpose"]
        heading.append(plain(purpose if len(purpose) <= 120 else purpose[:117] + "…"))
    refs = line.get("evidence_refs", [])
    if refs:
        heading.append(f"来源 {plain(refs[0])}")
    return f"第 {index} 项（{' · '.join(heading)}）。"


def render_report(result):
    """Keep original findings, omit audit traces, internal codes and passed checks."""
    amount = result["amount"]
    currency = result["currency"]
    unit = f" {currency}" if currency else ""
    total = f"{amount}{unit}" if amount is not None else "待核"
    amount_label = "报销金额数值" if not currency and amount is not None else "报销金额"
    excluded = sum(line.get("review_scope") == "excluded" for line in result["lines"])
    invoice_only = sum(line.get("review_scope") == "invoice_only" for line in result["lines"])
    decision = DECISIONS[result["status"]]
    has_signals = any(item["status"] == "signal" for line in result["lines"] for item in line["checks"] + line["risk_checks"])
    if result["status"] == "pass":
        if has_signals:
            decision = "适用项目已核对，详见风险线索"
        elif excluded or invoice_only:
            decision = "本次纳入的项目核对完成"
    parts = [f"# 费用报销审核 · {plain(result['case_id'])}", "",
             f"{amount_label} {total}。**{decision}。**"]
    if excluded:
        parts += ["", f"{excluded} 项常规差旅补贴不纳入本次报销审核。"]
    if invoice_only:
        parts += ["", f"{invoice_only} 项明确以替票报销的差旅补贴仅核发票。"]
    if not currency:
        amount_matches = any(item["code"] == "claim.amount" and item["status"] == "pass" for item in result["checks"])
        matched_tickets = sum(
            any(item["code"] == "invoice.reconcile" and item["status"] == "pass" for item in line["checks"])
            for line in result["lines"]
        )
        summary = []
        if amount_matches:
            summary.append("费用明细合计与整单申报数值一致。")
        if matched_tickets:
            summary.append(f"{matched_tickets} 项费用的票据金额与申报数值一致。")
        if summary:
            parts += ["", "".join(summary)]
    unresolved = {}
    for item in result.get("policy_rechecks", []):
        unresolved.setdefault(item["line_id"], {})[item["code"]] = item
    displayed = set()
    for status, title in (("difference", "明确差异"), ("pending", "待补充或确认"), ("signal", "风险线索")):
        issues = [f"- 整单。{message}" for message in findings(result["checks"], status)]
        for index, line in enumerate(result["lines"], 1):
            if line.get("review_scope") == "excluded":
                continue
            line_issues = findings(line["checks"] + line["risk_checks"], status, unresolved.get(line["id"]))
            if line_issues:
                displayed.add(index)
                issues.append("- " + expense_heading(line, index, unit) + " ".join(line_issues))
        if issues:
            parts += ["", f"## {title}", "", *issues]
    normal_count = len(result["lines"]) - excluded - len(displayed)
    if normal_count:
        parts += ["", f"其余 {normal_count} 项的适用检查已完成。"
                  if displayed else f"{normal_count} 项费用的适用检查已完成。"]
    return "\n".join(parts) + "\n"
