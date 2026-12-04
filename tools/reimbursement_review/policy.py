"""Validate source-anchored company rules and evaluate a single expense line."""

from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date
from decimal import Decimal, DecimalException
from math import isfinite

from .aggregate import MAX_AMOUNT, SCOPES, reject_unknown, totals


OPERATORS = {"required", "equals", "max", "min", "one_of", "not_applicable"}
CONDITION_KEYS = {"eq", "in", "min", "max", "gt", "lt"}
POLICY_FIELDS = {"company_id", "sources", "rules", "required_checks"}
RULE_FIELDS = {"id", "check_id", "category", "source_id", "quote", "locator", "effective_from", "effective_to",
               "when", "field", "operator", "value", "basis_field", "rate", "label", "aggregate", "monetary"}
POLICY_REQUIRED_CATEGORIES = {
    "city_transport", "courier", "private_car", "parking", "toll", "fuel",
    "travel", "travel_transport", "travel_hotel", "travel_subsidy", "travel_other",
    "travel_insurance", "hospitality",
}


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _present(value):
    return value is not None and not (
        isinstance(value, (str, list, tuple, dict)) and not value
    ) and (not isinstance(value, str) or bool(value.strip()))


def _scalar(value):
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, float):
        return isfinite(value)
    return isinstance(value, (str, int, bool)) and _present(value)


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        result = Decimal(str(value).strip())
    except (DecimalException, ValueError):
        return None
    return result if result.is_finite() else None


def _date(value):
    if not isinstance(value, str):
        raise ValueError("日期须为 YYYY-MM-DD")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("日期须为 YYYY-MM-DD")
    return parsed


def _field(line, name):
    if name in {"amount", "currency"}:
        return line.get(name)
    if name.startswith("claimant."):
        return (line.get("_claimant") or {}).get(name.removeprefix("claimant."))
    facts = line.get("facts")
    return facts.get(name) if isinstance(facts, dict) else None


def _same(actual, expected):
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is bool and actual is expected
    if isinstance(expected, (int, float, Decimal)):
        return _decimal(actual) == _decimal(expected)
    return isinstance(actual, str) and actual.strip() == expected.strip()


def _validate_condition(condition):
    if isinstance(condition, list):
        return bool(condition) and all(_scalar(value) for value in condition)
    if not isinstance(condition, dict):
        return _scalar(condition)
    if not condition or set(condition) - CONDITION_KEYS:
        return False
    for key, value in condition.items():
        if key == "in":
            if not isinstance(value, list) or not value or not all(_scalar(item) for item in value):
                return False
        elif key == "eq":
            if not _scalar(value):
                return False
        elif _decimal(value) is None:
            return False
    lower = [_decimal(condition[k]) for k in ("min", "gt") if k in condition]
    upper = [_decimal(condition[k]) for k in ("max", "lt") if k in condition]
    if lower and upper:
        a, b = max(lower), min(upper)
        if a > b or (a == b and (
            ("gt" in condition and _decimal(condition["gt"]) == a) or
            ("lt" in condition and _decimal(condition["lt"]) == b)
        )):
            return False
    if "eq" in condition:
        return _condition_matches(condition["eq"], condition) is True
    if "in" in condition:
        return any(_condition_matches(item, condition) is True for item in condition["in"])
    return True


def _condition_matches(actual, condition):
    if isinstance(condition, list):
        return any(_same(actual, expected) for expected in condition)
    if not isinstance(condition, dict):
        return _same(actual, condition)
    if "eq" in condition and not _same(actual, condition["eq"]):
        return False
    if "in" in condition and not any(_same(actual, item) for item in condition["in"]):
        return False
    numeric = set(condition) & {"min", "max", "gt", "lt"}
    if not numeric:
        return True
    value = _decimal(actual)
    if value is None:
        return None
    return (
        ("min" not in condition or value >= _decimal(condition["min"])) and
        ("max" not in condition or value <= _decimal(condition["max"])) and
        ("gt" not in condition or value > _decimal(condition["gt"])) and
        ("lt" not in condition or value < _decimal(condition["lt"]))
    )


