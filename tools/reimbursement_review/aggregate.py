"""Totals for one company, expense scope and currency, with explicit history coverage."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches


SCOPES = {"claim": "本单", "person_month": "该人员当月", "trip": "本次出差", "budget": "该预算"}
MAX_AMOUNT = Decimal("9999999999999.99")
HISTORY_FIELDS = {"company_id", "claim_id", "line_id", "category", "currency", "amount", "occurred_at",
                  "claimant_id", "trip_id", "budget_id", "source"}
COVERAGE_FIELDS = {"company_id", "scope", "key", "currency", "categories", "source"}


def reject_unknown(data, allowed, path):
    unknown = sorted(set(data) - allowed, key=str)
    if unknown:
        key = unknown[0]
        near = get_close_matches(str(key), sorted(allowed), n=1, cutoff=.65)
        hint = f"。是否为 {near[0]}？" if near else "。"
        raise ValueError(f"未知字段 {path}.{key}{hint}")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def validate_aggregation(data):
    """Validate explicit history and completeness assertions once at input."""
    if not isinstance(data, dict):
        raise ValueError("aggregation 须为对象。")
    reject_unknown(data, {"history", "coverage"}, "aggregation")
    for kind, allowed in (("history", HISTORY_FIELDS), ("coverage", COVERAGE_FIELDS)):
        entries = data.get(kind, [])
        if not isinstance(entries, list):
            raise ValueError(f"aggregation.{kind} 须为数组。")
        for index, record in enumerate(entries):
            path = f"aggregation.{kind}[{index}]"
            if not isinstance(record, dict):
                raise ValueError(f"{path} 须为对象。")
            reject_unknown(record, allowed, path)
            for key, value in record.items():
                if key in {"key", "categories"}:
                    if not isinstance(value, list) or not value or any(not _text(item) for item in value):
                        raise ValueError(f"{path}.{key} 须为非空文本数组。")
                elif key == "amount":
                    if _amount(value) is None:
                        raise ValueError(f"{path}.{key} 须为有效的非负金额。")
                elif value is not None and not isinstance(value, str):
                    raise ValueError(f"{path}.{key} 须为文本。")
            required = {"company_id", "claim_id", "line_id", "category"} if kind == "history" else {
                "company_id", "scope", "key", "currency", "categories", "source",
            }
            if kind == "history" and "amount" not in record:
                raise ValueError(f"{path}.amount 须提供历史金额。")
            for key in sorted(required):
                value = record.get(key)
                if not value or (isinstance(value, str) and not value.strip()):
                    raise ValueError(f"{path}.{key} 须提供有效值。")
            if kind == "coverage":
                scope = record["scope"]
                if scope not in SCOPES or scope == "claim":
                    raise ValueError(f"{path}.scope 须为 person_month、trip 或 budget。")
                expected = 2 if scope == "person_month" else 1
                if len(record["key"]) != expected:
                    raise ValueError(f"{path}.key 长度和累计范围不一致。")


def _month(value):
    value = _text(value)
    try:
        day = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(
            value.replace("Z", "+00:00")
        ).date()
    except ValueError:
        return ""
    return f"{day.year:04d}-{day.month:02d}"


def _amount(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        value = Decimal(str(value))
        if value.is_finite() and 0 <= value <= MAX_AMOUNT:
            return value if value == value.quantize(Decimal(".01")) else None
    except (InvalidOperation, ValueError):
        pass
    return None


def _key(scope, row, claimant_id, claim_id, *, historical=False, occurred_on=None):
    if scope == "claim":
        return (claim_id,)
    if scope == "person_month":
        person = _text(row.get("claimant_id")) if historical else claimant_id
        month = f"{occurred_on.year:04d}-{occurred_on.month:02d}" if occurred_on else _month(row.get("occurred_at"))
        return person, month
    owner = row if historical else (row.get("facts") or {})
    return (_text(owner.get(f"{scope}_id")),)


def _matches(key, expected):
    """Unknown key parts can belong to the same group until they are evidenced."""
    return all(not actual or actual == wanted for actual, wanted in zip(key, expected))


def _coverage_source(records, company, scope, key, currency, categories):
    for record in records:
        if not isinstance(record, dict):
            continue
        covered = record.get("categories")
        if (record.get("company_id") == company and record.get("scope") == scope
                and record.get("key") == list(key) and _text(record.get("currency")).upper() == currency
                and isinstance(covered, list) and categories <= {_text(value) for value in covered}
                and _text(record.get("source"))):
            return _text(record["source"])
    return ""


def totals(rule, line, occurred_on, context):
    """Yield amounts and audit metadata, or a specific evidence gap."""
    scope, categories = rule["aggregate"]
    scope_name = SCOPES[scope]
    company = _text(context.get("company_id"))
    claim_id = _text(context.get("claim_id"))
    claimant = context.get("claimant")
    person = _text(claimant.get("id")) if isinstance(claimant, dict) else ""
    key = _key(scope, line, person, claim_id, occurred_on=occurred_on)
    currency = _text(line.get("currency")).upper()
    detail = {"aggregate_scope": scope, "aggregate_key": list(key)}
    if not company or not claim_id or not all(key) or not currency:
        return detail, f"请补充{scope_name}累计核对所需的范围标识或币种。"
    coverage = ""
    if scope != "claim":
        coverage = _coverage_source(context.get("coverage", []), company, scope, key, currency, categories)
        if not coverage:
            return detail, f"请提供{scope_name}同范围、同币种的完整历史报销或预算占用记录。"
    current = []
    known_current = set()
    for row in context.get("lines", []):
        if row.get("review_scope") == "excluded" or row.get("category") not in categories | {"unclassified"}:
            continue
        row_key = _key(scope, row, person, claim_id,
                       occurred_on=occurred_on if row.get("id") == line.get("id") else None)
        if not _matches(row_key, key):
            continue
        if row_key != key or row.get("category") == "unclassified":
            return detail, f"请确认{scope_name}累计范围内尚未确定归属的费用。"
        value = _amount(row.get("_amount", row.get("amount")))
        identifier = _text(row.get("id"))
        if _text(row.get("currency")).upper() != currency or value is None:
            return detail, f"请核对{scope_name}累计范围内费用的金额、币种及折算依据。"
        if not identifier or identifier in known_current:
            return detail, f"请核对{scope_name}累计范围内费用行编号及重复记录。"
        known_current.add(identifier)
        current.append((row, value))
    if _text(line.get("id")) not in known_current:
        return detail, f"请核对本费用行是否纳入{scope_name}累计范围。"
    previous = {}
    if scope != "claim":
        for row in context.get("history", []):
            if (not isinstance(row, dict) or row.get("company_id") != company
                    or row.get("category") not in categories or _text(row.get("claim_id")) == claim_id):
                continue
            row_key = _key(scope, row, person, claim_id, historical=True)
            if not _matches(row_key, key):
                continue
            entry = (_text(row.get("claim_id")), _text(row.get("line_id")))
            value = _amount(row.get("amount"))
            if (row_key != key or not all(entry) or not _text(row.get("source"))
                    or _text(row.get("currency")).upper() != currency or value is None):
                return detail, f"请核对{scope_name}历史费用的归属、金额、币种和依据。"
            signature = (row.get("category"), value)
            if entry in previous and previous[entry] != signature:
                return detail, f"{scope_name}历史费用存在重复且不一致的记录，请核实后再累计。"
            previous[entry] = signature
    return {
        **detail,
        "current": sum((value for _, value in current), Decimal(0)),
        "previous": sum((value for _, value in previous.values()), Decimal(0)),
        "current_lines": [row for row, _ in current],
        "coverage_source": coverage,
    }, None
