import copy
from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tools.reimbursement_review import render_report, review


def rule(category, check_id, quote, **fields):
    return {
        "id": f"{category}-{check_id}",
        "check_id": check_id,
        "category": category,
        "source_id": "manual",
        "locator": "第2页",
        "quote": quote,
        "effective_from": "2026-01-01",
        **fields,
    }


def company_rules(company="ACME", cap=400, *, include_courier=True):
    hotel_quote = f"本公司员工差旅住宿单晚不得超过人民币{cap}元。"
    transit_quote = "市内出租车费用应有行程单。"
    courier_quote = "办公快递费须有运单作为寄件依据。"
    hospitality_quote = "招待餐费上限为每人每次50元，按参与人数核算。"
    rules = [
        rule("travel_hotel", "lodging_cap", hotel_quote, field="amount", operator="max",
             value=cap, label="住宿费", when={"currency": "CNY"}),
        rule("city_transport", "ride_document", transit_quote,
             field="ride_document", operator="required", label="出租车行程单"),
        rule("hospitality", "meal_budget", hospitality_quote, field="amount",
             operator="max", basis_field="meal_participants", rate=50, label="招待餐费"),
    ]
    if include_courier:
        rules.append(rule("courier", "waybill", courier_quote,
                          field="waybill", operator="required", label="运单"))
    return {
        "company_id": company,
        "sources": {
            "manual": {"title": "合成测试制度", "text": hotel_quote + transit_quote + courier_quote + hospitality_quote},
        },
        "rules": rules,
    }


def synthetic_claim():
    """One mixed claim with separately matched, fictional receipts."""
    buyer = {"name": "合成测试公司", "tax_id": "TEST-ACME"}
    data = [
        ("hotel", "travel_hotel", "320.00", "异地开会住宿一晚"),
        ("ride", "travel_local_transport", "35.00", "酒店到车站打车"),
        ("parcel", "courier", "20.00", "寄送公司盖章材料"),
        ("meal", "hospitality_meal", "91.00", "供应商会议用餐"),
        ("office", "办公用品", "18.00", "购入打印纸"),
    ]
    return {
        "id": "SYNTHETIC-001",
        "company_id": "ACME",
        "currency": "CNY",
        "claim_total": "484.00",
        "buyer_profiles": [buyer],
        "lines": [
            {
                "id": item, "category": category, "occurred_at": "2026-11-30T14:05:00+08:00",
                "amount": amount, "purpose": purpose,
                "facts": {"ride_document": "行程行1", "waybill": "运单页1", "meal_participants": 2},
                "fact_status": "confirmed", "invoice_match": "matched", "invoice_ids": [f"ticket-{item}"],
                "evidence_refs": [f"{item}附件第1页"],
            }
            for item, category, amount, purpose in data
        ],
        "invoices": [
            {
                "id": f"ticket-{item}", "number": f"SIM-{item}", "invoice_date": "2026-11-30",
                "seller_name": "合成测试销售方", "buyer_name": buyer["name"], "buyer_tax_id": buyer["tax_id"],
                "currency": "CNY", "amount": amount, "source": f"{item}附件第1页",
            }
            for item, _, amount, _ in data
        ],
    }