def _applicability(rule, line, occurred_on):
    if occurred_on is not None and (
        (rule["start"] is not None and occurred_on < rule["start"]) or
        (rule["end"] is not None and occurred_on > rule["end"])
    ):
        return False, []
    missing = []
    if occurred_on is None and (rule["start"] is not None or rule["end"] is not None):
        missing.append("费用发生日期")
    for field, condition in rule["when"].items():
        value = _field(line, field)
        outcome = _condition_matches(value, condition) if _present(value) else None
        if outcome is False:
            return False, []
        if outcome is None:
            missing.append(field)
    return (None if missing else True), missing


def _result(code, status, message, source=None):
    item = {"code": code, "status": status, "message": message}
    if source:
        item["source"] = source
    return item


class Policy:
    """Company policy extracted into structured, attributable checks."""

    def __init__(self, data, company_id):
        self.issues = []
        self._rules = defaultdict(list)
        self._invalid = defaultdict(list)
        self._invalid_checks = defaultdict(set)
        self._required = {}
        self._declared = set()
        if isinstance(data, dict):
            reject_unknown(data, POLICY_FIELDS, "规则包")
            self._validate_keys(data)
            if isinstance(data.get("rules"), list):
                self._declared.update(_text(rule.get("category")) for rule in data["rules"]
                                      if isinstance(rule, dict))
            if isinstance(data.get("required_checks"), dict):
                self._declared.update(data["required_checks"])
        if not isinstance(data, dict) or not _text(company_id) or data.get("company_id") != company_id:
            self.issues.append("公司制度资料缺失或主体与本单不一致。")
            return
        sources = data.get("sources")
        if not isinstance(sources, dict):
            self.issues.append("规则包缺少制度原文来源。")
            sources = {}
        rules = data.get("rules")
        if not isinstance(rules, list):
            self.issues.append("规则包缺少规则清单。")
            return
        counts = Counter(_text(rule.get("id")) for rule in rules if isinstance(rule, dict))
        for record in rules:
            category = _text(record.get("category")) if isinstance(record, dict) else ""
            rule_id = _text(record.get("id")) if isinstance(record, dict) else ""
            try:
                if not rule_id or counts[rule_id] != 1:
                    raise ValueError("规则编号缺失或重复")
                valid = self._parse(record, sources)
            except ValueError as exc:
                target = self._invalid[category] if category else self.issues
                target.append(f"规则 {rule_id or '（未编号）'}：{exc}。")
                if category and _text(record.get("check_id")):
                    self._invalid_checks[category].add(_text(record["check_id"]))
            else:
                self._rules[category].append(valid)
        required = data.get("required_checks", {})
        if not isinstance(required, dict):
            self.issues.append("规则包的必查项目清单无效。")
            return
        for category, check_ids in required.items():
            if not (_text(category) and isinstance(check_ids, list)
                    and all(_text(check_id) for check_id in check_ids)):
                self._invalid[category].append("该类别的必查项目清单无效。")
                continue
            self._required[category] = set(check_ids)

    @staticmethod
    def _validate_keys(data):
        sources = data.get("sources")
        if isinstance(sources, dict):
            for key, source in sources.items():
                if isinstance(source, dict):
                    reject_unknown(source, {"title", "text"}, f"sources.{key}")
        rules = data.get("rules")
        if not isinstance(rules, list):
            return
        for index, rule in enumerate(rules):
            if not isinstance(rule, dict):
                continue
            path = f"rules[{index}]"
            reject_unknown(rule, RULE_FIELDS, path)
            aggregate = rule.get("aggregate")
            if isinstance(aggregate, dict):
                reject_unknown(aggregate, {"scope", "categories"}, f"{path}.aggregate")
            conditions = rule.get("when")
            if isinstance(conditions, dict):
                for name, condition in conditions.items():
                    if isinstance(condition, dict):
                        reject_unknown(condition, CONDITION_KEYS, f"{path}.when.{name}")

    def has_rules(self, category):
        """Check an optional class when a rule was supplied, even if malformed."""
        return category in self._declared

    @staticmethod
    def _parse(rule, sources):
        for name in ("check_id", "category", "source_id", "quote", "locator"):
            if not _text(rule.get(name)):
                raise ValueError(f"缺少 {name}")
        source = sources.get(rule["source_id"])
        if not isinstance(source, dict) or not _text(source.get("title")) or not _text(source.get("text")):
            raise ValueError("找不到制度名称及原文")
        if rule["quote"].strip() not in source["text"]:
            raise ValueError("引用与制度原文不一致")
        try:
            start = None if rule.get("effective_from") is None else _date(rule["effective_from"])
            end = None if rule.get("effective_to") is None else _date(rule["effective_to"])
        except ValueError as exc:
            raise ValueError("适用起止日期无效") from exc
        if start is not None and end is not None and start > end:
            raise ValueError("生效日期晚于截止日期")
        conditions = rule.get("when", {})
        if not isinstance(conditions, dict) or not all(
            _text(name) and _validate_condition(condition) for name, condition in conditions.items()
        ):
            raise ValueError("适用条件无效或互相矛盾")
        operator = _text(rule.get("operator"))
        if operator not in OPERATORS:
            raise ValueError("未指定受支持的判定方法")
        field = _text(rule.get("field"))
        if not field and operator != "not_applicable":
            raise ValueError("缺少要核对的事实字段")
        monetary = rule.get("monetary", field == "amount")
        if not isinstance(monetary, bool):
            raise ValueError("monetary 须为布尔值")
        rate = None
        basis = rule.get("basis_field")
        expected = rule.get("value")
        if "basis_field" in rule:
            if (not _text(basis) or basis == field or "value" in rule
                    or operator not in {"equals", "max", "min"}):
                raise ValueError("计量依据字段无效或与固定标准并存")
            rate = _decimal(rule.get("rate"))
            if rate is None or rate < 0:
                raise ValueError("计量标准缺失或无效")
        elif "rate" in rule:
            raise ValueError("计量标准缺少计量依据字段")
        elif operator in {"required", "not_applicable"}:
            if "value" in rule:
                raise ValueError("该判定方法不接受比较标准")
        elif operator == "one_of":
            if not isinstance(expected, list) or not expected or not all(_scalar(item) for item in expected):
                raise ValueError("缺少有效的允许值清单")
            if field == "amount":
                expected = [_decimal(item) for item in expected]
                if any(item is None for item in expected):
                    raise ValueError("允许金额必须为有效数值")
            expected = tuple(expected)
        elif operator in {"max", "min"} or field == "amount":
            expected = _decimal(expected)
            if expected is None:
                raise ValueError("金额或限额标准缺失或无效")
        elif not _scalar(expected):
            raise ValueError("比较标准缺失或无效")
        aggregate = None
        if "aggregate" in rule:
            settings = rule["aggregate"]
            if not isinstance(settings, dict) or field != "amount" or operator != "max":
                raise ValueError("累计规则须使用 amount 和 max 判定")
            scope = _text(settings.get("scope"))
            if scope not in SCOPES:
                raise ValueError("累计范围须为 claim、person_month、trip 或 budget")
            category = rule["category"]
            categories = settings.get("categories", [category])
            if (not isinstance(categories, list) or not all(_text(item) for item in categories)
                    or category not in categories):
                raise ValueError("累计费用类型须为包含当前规则类别的类型清单")
            if expected is not None and not 0 <= expected <= MAX_AMOUNT:
                raise ValueError("累计限额超出有效金额范围")
            aggregate = scope, frozenset(categories)
        return {
            "id": rule["id"],
            "check_id": rule["check_id"],
            "field": field,
            "operator": operator,
            "monetary": monetary,
            "expected": expected,
            "basis": basis,
            "rate": rate,
            "aggregate": aggregate,
            "start": start,
            "end": end,
            "when": deepcopy(conditions),
            "label": _text(rule.get("label")) or field or rule["check_id"],
            "source": f'{source["title"]} · {rule["locator"]}',
        }

    @staticmethod
    def _evaluate(rule, line, occurred_on, aggregation_context):
        code = f'policy.{rule["check_id"]}'
        label = rule["label"]
        source = rule["source"]
        value = _field(line, rule["field"])
        operator = rule["operator"]
        aggregate_data = {}
        aggregate_detail = {}
        if rule["aggregate"] is not None:
            aggregate_data, problem = totals(rule, line, occurred_on, aggregation_context)
            aggregate_detail = {name: aggregate_data[name] for name in ("aggregate_scope", "aggregate_key")}
            if problem:
                return {**_result(code, "pending", problem, source), **aggregate_detail}
            prior = aggregate_data["previous"]
            current = aggregate_data["current"]
            value = prior + current
            aggregate_detail.update(aggregate_current=str(current), aggregate_prior=str(prior))
            if aggregate_data["coverage_source"]:
                aggregate_detail["coverage_source"] = aggregate_data["coverage_source"]
        if operator == "not_applicable":
            return _result(code, "pass", f"{label}按适用制度不需要检查。", source)
        if not _present(value):
            return _result(code, "pending", f"请补充{label}的依据。", source)
        if operator == "required":
            return _result(code, "pass", f"{label}的依据已提供。", source)
        expected = rule["expected"]
        if operator == "one_of":
            if any(_same(value, item) for item in expected):
                return _result(code, "pass", f"{label}符合适用规定。", source)
            allowed = "、".join(str(item) for item in expected)
            return _result(code, "difference", f"{label}实际为 {value}，制度允许的值为 {allowed}。", source)
        if rule["basis"] is not None:
            quantity = _decimal(_field(line, rule["basis"]))
            if quantity is None or quantity < 0:
                return {**_result(code, "pending", f"请补充{label}的有效计量依据。", source),
                        "missing_inputs": [rule["basis"]]}
            if aggregate_data:
                supplied = {_decimal(_field(member, rule["basis"])) for member in aggregate_data["current_lines"]}
                if len(supplied - {None}) > 1:
                    return {**_result(code, "pending", f"累计范围内的{label}计量依据不一致，请核实。", source),
                            **aggregate_detail}
            try:
                expected = quantity * rule["rate"]
            except DecimalException:
                return _result(code, "pending", f"{label}的计量数据无法计算。", source)
            if not expected.is_finite():
                return _result(code, "pending", f"{label}的计量数据无法计算。", source)
        numeric = isinstance(expected, (Decimal, int, float)) and not isinstance(expected, bool)
        if numeric:
            value = _decimal(value)
            if value is None:
                return _result(code, "pending", f"请核实{label}的实际数值。", source)
        if operator == "equals":
            valid = _same(value, expected)
        elif operator == "max":
            valid = value <= expected
        else:
            valid = value >= expected
        details = {**aggregate_detail}
        if operator == "max":
            details.update(actual=str(value), limit=str(expected), monetary=rule["monetary"])
        if aggregate_data:
            if not 0 <= expected <= MAX_AMOUNT:
                return {**_result(code, "pending", f"{label}超出有效限额范围，请核实。", source),
                        **aggregate_detail}
            balance = expected - value
            remaining = (f"余额 {balance}" if balance >= 0 else f"超出 {-balance}")
            details["aggregate_remaining"] = str(balance)
            return {
                **_result(code, "pass" if valid else "difference",
                          f"{label}历史及本次累计 {value}，上限 {expected}，{remaining}。", source),
                **details,
            }
        if valid:
            return {**_result(code, "pass", f"{label}符合适用规定。", source), **details}
        comparator = {"equals": "应为", "max": "上限", "min": "下限"}[operator]
        delta = ""
        if operator == "max":
            try:
                delta = f"，超出 {value - expected}"
            except DecimalException:
                pass
        return {**_result(code, "difference", f"{label}实际为 {value}，规定{comparator} {expected}{delta}。", source),
                **details}

    def check(self, category, line, occurred_on, *, aggregation_context=None):
        """Return evidence/standard checks and separate rule extraction requests."""
        checks = []
        requests = []
        context = aggregation_context or {}
        claimant = context.get("claimant")
        line = {**line, "_claimant": claimant if isinstance(claimant, dict) else {}}

        def recheck(code, message, rules=(), *, public_message=None):
            sources = "；".join(dict.fromkeys(rule["source"] for rule in rules))
            finding = _result(code, "pending", message, sources)
            if public_message:
                finding["public_message"] = public_message
            checks.append(finding)
            request = {**finding, "category": category, "line_id": line.get("id")}
            if rules:
                request["rule_ids"] = [rule["id"] for rule in rules]
            requests.append(request)

        candidates = defaultdict(list)
        for rule in self._rules.get(category, ()):
            candidates[rule["check_id"]].append(rule)
        bad = [*self.issues, *self._invalid.get(category, ())]
        special = category in POLICY_REQUIRED_CATEGORIES or category.startswith(("travel_", "hospitality_"))
        required = self._required.get(category, set())
        if bad and (special or self.has_rules(category)):
            label_list = "、".join(dict.fromkeys(rule["label"] for rules in candidates.values() for rule in rules))
            recheck("policy.invalid", "请核对公司制度及规则提取内容：" + " ".join(bad),
                    public_message=f"请复核{label_list or '该费用'}的适用制度和检查依据。")
        if not candidates and not required:
            if special and not bad:
                recheck("policy.missing", "请核查该费用是否有适用制度。如有，请补充条款和核对标准。")
            return checks, requests

        active_or_pending = False
        for check_id in sorted(set(candidates) | required):
            rules = candidates[check_id]
            states = [(rule, *_applicability(rule, line, occurred_on)) for rule in rules]
            active = [rule for rule, match, _ in states if match is True]
            unknown = [(rule, missing) for rule, match, missing in states if match is None]
            code = f"policy.{check_id}"
            if not active and not unknown:
                if check_id in required:
                    label = rules[0]["label"] if rules else check_id
                    recheck(code, f"请复核制度中的必查项目 {check_id}，当前缺少本情形适用的规则。", rules,
                            public_message=f"缺少适用于本费用的「{label}」核对规则，请补充制度依据。")
                continue
            active_or_pending = True
            signatures = {
                (rule["field"], rule["operator"], type(rule["expected"]), rule["expected"],
                 rule["basis"], rule["rate"], rule["aggregate"], rule["monetary"]) for rule in active
            }
            if len(signatures) > 1:
                recheck(code, f'{active[0]["label"]}同时匹配不同标准，请回查适用条件、期间或例外。', active)
            elif check_id in self._invalid_checks.get(category, ()):
                checks.append(_result(code, "pending", f'{rules[0]["label"]}的规则提取存在疑点，待核实适用标准。'))
            elif unknown:
                needed = sorted({field for _, missing in unknown for field in missing})
                labels = "、".join(dict.fromkeys(rule["label"] for rule, _ in unknown))
                sources = "；".join(dict.fromkeys(rule["source"] for rule, _ in unknown))
                checks.append({**_result(code, "pending", f"请补充核对{labels}所需的适用条件。", sources),
                               "missing_inputs": needed})
            else:
                rule = active[0]
                finding = self._evaluate(rule, line, occurred_on, context)
                checks.append({**finding, "checked_field": rule["field"], "operator": rule["operator"]})
        if special and not active_or_pending and not requests:
            recheck("policy.inapplicable", "已提取的条款不适用于该时段或情形，请回查适用制度和例外。")
        return checks, requests
