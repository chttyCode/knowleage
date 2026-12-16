import copy
from datetime import date
import unittest

import demo


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 12, 16)
        self.docs = demo.index("support", self.day)
        self.page = demo.read("scenario.json")
        self.facts = demo.read("facts.json")

    def test_sources_and_generated_page(self):
        self.assertEqual(len(self.docs), 8)
        demo.check_page(self.page, self.docs)
        saved = (demo.ROOT / "申诉成功未恢复.md").read_text(encoding="utf-8")
        self.assertEqual(demo.render(self.page) + "\n", saved)

    def test_rank_by_identifier(self):
        self.assertEqual(demo.search(self.docs, "basis_decision_ids"), ["action@2#basis"])
        self.assertEqual(demo.search(self.docs, "no_such_identifier"), [])

    def test_lexical_and_rank_fusion(self):
        ranks = ["policy@5#independent", "review@3#scope"]
        self.assertEqual(demo.search(self.docs, "replaces_decision_ids", ranks)[0], "review@3#scope")

    def test_limited_role_and_out_of_period(self):
        limited = demo.index("triage", self.day)
        self.assertNotIn("policy@5#independent", limited)
        self.assertEqual(demo.search(limited, "", ["policy@5#independent"]), [])
        self.assertFalse(demo.index("support", date(2025, 12, 31)))
        self.assertTrue(demo.index("support", date(2026, 1, 1)))
        with self.assertRaises(ValueError):
            demo.investigate(self.page, limited, self.facts["failed"])

    def test_invalid_claims(self):
        for change in ("version", "quote", "fields", "conflicts", "binding"):
            page = copy.deepcopy(self.page)
            step = page["checks"][0]
            if change == "version":
                step["evidence"][0]["ref"] = "review@0#scope"
            elif change == "quote":
                step["evidence"][0]["quote"] = "全部罚单自动失效"
            elif change == "fields":
                step["fields"].append("nonexistent")
            elif change == "binding":
                page["binding"]["tools"] = "other"
            else:
                page["conflicts"].append("conflict")
            with self.subTest(change=change), self.assertRaises(ValueError):
                demo.check_page(page, self.docs)

    def test_three_paths(self):
        for case, step in [("incomplete","basis"), ("independent","independent"), ("failed","execution")]:
            result = demo.investigate(self.page, self.docs, self.facts[case])
            self.assertEqual(result["step"], step)
            self.assertFalse(result["current"]["sellable"])
            self.assertIsNone(result["customer_reply"])
            self.assertTrue(all(e["ref"] in self.docs for e in result["evidence"]))
        partial = demo.investigate(self.page, self.docs, self.facts["incomplete"])
        self.assertIn("停止归因", partial["assessment"])
        self.assertNotIn("release@4#failed", [p["ref"] for p in partial["evidence"]])

    def test_missing_or_unrelated_evidence(self):
        self.assertIn("执行失败", demo.decide(self.facts["failed"])[1])
        for changes in ({"release_action_id":"another"}, {"release_status":None},
                        {"release_status":"NOT_TRIGGERED"}, {"basis_complete":False},
                        {"independent_basis_valid":None}, {"release_eligible":None},
                        {"replaced_ids":["D3"]}, {"scope_verified":False}):
            result = demo.decide({**self.facts["failed"], **changes})
            self.assertNotIn("执行失败", result[1])


if __name__ == "__main__":
    unittest.main()
