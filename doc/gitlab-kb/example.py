"""在临时目录用两个真实 Git 仓库验证知识接入。仅使用相邻目录的虚构资料。"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import kb

HERE = Path(__file__).resolve().parent
WIKI = HERE.parent / "wiki-rag"
sys.path.insert(0, str(WIKI))
import demo as wiki


def commit(root, message):
    subprocess.run(["git", "-C", str(root), "add", "--", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.email=demo@example.invalid",
                    "-c", "user.name=Demo", "-c", "commit.gpgsign=false",
                    "-c", "core.hooksPath=/dev/null", "commit", "-qm", message], check=True)


def fixtures(work):
    roots = {alias:work/alias for alias in ("A","B")}
    for repo in roots.values():
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    (roots["A"] / "指南").mkdir()
    (roots["B"] / "docs").mkdir()
    for alias, target, name in [
        ("A", "指南/申诉.md", "review"), ("A", "指南/适用规则.md", "policy"),
        ("B", "docs/处置.md", "action"), ("B", "docs/解除.md", "release"),
        ("B", "docs/可售.md", "permission")
    ]:
        (roots[alias] / target).write_bytes((WIKI / "sources" / (name+".md")).read_bytes())
    (roots["B"] / "docs/联调说明.md").write_text(
        "# 联调手册\n\n## 申诉成功后的处理\n\n收到成功事件后，按审核团队的改判范围核查动作依据。\n",
        encoding="utf-8")
    for repo in roots.values():
        commit(repo, "初始化模拟知识库")
    return roots


def main():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        repos = fixtures(work)
        cfg = HERE / "sources.example.json"
        current = kb.snapshot(cfg, repos)
        # 仅模拟已完成初次评审。实际环境的 approved 由独立的 MR 审核流程提供。
        approved = current["lock"]
        out = work / "preview"
        manifest = kb.build(current, approved, out)
        passages = {item["ref"]:item for item in map(json.loads, kb.read(out/"evidence.jsonl").splitlines())}
        page = kb.load(out/"cards.json")["appeal_not_restored"]
        print("模拟首次复核完成，来源版本", manifest["commits"])
        print("已收录主依据", list(passages))
        for case, facts in kb.load(WIKI/"facts.json").items():
            result = wiki.investigate(page, passages, facts)
            print(case, "→", result["assessment"])
        print("补查示例", wiki.search(passages, "basis_decision_ids"))
        (repos["B"]/"docs/联调说明.md").write_text(
            "## 申诉成功后的处理\n\n只要申诉成功，一律自动解除所有限制。\n", encoding="utf-8")
        commit(repos["B"], "模拟交叉说明变更")
        changed = kb.snapshot(cfg, repos)
        print("B 库参考文件变化，待负责人复核")
        print(kb.encode(kb.changes(changed, approved)), end="")
        try:
            kb.build(changed, approved, work/"changed")
        except ValueError as reason:
            print("预期拦截", reason)
        else:
            raise RuntimeError("未复核变更被意外放行")


if __name__ == "__main__":
    main()
