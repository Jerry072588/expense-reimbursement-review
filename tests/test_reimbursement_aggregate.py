from datetime import date
import unittest

from tools.reimbursement_review.aggregate import validate_aggregation
from tools.reimbursement_review.policy import Policy


OCCURRED = date(2026, 11, 30)
QUOTE = "累计开支不得超过经批准的限额。"


def bundle(category="city_transport", scope="person_month", **rule_fields):
    return {
        "company_id": "ACME",
        "sources": {"manual": {"title": "测试制度", "text": QUOTE}},
        "rules": [{
            "id": "cap",
            "check_id": "amount_cap",
            "category": category,
            "source_id": "manual",
            "quote": QUOTE,
            "locator": "第3条",
            "field": "amount",
            "operator": "max",
            "label": "费用限额",
            "value": "100.00",
            "aggregate": {"scope": scope},
            **rule_fields,
        }],
    }


def line(identifier, amount, *, category="city_transport", **facts):
    return {
        "id": identifier, "category": category, "amount": amount, "currency": "CNY",
        "occurred_at": "2026-11-30", "facts": facts,
    }


def history(identifier, amount, **fields):
    return {
        "company_id": "ACME", "claim_id": "OLD", "line_id": identifier, "category": "city_transport",
        "currency": "CNY", "amount": amount, "source": "历史已审单",
        "claimant_id": "EMP-01", "occurred_at": "2026-11-01",
        **fields,
    }


def coverage(scope="person_month", key=None, categories=None):
    return {
        "company_id": "ACME", "scope": scope, "key": key or ["EMP-01", "2026-11"],
        "currency": "CNY", "categories": categories or ["city_transport"], "source": "经财务确认的范围",
    }


def context(lines, *, records=(), covered=()):
    return {
        "company_id": "ACME", "claim_id": "NEW", "claimant": {"id": "EMP-01", "grade": "主管"},
        "lines": lines, "history": list(records), "coverage": list(covered),
    }


def findings(data, current, ctx):
    return Policy(data, "ACME").check(current["category"], current, OCCURRED, aggregation_context=ctx)


