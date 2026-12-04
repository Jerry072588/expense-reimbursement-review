"""Regression coverage for factual risk indicators and calendar overrides."""

import unittest

from tools.reimbursement_review.risk import scan


def line(line_id, category, date, *, invoice_ids=(), checks=(), facts=None):
    return {"id": line_id, "category": category, "occurred_at": date,
            "invoice_ids": list(invoice_ids), "checks": list(checks), "facts": facts or {}}


def checks_for(row, invoices=None, risk_context=None):
    return {check["code"]: check for check in scan([row], invoices or {}, risk_context)[0]["checks"]}


class ReimbursementRiskTest(unittest.TestCase):
    def test_date_only_is_internal_for_hotel_and_traffic(self):
        for category in ("travel_hotel", "courier", "general", "city_transport", "hospitality"):
            with self.subTest(category=category):
                checks = checks_for(line("a", category, "2026-09-22"))
                self.assertEqual(checks["risk.time_unavailable"]["status"], "info")
                self.assertNotIn("risk.unusual_time", checks)

    def test_night_lookout_applies_to_time_sensitive_categories(self):
        for category in ("city_transport", "hospitality"):
            checks = checks_for(line("a", category, "2026-09-22T23:40"))
            self.assertEqual(checks["risk.unusual_time"]["status"], "signal")
        checks = checks_for(line("a", "travel_hotel", "2026-09-22T23:40"))
        self.assertNotIn("risk.unusual_time", checks)

    def test_china_make_up_days_and_holidays_have_company_override(self):
        for authorized_date in ("2024-09-14", "2025-09-28", "2026-09-20", "2027-09-26"):
            with self.subTest(day=authorized_date):
                checks = checks_for(line("a", "city_transport", f"{authorized_date}T12:00"))
                self.assertNotIn("risk.unusual_time", checks)
        row = line("a", "city_transport", "2026-10-06T12:00")
        checks = checks_for(row)
        self.assertEqual(checks["risk.unusual_time"]["status"], "signal")
        self.assertIn("https://", checks["risk.unusual_time"]["source"])
        checks = checks_for(row, risk_context={"working_dates": ["2026-10-06"]})
        self.assertNotIn("risk.unusual_time", checks)
        checks = checks_for(row, risk_context={"calendar_region": "weekly"})
        self.assertNotIn("risk.unusual_time", checks)

    def test_issue_patterns_are_scoped_and_emitted_once(self):
        rows = [line("a", "general", "2026-09-22", invoice_ids=["i1"]),
                line("b", "general", "2026-09-22", invoice_ids=["i2"]),
                line("c", "general", "2026-09-22", invoice_ids=["i3", "i4"])]
        common = {"invoice_date": "2026-09-22", "type": "电子发票", "source": "原始票据"}
        invoices = {
            "i1": {**common, "number": "00000151", "seller_tax_id": "A", "invoice_code": "S1"},
            "i2": {**common, "number": "00000152", "seller_tax_id": "A", "invoice_code": "S1"},
            "i3": {**common, "number": "00000153", "seller_tax_id": "A", "invoice_code": "S2"},
            "i4": {**common, "number": "00000153", "seller_tax_id": "B", "invoice_code": "S1"},
        }
        matches = [check for result in scan(rows, invoices) for check in result["checks"]
                   if check["status"] == "signal"]
        self.assertEqual([check["code"] for check in matches], [
            "risk.same_seller_day", "risk.consecutive_numbers",
        ])
        self.assertIn("3 张", matches[0]["message"])
        self.assertIn("2 张", matches[1]["message"])

    def test_prepaid_invoice_and_submission_calendar_are_signals(self):
        row = line("a", "travel_hotel", "2026-09-22", invoice_ids=["i1"],
                   facts={"stay_start": "2026-09-22", "stay_end": "2026-09-24",
                          "trip_start": "2026-09-21", "trip_end": "2026-09-23"})
        checks = checks_for(row, {"i1": {"number": "1001", "invoice_date": "2026-09-21"}},
                            {"submitted_at": "2026-09-21"})
        for code in ("risk.invoice_before_expense", "risk.submission_before_expense", "risk.stay_outside_trip"):
            self.assertEqual(checks[code]["status"], "signal")

    def test_near_limit_threshold_only_applies_to_monetary_limit(self):
        policy = {"code": "policy.hotel", "status": "pass", "actual": "90.00", "limit": "100.00",
                  "operator": "max", "checked_field": "amount", "source": "差旅制度第1页"}
        time_limit = {**policy, "code": "policy.days", "checked_field": "submission_lag_days"}
        row = line("a", "travel_hotel", "2026-09-22", checks=[policy, time_limit])
        result = scan([row], {})[0]["checks"]
        near_limits = [check for check in result if check["code"] == "risk.near_limit"]
        self.assertEqual(len(near_limits), 1)
        self.assertEqual(near_limits[0]["status"], "signal")
        self.assertNotIn("risk.near_limit", checks_for(row, risk_context={"near_limit_ratio": "0.95"}))

    def test_invoice_only_retains_patterns_while_skipping_trip_facts(self):
        row = line("a", "travel_subsidy", "2026-09-22T23:40", invoice_ids=["i1", "i2"])
        row["review_scope"] = "invoice_only"
        common = {"seller_name": "示例公司", "invoice_date": "2026-09-21"}
        result = checks_for(row, {"i1": {**common, "number": "1101"}, "i2": {**common, "number": "1102"}})
        self.assertIn("risk.consecutive_numbers", result)
        self.assertNotIn("risk.invoice_before_expense", result)
        self.assertNotIn("risk.time_unavailable", result)


if __name__ == "__main__":
    unittest.main()
