"""Reject misspelled input keys before they can become audit findings."""

from difflib import get_close_matches


CLAIM = set("id company_id currency claim_total submitted_at claimant payee approved_amount approved_amount_source approved_payees payments buyer_profiles invoices lines risk aggregation".split())
INVOICE = set("id number type invoice_code series invoice_date seller_name seller_tax_id buyer_name buyer_tax_id buyer_mode currency amount source official_status official_status_source signature_status signature_status_source".split())
LINE = set("id category purpose amount currency occurred_at submitted_at evidence_refs fact_status invoice_ids invoice_match facts invoice_allocations amount_basis risk_observations".split())
RISK = set("time_zone night_start night_end working_dates holiday_dates calendar_region near_limit_ratio night_categories prior_invoices evidence_refs".split())


def validate_fields(value, allowed, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path}必须是对象。")
    for name in value:
        if name not in allowed:
            matches = get_close_matches(str(name), sorted(allowed), n=1, cutoff=0.65)
            suggestion = f"，请确认是否应为 {matches[0]}" if matches else ""
            raise ValueError(f"{path}.{name} 是未知字段{suggestion}。")


def _rows(parent, field, allowed, path):
    rows = parent.get(field, [])
    if not isinstance(rows, list):
        raise ValueError(f"{path}.{field}必须是数组。")
    for index, item in enumerate(rows):
        validate_fields(item, allowed, f"{path}.{field}[{index}]")
    return rows


def _refs(parent, field, path):
    if field in parent:
        refs = parent[field]
        if not isinstance(refs, list) or any(not isinstance(item, str) or not item.strip() for item in refs):
            raise ValueError(f"{path}.{field}必须是由非空字符串组成的数组。")


def validate_claim(claim):
    validate_fields(claim, CLAIM, "claim")
    _rows(claim, "invoices", INVOICE, "claim")
    _rows(claim, "buyer_profiles", {"name", "tax_id"}, "claim")
    _rows(claim, "approved_payees", {"name", "account_ref", "source"}, "claim")
    _rows(claim, "payments", {"id", "payee", "account_ref", "amount", "currency", "source"}, "claim")
    if claim.get("claimant") is not None:
        validate_fields(claim["claimant"], {"id", "name", "department", "grade"}, "claim.claimant")
    for index, line in enumerate(_rows(claim, "lines", LINE, "claim")):
        path = f"claim.lines[{index}]"
        _refs(line, "invoice_ids", path)
        _refs(line, "evidence_refs", path)
        for j, item in enumerate(_rows(line, "risk_observations", {"status", "summary", "evidence_refs"}, path)):
            _refs(item, "evidence_refs", f"{path}.risk_observations[{j}]")
    risk = claim.get("risk", {})
    validate_fields(risk, RISK, "claim.risk")
    _rows(risk, "prior_invoices", set("number seller_tax_id seller_name claim_id evidence_ref type invoice_date invoice_code series".split()), "claim.risk")