class AggregateRulesTest(unittest.TestCase):
    def test_month_combines_current_and_verified_history_once(self):
        first, second = line("a", "30"), line("b", "20")
        old = history("a", "55.00")
        ctx = context([first, second], records=[
            old, dict(old), history("b", "999", company_id="OTHER"),
            history("c", "999", claimant_id="EMP-02"),
            history("d", "999", occurred_at="2026-10-31"),
            history("e", "999", claim_id="NEW"),
        ], covered=[coverage()])
        for current in (first, second):
            checks, requests = findings(bundle(), current, ctx)
            self.assertEqual(requests, [])
            self.assertEqual(checks[0]["status"], "difference")
            self.assertEqual(checks[0]["actual"], "105.00")
            self.assertEqual(checks[0]["limit"], "100.00")
            self.assertEqual(checks[0]["aggregate_prior"], "55.00")
            self.assertEqual(checks[0]["aggregate_remaining"], "-5.00")

    def test_incomplete_history_and_mixed_currencies_are_pending(self):
        current = line("a", "10")
        cases = [
            context([current]),
            context([current], records=[history("a", "5", currency="USD")], covered=[coverage()]),
            context([current], records=[history("a", "5", source=None)], covered=[coverage()]),
            context([current], records=[history("a", "5"), history("a", "6")], covered=[coverage()]),
        ]
        for ctx in cases:
            with self.subTest(ctx=ctx):
                checks, requests = findings(bundle(), current, ctx)
                self.assertEqual(checks[0]["status"], "pending")
                self.assertNotIn("actual", checks[0])
                self.assertEqual(requests, [])

    def test_claim_scope_combines_configured_categories_without_history(self):
        first, second = line("a", "60"), line("b", "50", category="parking")
        pack = bundle(aggregate={"scope": "claim", "categories": ["city_transport", "parking"]})
        checks, requests = findings(pack, first, context([first, second]))
        self.assertEqual(requests, [])
        self.assertEqual(checks[0]["status"], "difference")
        self.assertEqual(checks[0]["actual"], "110")
        self.assertEqual(checks[0]["aggregate_key"], ["NEW"])

    def test_trip_scope_uses_identified_trip_and_reported_prior_spend(self):
        current = line("a", "40", category="travel_hotel", trip_id="T-1")
        other = line("b", "120", category="travel_hotel", trip_id="T-2")
        pack = bundle("travel_hotel", "trip")
        ctx = context([current, other], records=[
            history("a", "50", category="travel_hotel", trip_id="T-1"),
            history("b", "100", category="travel_hotel", trip_id="T-2"),
        ], covered=[coverage("trip", ["T-1"], ["travel_hotel"])])
        checks, _ = findings(pack, current, ctx)
        self.assertEqual(checks[0]["status"], "pass")
        self.assertEqual(checks[0]["aggregate_remaining"], "10.00")
        other["facts"].pop("trip_id")
        checks, _ = findings(pack, current, ctx)
        self.assertEqual(checks[0]["status"], "pending")
        self.assertIn("归属", checks[0]["message"])

    def test_budget_remaining_from_documented_budget(self):
        current = line("a", "40", category="hospitality", budget_id="H-1", budget_ceiling="200.00")
        pack = bundle("hospitality", "budget", basis_field="budget_ceiling", rate="1")
        pack["rules"][0].pop("value")
        ctx = context([current], records=[history("a", "60", category="hospitality", budget_id="H-1")],
                      covered=[coverage("budget", ["H-1"], ["hospitality"])])
        checks, requests = findings(pack, current, ctx)
        self.assertEqual(requests, [])
        self.assertEqual(checks[0]["aggregate_remaining"], "100.00")
        self.assertEqual(checks[0]["coverage_source"], "经财务确认的范围")

    def test_policy_supports_claimant_grade_and_uncumulative_cap_metadata(self):
        current = line("a", "90", category="general")
        pack = bundle("general", when={"claimant.grade": "主管"})
        pack["rules"][0].pop("aggregate")
        policy = Policy(pack, "ACME")
        self.assertTrue(policy.has_rules("general"))
        checks, requests = findings(pack, current, context([current]))
        self.assertEqual(requests, [])
        self.assertEqual((checks[0]["status"], checks[0]["actual"], checks[0]["limit"]), ("pass", "90", "100.00"))

    def test_unknown_fields_raise_with_precise_paths(self):
        pack = bundle()
        pack["rules"][0]["agregate"] = {}
        with self.assertRaisesRegex(ValueError, r"rules\[0\]\.agregate.*aggregate"):
            Policy(pack, "ACME")
        pack = bundle()
        pack["rules"][0]["when"] = {"amount": {"mx": "100"}}
        with self.assertRaisesRegex(ValueError, r"rules\[0\]\.when\.amount\.mx"):
            Policy(pack, "ACME")
        with self.assertRaisesRegex(ValueError, r"aggregation\.history\[0\]\.cliam_id.*claim_id"):
            validate_aggregation({"history": [history("a", "5", cliam_id="invalid")]})
        validate_aggregation({"history": [history("a", "5")], "coverage": [coverage()]})

    def test_general_required_checks_do_not_disappear(self):
        pack = {"company_id": "ACME", "sources": {}, "rules": [], "required_checks": {"general": ["培训费上限"]}}
        current = line("a", "10", category="general")
        policy = Policy(pack, "ACME")
        self.assertTrue(policy.has_rules("general"))
        checks, requests = findings(pack, current, context([current]))
        self.assertEqual(checks[0]["status"], "pending")
        self.assertIn("培训费上限", requests[0]["public_message"])


if __name__ == "__main__":
    unittest.main()