class ReimbursementReviewTest(unittest.TestCase):
    def setUp(self):
        self.case = synthetic_claim()
        self.rules = company_rules()

    @staticmethod
    def result_line(result, line_id):
        return next(line for line in result["lines"] if line["id"] == line_id)

    def test_mixed_expense_dispatch_and_general_review(self):
        before = copy.deepcopy(self.case)
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "pass")
        self.assertEqual({line["id"]: line["reviewer"] for line in result["lines"]},
                         {"hotel": "travel", "ride": "traffic", "parcel": "traffic",
                          "meal": "hospitality", "office": "general"})
        self.assertEqual([line["line_id"] for line in result["risk_scan"]],
                         [line["id"] for line in self.case["lines"]])
        general_codes = {check["code"] for check in self.result_line(result, "office")["checks"]}
        self.assertTrue({"expense.fact", "invoice.reconcile"} <= general_codes)
        self.assertFalse(any(code.startswith("policy.") for code in general_codes))
        self.assertEqual(self.case, before)

    def test_blank_claim_currency_keeps_numeric_and_evidence_checks(self):
        for fields in ({}, {"currency": None}, {"currency": " \t "}):
            with self.subTest(fields=fields):
                case = copy.deepcopy(self.case)
                del case["currency"]
                case.update(fields)
                case["invoices"][1]["currency"] = None
                case["lines"][1]["occurred_at"] = "2026-12-05T23:30:00+08:00"

                result = review(case, self.rules)
                self.assertIsNone(result["currency"])
                self.assertEqual(result["status"], "pending")
                case_checks = [item for item in result["checks"] if item["code"] == "claim.currency"]
                self.assertEqual([item["status"] for item in case_checks], ["pending"])
                self.assertTrue(any(item["code"] == "claim.amount" and item["status"] == "pass"
                                    for item in result["checks"]))
                ride = self.result_line(result, "ride")
                self.assertEqual(ride["reviewer"], "traffic")
                checks = {item["code"]: item["status"] for item in ride["checks"]}
                self.assertEqual(checks["invoice.reconcile"], "pass")
                self.assertEqual(checks["expense.fact"], "pass")
                self.assertEqual(checks["policy.ride_document"], "pass")
                self.assertTrue(any(item["code"] == "risk.unusual_time" for item in ride["risk_checks"]))
                hotel_checks = {item["code"]: item["status"]
                                for item in self.result_line(result, "hotel")["checks"]}
                self.assertEqual(hotel_checks["invoice.reconcile"], "pass")
                self.assertNotEqual(hotel_checks.get("policy.lodging_cap"), "pass")

                report = render_report(result)
                self.assertIn("币种", report)
                self.assertIn("484.00", report)
                self.assertNotIn("484.00 CNY", report)
                self.assertNotIn("None", report)

    def test_mixed_known_invoice_currencies_are_not_summed_when_claim_currency_is_blank(self):
        self.case["currency"] = None
        ride_invoice = self.case["invoices"][1]
        ride_invoice["amount"] = "20.00"
        second_invoice = dict(ride_invoice, id="ticket-ride-usd", number="SIM-ride-usd",
                              amount="15.00", currency="USD")
        self.case["invoices"].append(second_invoice)
        self.case["lines"][1]["invoice_ids"].append(second_invoice["id"])
        result = review(self.case, self.rules)
        ride = self.result_line(result, "ride")
        checks = {item["code"]: item["status"] for item in ride["checks"]}
        self.assertEqual(result["status"], "pending")
        self.assertEqual(checks["invoice.currency"], "pending")
        self.assertNotIn(checks.get("invoice.reconcile"), {"pass", "difference"})
        self.assertEqual(checks["expense.fact"], "pass")

    def test_known_invoice_currency_mismatch_stays_pending(self):
        self.case["invoices"][1]["currency"] = "USD"
        result = review(self.case, self.rules)
        checks = {item["code"]: item["status"] for item in self.result_line(result, "ride")["checks"]}
        self.assertEqual(result["currency"], "CNY")
        self.assertEqual(result["status"], "pending")
        self.assertEqual(checks["invoice.currency"], "pending")
        self.assertNotIn(checks.get("invoice.reconcile"), {"pass", "difference"})
        self.assertTrue(any(item["code"] == "claim.amount" and item["status"] == "pass"
                            for item in result["checks"]))

    def test_known_oa_display_labels_route_to_specialist(self):
        labels = {
            "费用报销-市内交通费": ("city_transport", "traffic"),
            "差旅市内交通费": ("city_transport", "traffic"),
            "差旅住宿费": ("travel_hotel", "travel"),
            "机票费": ("travel_transport", "travel"),
            "高铁": ("travel_transport", "travel"),
            "酒店": ("travel_hotel", "travel"),
            "网约车": ("city_transport", "traffic"),
            "滴滴": ("city_transport", "traffic"),
            "ETC": ("toll", "traffic"),
            "加油费": ("fuel", "traffic"),
            "餐费": ("hospitality", "hospitality"),
            "会议费": ("general", "general"),
            "培训费": ("general", "general"),
            "差旅补贴": ("travel_subsidy", "travel"),
        }
        for label, (category, reviewer) in labels.items():
            with self.subTest(label=label):
                self.case["lines"][0]["category"] = label
                analyzed = self.result_line(review(self.case, self.rules), "hotel")
                self.assertEqual((analyzed["category"], analyzed["reviewer"]), (category, reviewer))

    def test_unknown_category_is_pending_and_general_can_apply_its_own_policy(self):
        self.case["lines"][-1]["category"] = "未识别业务名"
        unresolved = review(self.case, self.rules)
        self.assertEqual(self.result_line(unresolved, "office")["category"], "unclassified")
        self.assertIn("费用类别「未识别业务名」待核", render_report(unresolved))
        self.case["lines"][-1]["category"] = "培训费"
        quote = "培训费单笔上限15元。"
        self.rules["sources"]["manual"]["text"] += quote
        self.rules["rules"].append(rule("general", "training_cap", quote, label="培训费单笔限额",
                                       field="amount", operator="max", value=15,
                                       when={"expense_type": "training"}))
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "difference")
        self.assertIn("培训费单笔限额", render_report(result))

    def test_invoice_link_typo_is_rejected_before_review(self):
        row = self.case["lines"][0]
        row["invoice_id"] = row.pop("invoice_ids")
        with self.assertRaisesRegex(ValueError, r"claim\.lines\[0\]\.invoice_id.*invoice_ids"):
            review(self.case, self.rules)

    def test_payment_compares_explicit_approval_and_registered_recipient(self):
        self.case.update(
            claimant={"name": "员工甲", "department": "管理部", "grade": "经理"},
            payee="备案公司", approved_amount="450.00", approved_amount_source="审批页第1行",
            approved_payees=[{"name": "备案公司", "account_ref": "备案账户-1", "source": "备案记录第2行"}],
            payments=[{"id": "pay-1", "amount": "450.00", "currency": "CNY", "payee": "备案公司",
                       "account_ref": "备案账户-1", "source": "银行回单1"}],
        )
        statuses = {item["code"]: item["status"] for item in review(self.case, self.rules)["checks"]}
        self.assertEqual((statuses["payment.amount"], statuses["payment.payee"]), ("pass", "pass"))
        self.case["payments"][0].update(amount="484.00", account_ref="其他账户")
        statuses = {item["code"]: item["status"] for item in review(self.case, self.rules)["checks"]}
        self.assertEqual((statuses["payment.amount"], statuses["payment.payee"]), ("difference", "difference"))
        del self.case["approved_amount_source"]
        statuses = {item["code"]: item["status"] for item in review(self.case, self.rules)["checks"]}
        self.assertEqual(statuses["payment.amount"], "pending")

    def test_official_tax_statuses_and_unchecked_e_invoice(self):
        ticket = self.case["invoices"][0]
        ticket["type"] = "数电票"
        for supplied, source, expected in ((None, None, "pending"), ("失控", "官网结果1", "difference"),
                                           ("红冲", "官网结果2", "difference"), ("部分红冲", "官网结果3", "pending"),
                                           ("正常", "官网结果4", None)):
            with self.subTest(supplied=supplied):
                ticket.update(official_status=supplied, official_status_source=source)
                checks = {item["code"]: item["status"]
                          for item in self.result_line(review(self.case, self.rules), "hotel")["checks"]}
                self.assertEqual(checks.get("invoice.official"), expected)

    def test_submission_limit_and_nightly_cost_have_different_risk_meanings(self):
        self.case["submitted_at"] = "2026-12-16"
        hotel = self.case["lines"][0]
        hotel["facts"]["nightly_cost"] = "320.00"
        cap = self.rules["rules"][0]
        quote = "住宿每晚限额350元，费用发生后30天内发起报销。"
        self.rules["sources"]["manual"]["text"] += quote
        cap.update(quote=quote, field="nightly_cost", monetary=True, value="350")
        self.rules["rules"].append(rule("travel_hotel", "submission_limit", quote, field="submission_lag_days",
                                       operator="max", value=30))
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "pass")
        h = self.result_line(result, "hotel")
        self.assertEqual(next(item["actual"] for item in h["checks"] if item["code"] == "policy.submission_limit"), "16")
        near = [item for item in h["risk_checks"] if item["code"] == "risk.near_limit"]
        self.assertEqual(len(near), 1)
        self.assertIn("320", near[0]["message"])

    def test_general_same_amount_but_wrong_service_remains_difference(self):
        self.case["lines"][-1]["invoice_match"] = "conflict"
        result = review(self.case, self.rules)
        checks = {item["code"]: item["status"] for item in self.result_line(result, "office")["checks"]}
        self.assertEqual(checks["invoice.reconcile"], "pass")
        self.assertEqual(checks["expense.invoice_relation"], "difference")

    def test_taxi_meter_receipt_without_buyer_skips_only_buyer_check(self):
        receipt = self.case["invoices"][1]
        for kind, mode in (("taxi_receipt", None), ("出租车机打发票", "not_printed")):
            with self.subTest(kind=kind):
                receipt.update(type=kind, buyer_name=None, buyer_tax_id=None, buyer_mode=mode)
                result = review(self.case, self.rules)
                checks = {item["code"]: item["status"] for item in self.result_line(result, "ride")["checks"]}
                self.assertEqual(result["status"], "pass")
                self.assertEqual(result["policy_rechecks"], [])
                self.assertEqual(checks["invoice.reconcile"], "pass")
                self.assertEqual(checks["policy.ride_document"], "pass")
                self.assertFalse(any(code.startswith("invoice.buyer") for code in checks))

    def test_ordinary_e_invoice_without_buyer_still_requests_verification(self):
        receipt = self.case["invoices"][1]
        receipt.update(type="电子普通发票", buyer_mode="not_printed", buyer_name=None, buyer_tax_id=None)
        result = review(self.case, self.rules)
        checks = {item["code"]: item["status"] for item in self.result_line(result, "ride")["checks"]}
        self.assertEqual(checks["invoice.buyer_exception"], "pending")
        self.assertEqual(checks["invoice.reconcile"], "pass")

    def test_company_rules_drive_limit_even_for_same_expense_data(self):
        self.assertEqual(review(self.case, self.rules)["status"], "pass")
        self.case["company_id"] = "SECOND-COMPANY"
        result = review(self.case, company_rules("SECOND-COMPANY", cap=250))
        item = next(check for check in self.result_line(result, "hotel")["checks"]
                    if check["code"] == "policy.lodging_cap")
        self.assertEqual(item["status"], "difference")
        self.assertIn("250", item["message"])
        self.assertEqual(item["source"], "合成测试制度 · 第2页")
        wrong_subject = review(self.case, self.rules)
        self.assertEqual(wrong_subject["status"], "pending")
        self.assertTrue(wrong_subject["policy_rechecks"])

    def test_missing_or_conflicting_rules_trigger_targeted_recheck(self):
        original = company_rules(include_courier=False)
        conflict_quote = "本公司员工差旅住宿单晚不得超过人民币200元。"
        original["sources"]["manual"]["text"] += conflict_quote
        original["rules"].append(rule("travel_hotel", "lodging_cap", conflict_quote,
                                      field="amount", operator="max", value=200,
                                      id="conflicting-lodging", label="住宿费"))
        result = review(self.case, original)
        self.assertEqual(result["status"], "pending")
        self.assertEqual({item["line_id"] for item in result["policy_rechecks"]}, {"hotel", "parcel"})
        self.assertNotEqual(self.result_line(result, "hotel")["checks"][-1]["status"], "difference")

        replacement = company_rules(cap=400)
        # Deliberately give the unaffected taxi check a different requirement.
        taxi = next(item for item in replacement["rules"] if item["category"] == "city_transport")
        taxi["field"] = "new_document"
        taxi["quote"] = "市内出租车费用现另需支付记录。"
        replacement["sources"]["manual"]["text"] += taxi["quote"]
        retried = review(self.case, original, refreshed_rules=replacement)
        self.assertEqual(retried["status"], "pass")
        self.assertEqual(set(retried["policy_retried_lines"]), {"hotel", "parcel"})
        self.assertEqual(retried["policy_rechecks"], [])
        self.assertEqual(self.result_line(retried, "ride"), self.result_line(result, "ride"))

    def test_valid_policy_without_required_case_evidence_stays_pending(self):
        del self.case["lines"][1]["facts"]["ride_document"]
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(result["policy_rechecks"], [])
        self.assertIn("policy.ride_document",
                      next(line["focus_codes"] for line in result["risk_scan"] if line["line_id"] == "ride"))

    def test_risk_scan_checks_actual_night_and_weekend_without_prior_flag(self):
        line = self.case["lines"][1]
        line["occurred_at"] = "2026-12-05T23:30:00+08:00"
        result = review(self.case, self.rules)
        record = next(row for row in result["risk_scan"] if row["line_id"] == "ride")
        self.assertEqual(record["focus_codes"], [])
        finding = next(item for item in record["checks"] if item["code"] == "risk.unusual_time")
        self.assertEqual(finding["status"], "signal")
        self.assertIn("23:30", finding["message"])
        self.assertIn("周末", finding["message"])

        line["occurred_at"] = "2026-11-30"
        line["submitted_at"] = "2026-12-05T23:30:00+08:00"
        second = review(self.case, self.rules)
        codes = {item["code"]: item["status"] for item in self.result_line(second, "ride")["risk_checks"]}
        self.assertEqual(codes.get("risk.time_unavailable"), "info")
        self.assertNotIn("risk.unusual_time", codes)
        self.assertNotIn("夜间", render_report(second))

    def test_compliant_hotel_with_only_date_can_pass(self):
        self.case["lines"][0]["occurred_at"] = "2026-11-30"
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "pass")
        self.assertNotIn("待补", render_report(result))

    def test_shared_invoice_can_be_allocated_once_and_overallocation_is_flagged(self):
        first, second = self.case["lines"][-2:]
        common = self.case["invoices"][-2]
        common["amount"] = str(Decimal(first["amount"]) + Decimal(second["amount"]))
        self.case["invoices"].pop()
        first["invoice_allocations"] = {common["id"]: first["amount"]}
        second["invoice_ids"] = [common["id"]]
        second["invoice_allocations"] = {common["id"]: second["amount"]}
        self.assertEqual(review(self.case, self.rules)["status"], "pass")
        second["invoice_allocations"][common["id"]] = "20.00"
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "difference")
        for line in (first, second):
            checks = self.result_line(result, line["id"])["risk_checks"]
            self.assertTrue(any(item["code"] == "risk.shared_invoice" and item["status"] == "difference"
                                for item in checks))

    def test_ordinary_travel_allowance_is_outside_reimbursement_review(self):
        allowance = self.case["lines"][-1]
        allowance.update(category="差旅补贴", invoice_ids=[], occurred_at=None,
                         fact_status="unknown", evidence_refs=[], facts={})
        self.case["invoices"].pop()
        result = review(self.case, self.rules)
        excluded = self.result_line(result, "office")
        self.assertEqual(excluded["review_scope"], "excluded")
        self.assertEqual(excluded["checks"], [])
        self.assertEqual(excluded["risk_checks"], [])
        self.assertEqual(result["policy_rechecks"], [])
        self.assertEqual(result["status"], "pass")
        self.assertTrue(any(item["code"] == "invoice.reconcile" and item["status"] == "pass"
                            for item in self.result_line(result, "hotel")["checks"]))

        self.case.update(lines=[allowance], invoices=[], claim_total=allowance["amount"])
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "not_applicable")
        self.assertNotIn("建议提交审批", render_report(result))

    def test_travel_allowance_link_alone_does_not_trigger_invoice_review(self):
        allowance = self.case["lines"][-1]
        allowance["category"] = "travel_subsidy"
        for source, invoice_ids in ((None, ["ticket-office"]),
                                    ("未登记的来源", ["ticket-office"])):
            with self.subTest(source=source, invoice_ids=invoice_ids):
                allowance.update(facts={"subsidy_replacement_ref": source}, invoice_ids=invoice_ids)
                excluded = self.result_line(review(self.case, self.rules), "office")
                self.assertEqual(excluded["review_scope"], "excluded")
                self.assertEqual(excluded["checks"], [])
                self.assertEqual(excluded["risk_checks"], [])

    def test_documented_replacement_without_invoice_is_pending(self):
        allowance = self.case["lines"][-1]
        self.case["invoices"].pop()
        allowance.update(category="travel_subsidy", facts={"subsidy_replacement_ref": "office附件第1页"})
        for ids, code in (([], "invoice.missing"), (["missing-ticket"], "invoice.reference")):
            with self.subTest(ids=ids):
                allowance["invoice_ids"] = ids
                result = review(self.case, self.rules)
                audited = self.result_line(result, "office")
                self.assertEqual(audited["review_scope"], "invoice_only")
                self.assertEqual({item["code"]: item["status"] for item in audited["checks"]}, {code: "pending"})
                self.assertEqual(result["status"], "pending")
                self.assertIn("【待补】", render_report(result))

    def test_explicit_travel_allowance_replacement_only_checks_invoice(self):
        allowance = self.case["lines"][-1]
        allowance.update(category="travel_subsidy", amount_basis="subsidy", occurred_at=None,
                         fact_status="unknown", invoice_match="unknown",
                         facts={"subsidy_replacement_ref": "OA说明第1页"})
        allowance["evidence_refs"].append("OA说明第1页")
        self.case["invoices"][-1]["amount"] = "17.00"
        result = review(self.case, self.rules)
        audited = self.result_line(result, "office")
        self.assertEqual(audited["review_scope"], "invoice_only")
        self.assertEqual({item["code"]: item["status"] for item in audited["checks"]},
                         {"invoice.reconcile": "difference"})
        self.assertFalse(any(item["code"] == "risk.time_unavailable" for item in audited["risk_checks"]))
        self.assertEqual(result["policy_rechecks"], [])
        self.assertEqual(result["status"], "difference")

    def test_private_car_support_invoice_face_value_is_not_subsidy_basis(self):
        line = self.case["lines"][-1]
        line.update(category="private_car", amount="90.00", purpose="私车运送物料", facts={"kilometers": "60"})
        self.case["invoices"][-1]["amount"] = "218.72"
        self.case["claim_total"] = "556.00"
        quote = "经核实的私车公用里程按每公里1.50元核发。"
        self.rules["sources"]["manual"]["text"] += quote
        self.rules["rules"].append(rule("private_car", "mileage_subsidy", quote,
                                       field="amount", operator="equals", basis_field="kilometers", rate="1.50"))
        result = review(self.case, self.rules)
        self.assertEqual(result["status"], "pass")
        car = self.result_line(result, "office")
        self.assertEqual(car["reviewer"], "traffic")
        self.assertFalse(any(check["code"] == "invoice.reconcile" for check in car["checks"]))

    def test_private_car_approval_alone_does_not_validate_subsidy_amount(self):
        line = self.case["lines"][-1]
        line.update(category="private_car", amount="90.00", purpose="私车运送物料",
                    facts={"approval_document": "申请第2页", "kilometers": "60"})
        self.case["invoices"][-1]["amount"] = "218.72"
        self.case["claim_total"] = "556.00"
        approval_quote = "私车办公须有已获批的用车申请。"
        self.rules["sources"]["manual"]["text"] += approval_quote
        self.rules["rules"].append(rule("private_car", "car_approval", approval_quote,
                                       field="approval_document", operator="required"))
        pending = review(self.case, self.rules)
        self.assertEqual(pending["status"], "pending")
        self.assertTrue(any(item["line_id"] == "office" and item["category"] == "private_car"
                            and ("金额" in item["message"] or "计量" in item["message"])
                            for item in pending["policy_rechecks"]))
        checks = self.result_line(pending, "office")["checks"]
        self.assertTrue(any(item["code"] == "policy.car_approval" and item["status"] == "pass"
                            for item in checks))
        replacement = copy.deepcopy(self.rules)
        calculation_quote = "经核实的私车公用里程按每公里1.50元核发。"
        replacement["sources"]["manual"]["text"] += calculation_quote
        replacement["rules"].append(rule("private_car", "mileage_subsidy", calculation_quote,
                                        field="amount", operator="equals", basis_field="kilometers", rate="1.50"))
        retried = review(self.case, self.rules, refreshed_rules=replacement)
        self.assertEqual(retried["status"], "pass")
        self.assertEqual(retried["policy_retried_lines"], ["office"])
        self.assertEqual(retried["policy_rechecks"], [])

    def test_additional_risk_findings_require_a_registered_source(self):
        line = self.case["lines"][-1]
        finding = {"status": "difference", "summary": "订单项目与费用说明不一致。",
                   "evidence_refs": ["附件3第1页"]}
        line["risk_observations"] = [finding]
        pending = review(self.case, self.rules)
        self.assertEqual(pending["status"], "pending")
        self.assertNotIn(finding["summary"], render_report(pending))
        line["evidence_refs"].append("附件3第1页")
        checked = review(self.case, self.rules)
        self.assertEqual(checked["status"], "difference")
        self.assertIn(finding["summary"], render_report(checked))
        self.assertIn("附件3第1页", render_report(checked))

    def test_final_report_keeps_findings_and_omits_internal_trace(self):
        self.case["lines"][1]["occurred_at"] = "2026-12-05T23:30:00+08:00"
        result = review(self.case, company_rules(cap=250, include_courier=False))
        rendered = render_report(result)
        for visible in ("SYNTHETIC-001", "250", "23:30", "合成测试制度", "异地开会住宿一晚",
                        "2026-11-30", "【差异】", "【待补】", "【风险线索】"):
            self.assertIn(visible, rendered)
        self.assertLess(rendered.index("【差异】"), rendered.index("【待补】"))
        for internal in ("reviewer", "focus_codes", "policy_rechecks", "policy.lodging_cap",
                         "报销主审岗", "票据合规预审专家", "本项业务事实有对应材料"):
            self.assertNotIn(internal, rendered)

    def test_module_entry_produces_separate_report_and_internal_result(self):
        with tempfile.TemporaryDirectory() as work:
            paths = [Path(work) / name for name in ("claim.json", "rules.json", "report.md", "audit.json")]
            claim, rules, report, audit = paths
            claim.write_text(json.dumps(self.case, ensure_ascii=False), encoding="utf-8")
            rules.write_text(json.dumps(self.rules, ensure_ascii=False), encoding="utf-8")
            command = [sys.executable, "-B", "-X", "utf8", "-m", "tools.reimbursement_review",
                       "--claim", str(claim), "--rules", str(rules),
                       "--report", str(report), "--audit-json", str(audit)]
            completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            internal = json.loads(audit.read_text(encoding="utf-8"))
            self.assertEqual(internal["status"], "pass")
            self.assertEqual(internal["lines"][1]["reviewer"], "traffic")
            human = report.read_text(encoding="utf-8")
            self.assertIn("484.00", human)
            self.assertNotIn("reviewer", human)
            rerun = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertNotEqual(rerun.returncode, 0)
            self.assertEqual(report.read_text(encoding="utf-8"), human)


if __name__ == "__main__":
    unittest.main()
