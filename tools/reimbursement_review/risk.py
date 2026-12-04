"""Independent risk checks over normalized reimbursement lines.

`prior_invoices` is an optional list of earlier reimbursement records. Only a
record with a distinct claim_id and a source reference establishes a confirmed
cross-claim match. Night and calendar checks are indicators for review.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from itertools import groupby
import re
import unicodedata
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import calendar_cn


NIGHT_CATEGORIES = frozenset({"city_transport", "hospitality"})


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _normalized(value):
    return "".join(unicodedata.normalize("NFKC", _text(value)).casefold().split())


def _check(code, status, message):
    return {"code": "risk." + code, "status": status, "message": message}


def _time_zone(value):
    if not value:
        return None
    offset = re.fullmatch(r"([+-])(\d{2}):(\d{2})", value)
    if offset:
        hours, minutes = map(int, offset.group(2, 3))
        if hours >= 24 or minutes >= 60:
            raise ValueError("invalid UTC offset")
        sign = -1 if offset[1] == "-" else 1
        return timezone(timedelta(minutes=sign * (hours * 60 + minutes)))
    return ZoneInfo(value)


def _actual_time(value, zone):
    raw = _text(value)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw), None
        # A calendar date alone never implies a midnight transaction.
        if len(raw) < 16 or raw[10] not in "T ":
            return None, None
        moment = datetime.fromisoformat(raw)
        if moment.tzinfo is not None and zone is not None:
            moment = moment.astimezone(zone)
        return moment.date(), moment.time()
    except (ValueError, OverflowError):
        return None, None


def _dates(values):
    if not isinstance(values, list):
        raise ValueError("calendar must be a list of dates")
    return {date.fromisoformat(value) for value in values}


def _timing_config(context):
    errors = []
    zone = None
    try:
        zone = _time_zone(context.get("time_zone"))
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        errors.append("风险扫描时区无法识别，请核对公司所在地时区。")
    try:
        start = time.fromisoformat(context.get("night_start", "22:00"))
        end = time.fromisoformat(context.get("night_end", "06:00"))
        if start.tzinfo or end.tzinfo or start == end:
            raise ValueError("invalid night interval")
    except (ValueError, TypeError):
        start = end = None
        errors.append("夜间检查时段无效，请核对起止时间。")
    try:
        working = _dates(context.get("working_dates", []))
        holidays = _dates(context.get("holiday_dates", []))
    except (ValueError, TypeError):
        working = holidays = None
        errors.append("工作日历无法读取，请核对工作日及假日日期。")
    region = _text(context.get("calendar_region", "CN")).upper()
    if region not in {"CN", "WEEKLY"}:
        errors.append("风险扫描日历区域无法识别，请核对适用日历。")
    categories = context.get("night_categories", list(NIGHT_CATEGORIES))
    if not isinstance(categories, list) or not all(_text(category) for category in categories):
        categories = list(NIGHT_CATEGORIES)
        errors.append("夜间检查的费用类别无法读取，请核对配置。")
    return zone, start, end, working, holidays, region, set(categories), errors


def _ref_set(value):
    if isinstance(value, dict):
        return set(value)
    if isinstance(value, list):
        return {_text(item) for item in value if _text(item)}
    return set()


def _time_checks(line, context, timing):
    zone, start, end, working, holidays, region, night_categories, errors = timing
    checks = [_check("timing_config", "pending", " ".join(errors))] if errors else []
    occurred_on, occurred_time = _actual_time(line.get("occurred_at"), zone)
    if occurred_on is None:
        checks.append(_check("time_unavailable", "info", "费用实际发生日期和时点未取得，时段扫描未覆盖。"))
        return checks
    night_relevant = line.get("category") in night_categories
    if occurred_time is None:
        note = ("材料仅载实际发生日期，本项夜间时段扫描未覆盖。" if night_relevant
                else "材料仅载实际发生日期，本项按日期核对。")
        checks.append(_check("time_unavailable", "info", note))
    if occurred_on in (working or ()) and occurred_on in (holidays or ()):
        checks.append(_check("calendar_conflict", "pending", f"{occurred_on} 同时配置为工作日及假日，需核对日历。"))

    signals = []
    if night_relevant and occurred_time is not None and start is not None:
        night = (start <= occurred_time < end if start < end
                 else occurred_time >= start or occurred_time < end)
        if night:
            signals.append(f"实际发生时间 {occurred_time:%H:%M} 落在夜间时段")
    holiday_source = None
    if working is not None and holidays is not None and region in {"CN", "WEEKLY"}:
        official = calendar_cn.exception_for(occurred_on) if region == "CN" else None
        if occurred_on in holidays and occurred_on not in working:
            signals.append(f"发生日 {occurred_on} 为所提供日历的假日")
        elif occurred_on not in working:
            if official == "holiday":
                signals.append(f"发生日 {occurred_on} 落在放假安排")
                holiday_source = calendar_cn.SOURCES[occurred_on.year]
            elif official != "workday" and occurred_on.weekday() >= 5:
                signals.append(f"发生日 {occurred_on} 为周末")
    if not signals:
        return checks

    facts = line.get("facts") or {}
    reason = _text(facts.get("risk_time_explanation"))
    ref = _text(facts.get("risk_time_evidence_ref"))
    refs = (_ref_set(line.get("evidence_refs")) | _ref_set(facts.get("evidence_refs"))
            | _ref_set(context.get("evidence_refs")))
    prefix = "、".join(signals)
    if reason and ref in refs and ref:
        checks.append(_check("unusual_time", "pass", f"{prefix}，已有业务依据：{reason}（{ref}）。"))
    else:
        finding = _check("unusual_time", "signal", f"{prefix}，请核实该时段的业务事由及对应记录。")
        if holiday_source:
            finding["source"] = holiday_source
        checks.append(finding)
    return checks


def _invoice_key(invoice):
    number = _normalized(invoice.get("number"))
    tax_id = _normalized(invoice.get("seller_tax_id"))
    seller = _normalized(invoice.get("seller_name"))
    if number and (tax_id or seller):
        return number, ("tax_id", tax_id) if tax_id else ("seller", seller)
    return None


def _money(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    # Accept ordinary multi-currency precision without permitting context overflow.
    if number.is_finite() and number >= 0 and number.adjusted() <= 24 and number.as_tuple().exponent >= -12:
        return number
    return None


def _invoice_amount(invoice):
    for field in ("amount", "gross_amount", "total"):
        if invoice.get(field) is not None:
            return _money(invoice[field])
    return None


def _allocation(line, invoice_ids):
    allocated = line.get("invoice_allocations") or {}
    values = [_money(allocated[item]) for item in invoice_ids if item in allocated]
    if len(values) == 1 and values[0] is not None and values[0] > 0:
        return values[0]
    return None


def _shared_invoice_checks(lines, invoices):
    groups = defaultdict(dict)
    for line in lines:
        for invoice_id in dict.fromkeys(line.get("invoice_ids", [])):
            invoice = invoices.get(invoice_id, {})
            key = _invoice_key(invoice) or ("reference", invoice_id)
            groups[key].setdefault(line["id"], []).append(invoice_id)

    results = defaultdict(list)
    lines_by_id = {line["id"]: line for line in lines}
    for linked in groups.values():
        if len(linked) < 2:
            continue
        invoice_refs = list(dict.fromkeys(item for refs in linked.values() for item in refs))
        invoice = invoice_refs[0]
        label = _text(invoices.get(invoice, {}).get("number")) or invoice
        amounts = {_invoice_amount(invoices.get(item, {})) for item in invoice_refs}
        currencies = {_text(invoices.get(item, {}).get("currency")) for item in invoice_refs}
        allocations = [_allocation(lines_by_id[line_id], refs) for line_id, refs in linked.items()]
        if len(amounts) != 1 or None in amounts or len(currencies) != 1 or None in allocations:
            check = _check("shared_invoice", "pending", f"票据 {label} 对应多条费用，需核实票面金额及各行分配依据。")
        else:
            currency = next(iter(currencies))
            mismatched_currency = any(
                currency and _text(lines_by_id[line_id].get("currency")) not in ("", currency)
                for line_id in linked
            )
            with localcontext() as money_context:
                money_context.prec = 44
                allocated_total = sum(allocations, Decimal(0))
            available = next(iter(amounts))
            if mismatched_currency:
                check = _check("shared_invoice", "pending", f"票据 {label} 跨费用行的分配涉及不同币种，需核实换算依据。")
            elif allocated_total > available:
                check = _check("shared_invoice", "difference", f"票据 {label} 跨费用行分配 {allocated_total:f}，超过可用票面金额 {available:f}。")
            else:
                continue
        for line_id in linked:
            results[line_id].append(check.copy())
    return results


def _same_seller(invoice, prior):
    tax_id = _normalized(invoice.get("seller_tax_id"))
    prior_tax_id = _normalized(prior.get("seller_tax_id"))
    if tax_id and prior_tax_id:
        return tax_id == prior_tax_id
    name = _normalized(invoice.get("seller_name"))
    return bool(name and name == _normalized(prior.get("seller_name")))


def _previous_invoice_checks(line, invoices, history, claim_id):
    checks = []
    seen = set()
    for invoice_id in line.get("invoice_ids", []):
        invoice = invoices.get(invoice_id, {})
        key = _invoice_key(invoice)
        if key is None or key in seen:
            continue
        seen.add(key)
        candidates = [prior for prior in history.get(key[0], [])
                      if (not claim_id or _text(prior.get("claim_id")) != claim_id) and _same_seller(invoice, prior)]
        if not candidates:
            continue
        number = _text(invoice.get("number"))
        documented = next((prior for prior in candidates if claim_id and _text(prior.get("claim_id"))
                           and _text(prior.get("evidence_ref"))), None)
        if documented:
            checks.append(_check("prior_invoice", "difference", f"票据 {number} 已出现在历史报销单 {documented['claim_id']}（依据：{documented['evidence_ref']}）。"))
        else:
            checks.append(_check("prior_invoice", "pending", f"票据 {number} 命中历史记录，需核实关联报销单及已报销依据。"))
    return checks


def _invoice_pattern_checks(lines, invoices):
    """Summarize suspect issuance patterns without duplicating the same flag per row."""
    owners = {}
    for line in lines:
        for invoice_id in line.get("invoice_ids", ()):
            owners.setdefault(invoice_id, line["id"])

    seller_days = defaultdict(list)
    series = defaultdict(list)
    results = defaultdict(list)
    for invoice_id in owners:
        invoice = invoices.get(invoice_id, {})
        identity = _invoice_key(invoice)
        if identity is None:
            continue
        number, seller = identity
        issued_on, _ = _actual_time(invoice.get("invoice_date"), None)
        if issued_on:
            seller_days[(seller, issued_on)].append(invoice_id)
        if re.fullmatch(r"[0-9]{1,32}", number):
            kind = _normalized(invoice.get("type"))
            code = _normalized(invoice.get("invoice_code") or invoice.get("series"))
            series[(seller, kind, code, len(number))].append((int(number), invoice_id))

    def add(invoice_ids, code, message):
        refs = dict.fromkeys(_text(invoices[invoice_id].get("source")) for invoice_id in invoice_ids)
        finding = _check(code, "signal", message)
        source = "、".join(ref for ref in refs if ref)
        if source:
            finding["source"] = source
        results[owners[invoice_ids[0]]].append(finding)

    for (_, day), invoice_ids in seller_days.items():
        numbers = list(dict.fromkeys(_text(invoices[invoice_id]["number"]) for invoice_id in invoice_ids))
        if len(numbers) > 1:
            add(invoice_ids, "same_seller_day",
                f"同一销方于 {day} 开具 {len(numbers)} 张票据（{'、'.join(numbers)}），请核对是否属于同笔业务。")
    for rows in series.values():
        ordered = sorted(dict(rows).items())
        runs = groupby(enumerate(ordered), key=lambda entry: entry[1][0] - entry[0])
        for _, run in runs:
            invoice_ids = [item[1][1] for item in run]
            if len(invoice_ids) > 1:
                first, last = (_text(invoices[invoice_id]["number"]) for invoice_id in (invoice_ids[0], invoice_ids[-1]))
                add(invoice_ids, "consecutive_numbers",
                    f"同一销方出现 {len(invoice_ids)} 张连号票据（{first} 至 {last}），请核对交易或开票依据。")
    return results


def _date_consistency_checks(line, invoices, context, zone):
    checks = []
    occurred_on, _ = _actual_time(line.get("occurred_at"), zone)
    submitted_on, _ = _actual_time(line.get("submitted_at") or context.get("submitted_at"), zone)
    if submitted_on and occurred_on and submitted_on < occurred_on:
        checks.append(_check("submission_before_expense", "signal",
                             f"报销发起日 {submitted_on} 早于费用发生日 {occurred_on}，请核对期间或预支依据。"))
    for invoice_id in line.get("invoice_ids", ()):
        invoice = invoices.get(invoice_id, {})
        issued_on, _ = _actual_time(invoice.get("invoice_date"), None)
        if issued_on and occurred_on and issued_on < occurred_on:
            label = _text(invoice.get("number")) or "对应票据"
            finding = _check("invoice_before_expense", "signal",
                             f"票据 {label} 开票日 {issued_on} 早于费用发生日 {occurred_on}，请核对预订、预付或日期依据。")
            if _text(invoice.get("source")):
                finding["source"] = invoice["source"]
            checks.append(finding)

    if line.get("category") == "travel_hotel":
        facts = line.get("facts") or {}
        stay_start, stay_end, trip_start, trip_end = (
            _actual_time(facts.get(key), zone)[0] for key in ("stay_start", "stay_end", "trip_start", "trip_end")
        )
        if stay_start and stay_end and trip_start and trip_end:
            if stay_start > stay_end or trip_start > trip_end:
                checks.append(_check("stay_date_conflict", "signal", "住宿或出差记录的起止日期倒序，请核对原件。"))
            elif stay_start < trip_start or stay_end > trip_end:
                checks.append(_check("stay_outside_trip", "signal",
                                     f"住宿 {stay_start} 至 {stay_end} 超出出差行程 {trip_start} 至 {trip_end}，请核对变更或单独说明。"))
    return checks


def _near_limit_checks(line, ratio):
    if ratio is None:
        return []
    findings = []
    for item in line.get("checks", ()):
        if item.get("status") != "pass" or item.get("operator") != "max":
            continue
        # Only near-limit amounts are risk indicators. Other numeric policies can
        # express deadlines or counts, for which nearness is not a split-bill signal.
        if item.get("checked_field") != "amount" and not item.get("monetary"):
            continue
        actual, limit = _money(item.get("actual")), _money(item.get("limit"))
        if actual is None or not limit or not limit * ratio <= actual <= limit:
            continue
        message = f"金额 {actual:f} 达到适用上限 {limit:f} 的 {actual / limit:.0%}，请结合关联支出核对。"
        finding = _check("near_limit", "signal", message)
        if item.get("source"):
            finding["source"] = item["source"]
        findings.append(finding)
    return findings


def _evidence_checks(line, context):
    observations = line.get("risk_observations", [])
    if not isinstance(observations, list):
        return [_check("evidence", "pending", "有风险事项需要补充对应记录。")]
    refs = _ref_set(line.get("evidence_refs")) | _ref_set(context.get("evidence_refs"))
    checks = []
    for item in observations:
        if not isinstance(item, dict):
            checks.append(_check("evidence", "pending", "有风险事项需要补充对应记录。"))
            continue
        summary = _text(item.get("summary"))
        status = item.get("status")
        cited = _ref_set(item.get("evidence_refs"))
        if not summary or status not in ("pass", "pending", "difference", "signal") or not cited or not cited <= refs:
            checks.append(_check("evidence", "pending", "请补充该项风险判断对应的原始依据。"))
            continue
        checks.append({**_check("evidence", status, summary), "source": "；".join(sorted(cited))})
    return checks


def scan(lines, invoices, risk_context=None):
    """Return timing and duplication findings for every line in input order.

    Configuration fields: time_zone (IANA name or fixed offset), night_start,
    night_end, night_categories, calendar_region, working_dates, holiday_dates,
    evidence_refs, claim_id, submitted_at, near_limit_ratio and prior_invoices.
    Without an explicit time zone, keep the supplied local time. The default
    calendar region CN uses published 2024–2027 holiday and make-up schedules.
    """
    context = risk_context or {}
    timing = _timing_config(context)
    shared = _shared_invoice_checks(lines, invoices)
    patterns = _invoice_pattern_checks(lines, invoices)
    ratio = _money(context.get("near_limit_ratio", "0.90"))
    if ratio is not None and not 0 < ratio <= 1:
        ratio = None
    history = defaultdict(list)
    prior_records = context.get("prior_invoices", [])
    invalid_history = not isinstance(prior_records, list)
    if isinstance(prior_records, list):
        for prior in prior_records:
            key = _invoice_key(prior) if isinstance(prior, dict) else None
            if key is None:
                invalid_history = True
            else:
                history[key[0]].append(prior)

    results = []
    for line in lines:
        line_id = line["id"]
        priority = sorted(line.get("checks", []), key=lambda item: item.get("status") != "difference")
        focus = list(dict.fromkeys(item["code"] for item in priority
                                   if item.get("status") in {"difference", "pending"} and item.get("code")))
        checks = list(shared.get(line_id, []))
        checks.extend(patterns.get(line_id, []))
        claim_id = _text(context.get("claim_id")) or _text(line.get("claim_id"))
        checks.extend(_previous_invoice_checks(line, invoices, history, claim_id))
        if invalid_history and line.get("invoice_ids"):
            checks.append(_check("history_incomplete", "pending", "部分历史票据记录缺少票号或销售方，查重范围待核。"))
        if line.get("review_scope") != "invoice_only":
            checks.extend(_time_checks(line, context, timing))
            checks.extend(_date_consistency_checks(line, invoices, context, timing[0]))
            checks.extend(_near_limit_checks(line, ratio))
            checks.extend(_evidence_checks(line, context))
        results.append({"line_id": line_id, "checks": checks, "focus_codes": focus})
    return results
