import copy
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from example import HERE, WIKI, commit, fixtures, wiki
import kb


class TwoRepoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repos = fixtures(self.root)
        self.config = kb.load(HERE/"sources.example.json")
        self.card = kb.load(WIKI/"scenario.json")
        self.config["scenarios"] = ["card.json"]
        self.path = self.root/"config.json"
        self.current = self.snapshot()
        self.lock = copy.deepcopy(self.current["lock"])

    def snapshot(self):
        self.path.write_text(kb.encode(self.config), encoding="utf-8")
        (self.root/"card.json").write_text(kb.encode(self.card), encoding="utf-8")
        return kb.snapshot(self.path, self.repos)

    def test_inventory_and_cli(self):
        def run(cmd, dest, *extra):
            subprocess.run([sys.executable, "-B", str(HERE/"kb.py"), cmd,
                            "--repo-a", str(self.repos["A"]), "--repo-b", str(self.repos["B"]),
                            "--config", str(self.path), "--out", str(dest), *map(str, extra)],
                           capture_output=True, check=True)
        listing = self.root/"inventory.json"
        run("inventory", listing)
        inventory = kb.load(listing)
        self.assertEqual([len(inventory["files"][k]) for k in ("A","B")], [2,4])
        approved = self.root/"candidate.json"
        run("plan", approved)
        out = self.root/"result"
        run("build", out, "--approved", approved)
        self.assertEqual(kb.load(out/"manifest.json")["commits"], inventory["commits"])
        self.assertEqual(len(kb.read(out/"evidence.jsonl").splitlines()), 5)
        self.assertNotIn("联调手册",kb.read(out/"evidence.jsonl"))
        self.assertEqual(kb.load(out/"cards.json")[self.card["id"]], self.card)

    def test_direct_binding_and_three_cases(self):
        for name, step in (("incomplete","basis"),("independent","independent"),("failed","execution")):
            result = wiki.investigate(self.card, self.current["passages"], kb.load(WIKI/"facts.json")[name])
            self.assertEqual(result["step"],step)
        self.assertEqual(wiki.search(self.current["passages"],"basis_decision_ids"), ["action@2#basis"])

    def test_reference_change_requires_review_even_if_quote_still_matches(self):
        b = self.repos["B"]
        (b/"docs/联调说明.md").write_text("## 申诉成功后的处理\n新增例外\n", encoding="utf-8")
        commit(b, "参考变化")
        new = self.snapshot()
        changes = kb.changes(new,self.lock)
        self.assertEqual(changes["affected_steps"], ["appeal_not_restored/scope"])
        self.assertFalse(changes["ready"])
        self.assertFalse(changes["quote_mismatches"])
        with self.assertRaises(ValueError):
            kb.build(new,self.lock,self.root/"reject")
        self.assertFalse((self.root/"reject").exists())

    def test_incompatible_primary_quote_blocks_even_new_lock(self):
        a = self.repos["A"]
        (a/"指南/申诉.md").write_text("## scope 申诉通过的范围\n原条款已失效\n", encoding="utf-8")
        commit(a, "原文变化")
        new = self.snapshot()
        self.assertTrue(new["mismatches"])
        with self.assertRaises(ValueError):
            kb.build(new,new["lock"],self.root/"reject")

    def test_uncommitted_changes_are_ignored_and_missing_files_rejected(self):
        a = self.repos["A"]
        (a/"指南/申诉.md").rename(a/"指南/复审.md")
        self.assertEqual(self.snapshot()["lock"], self.lock)
        commit(a,"原文改名")
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_unrelated_commit_and_directory_boundaries(self):
        a = self.repos["A"]
        (a/"备注.md").write_text("不在授权目录", encoding="utf-8")
        (a/"指南/指针.md").symlink_to("../备注.md")
        commit(a,"无关变化")
        changed = self.snapshot()
        self.assertEqual(changed["lock"], self.lock)
        self.assertNotEqual(changed["commits"], self.current["commits"])
        self.assertEqual(set(kb.scan(self.config["sources"],self.repos)["files"]["A"]),
                         {"指南/申诉.md","指南/适用规则.md"})
        self.config["sources"]["A"]["include_dirs"] = ["其他目录"]
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_conflict_and_scenario_change(self):
        self.card["checks"][0]["rule"] = "修改规则"
        self.assertFalse(kb.changes(self.snapshot(), self.lock)["ready"])
        self.card["conflicts"] = ["跨库表述不一致"]
        with self.assertRaises(ValueError):
            self.snapshot()

    def test_existing_a_hosts_config_without_indexing_governance(self):
        a = self.repos["A"]
        intake = a/"governance/intake"
        intake.mkdir(parents=True)
        (intake/"GOV-42.md").write_text("待审核的候选结论", encoding="utf-8")
        commit(a, "新增草稿")
        self.config["sources"]["A"]["include_dirs"].append("governance")
        self.assertTrue(kb.changes(self.snapshot(), self.lock)["ready"])
        self.config["topics"]["review@3#scope"]["authority"] = {
            "repo":"A", "path":"governance/intake/GOV-42.md"}
        with self.assertRaisesRegex(ValueError, "授权范围"):
            self.snapshot()

    def test_markdown_sections(self):
        md = "# 章\n## 条件\n规则\n~~~\n## 条件\n~~~\n### 例外\n例外文字\n## 其他\n不应包含"
        body, start, end = kb.section(md, "条件")
        self.assertEqual((start,end),(2,8))
        self.assertIn("例外文字",body)
        self.assertNotIn("不应包含",body)
        with self.assertRaises(ValueError):
            kb.section(md+"\n## 条件\n重复","条件")


if __name__ == "__main__":
    unittest.main()
