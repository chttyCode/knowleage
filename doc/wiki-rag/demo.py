"""离线教学样例。只读随附的虚构资料，模拟上游已经完成场景识别及数据查询。"""
import argparse
from collections import Counter
from datetime import date
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
BINDING = {"domain": "商品治理", "intent": "原因查询", "scenario": "申诉成功未恢复", "tools": "fact_Q2"}
STEPS = ("scope", "basis", "independent", "execution", "current")
FIELDS = {
    "scope_verified", "appeal_status", "replaced_ids", "denied_action_id",
    "basis_ids", "basis_complete", "independent_basis_valid", "release_eligible",
    "release_action_id", "release_status", "sellable_now", "observed_at",
}


def read(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def index(role, day):
    """单业务线示例。按 Markdown 二级标题切分，演示先过滤再排名。"""
    passages = {}
    for doc in read("catalog.json"):
        if doc["status"] != "published" or role not in doc["roles"]:
            continue
        if day < date.fromisoformat(doc["start"]) or (doc["end"] and day >= date.fromisoformat(doc["end"])):
            continue
        source = (ROOT / "sources" / (doc["id"] + ".md")).read_text(encoding="utf-8")
        for part in re.split(r"^## ", source, flags=re.M)[1:]:
            heading, body = part.strip().split("\n", 1)
            anchor, title = heading.split(" ", 1)
            ref = f"{doc['id']}@{doc['rev']}#{anchor}"
            if ref in passages or not body.strip():
                raise ValueError("原文锚点重复或章节为空")
            passages[ref] = {**doc, "title": title, "text": body.strip()}
    return passages


def tokens(text):
    terms = []
    for word in re.findall(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]+", text.lower()):
        if word[0].isascii() or len(word) == 1:
            terms.append(word)
        else:
            terms.extend(word[i:i+2] for i in range(len(word)-1))
    return Counter(terms)


def search(passages, query, semantic=(), k=5):
    """中文双字、英文完整标识符的 BM25。可融合内网向量检索返回的引用顺序。"""
    docs = {ref: tokens(p["title"] + " " + p["text"]) for ref, p in passages.items()}
    lengths = {ref: sum(tf.values()) for ref, tf in docs.items()}
    if not docs:
        return []
    avg = sum(lengths.values()) / len(docs) or 1
    scores = Counter()
    for term in tokens(query):
        df = sum(term in tf for tf in docs.values())
        idf = math.log(1 + (len(docs)-df+0.5)/(df+0.5))
        for ref, tf in docs.items():
            freq = tf[term]
            if freq:
                scores[ref] += idf * freq * 2.2 / (freq + 1.2 * (0.25 + 0.75*lengths[ref]/avg))
    fused = Counter()
    for order in ([ref for ref, _ in scores.most_common()], semantic):
        valid = dict.fromkeys(ref for ref in order if ref in passages)
        for rank, ref in enumerate(valid, 1):
            fused[ref] += 1 / (60 + rank)
    return [ref for ref, _ in fused.most_common(k)]


def check_page(page, passages):
    if page.get("binding") != BINDING or page.get("id") != "appeal_not_restored":
        raise ValueError("场景绑定已变化，停止读取")
    if page.get("status") != "example" or page.get("conflicts") != []:
        raise ValueError("场景状态异常或存在未处理冲突")
    if tuple(s["id"] for s in page["checks"]) != STEPS:
        raise ValueError("检查项不完整或顺序不符")
    for step in page["checks"]:
        if not step["fields"] or set(step["fields"]) - FIELDS:
            raise ValueError("存在未登记字段或缺少字段")
        if not step["evidence"]:
            raise ValueError("缺少原文引用")
        for e in step["evidence"]:
            p = passages.get(e["ref"])
            if not p or not e["quote"].strip() or e["quote"] not in p["text"]:
                raise ValueError("引用不可用或与原文不符，暂停使用此页")


def render(page):
    lines = ["# " + page["title"], "", "模拟 Wiki · 仅供内部调查演示 · 根据 scenario.json 生成",
             "", page["boundary"], ""]
    for n, s in enumerate(page["checks"], 1):
        lines.extend([f"## {n}. {s['question']}", "", s["rule"], "", "**停止条件**　" + s["stop"],
                      "", "**所需事实**　" + "、".join(f"`{field}`" for field in s["fields"]), ""])
        for e in s["evidence"]:
            doc = e["ref"].split("@")[0]
            lines.append(f"- [{e['ref']}](sources/{doc}.md)　“{e['quote']}”")
        lines.append("")
    return "\n".join(lines).rstrip("\n")


def decide(f):
    """仅用于演示三条样例路径。执行规则固定在代码里，模型草稿不可执行。"""
    if f.get("scope_verified") is not True or f.get("appeal_status") != "SUCCESS" or not f.get("replaced_ids"):
        return "scope", "待核实申诉对象及改判范围"
    if not f.get("denied_action_id") or f.get("basis_complete") is not True or not f.get("basis_ids"):
        return "basis", "待补齐动作引用和完整依据，停止归因"
    old, basis = set(f["replaced_ids"]), set(f["basis_ids"])
    if not (basis & old):
        return "basis", "未发现共同决策引用，需核实动作来源"
    valid = f.get("independent_basis_valid")
    if valid is True and basis - old:
        return "independent", "仍有已核实的独立依据，本次改判未覆盖全部依据"
    if valid is not False:
        return "independent", "独立依据判定缺失或与依据集合矛盾，需复核"
    if f.get("release_eligible") is not True or f.get("release_action_id") != f["denied_action_id"]:
        return "execution", "需核对解除条件和任务关联"
    if f.get("release_status") == "FAILED":
        return "execution", "关联解除任务执行失败，转处置团队核查"
    return "execution", "本示例未覆盖此执行状态，转人工核实"


def investigate(page, passages, facts):
    check_page(page, passages)
    step, result = decide(facts)
    selected = page["checks"][:STEPS.index(step)+1]
    now = facts.get("sellable_now")
    current = "未核实"
    if isinstance(now, bool) and facts.get("observed_at"):
        selected.append(page["checks"][-1])
        current = {"observed_at": facts["observed_at"], "sellable": now}
    refs = list(dict.fromkeys(e["ref"] for s in selected for e in s["evidence"]))
    return {"demo": True, "step": step, "assessment": result, "current": current,
            "facts_used": {key: facts.get(key) for s in selected for key in s["fields"]},
            "evidence": [{"ref": ref, "text": passages[ref]["text"]} for ref in refs],
            "customer_reply": None}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--role", choices=["support","triage"], default="support")
    ap.add_argument("--at", type=date.fromisoformat, default=date(2026,12,16))
    commands = ap.add_subparsers(dest="cmd", required=True)
    commands.add_parser("packet", help="为 Wiki 草拟准备章节与模拟字段")
    commands.add_parser("page", help="验证并渲染模拟场景页")
    q = commands.add_parser("search", help="检索权威章节")
    q.add_argument("query")
    q.add_argument("--semantic", nargs="+", default=[], help="同次查询中向量检索的有序章节 ID")
    commands.add_parser("case", help="回放聚合快照").add_argument("name", choices=list(read("facts.json")))
    args = ap.parse_args()
    passages = index(args.role, args.at)
    if args.cmd == "packet":
        result = {"binding": BINDING, "fields": sorted(FIELDS), "passages": passages}
    elif args.cmd == "search":
        result = [{"ref": r, "text": passages[r]["text"]} for r in search(passages, args.query, args.semantic)]
    else:
        page = read("scenario.json")
        if args.cmd == "page":
            check_page(page, passages)
            print(render(page))
            return
        result = investigate(page, passages, read("facts.json")[args.name])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error))
