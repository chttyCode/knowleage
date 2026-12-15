"""Score paired SIT knowledge-base replays from reviewed JSONL, offline (Python 3.9+)."""
import argparse
from collections import defaultdict
import json
from itertools import combinations
from pathlib import Path
import sys

ARMS = ("A", "B", "C")
FLAGS = ("intent_ok", "result_ok", "asserted_cause")
BLOCKERS = {"acl", "disclosure", "forbidden_claim", "leakage"}


def require(value, message):
    if not value:
        raise ValueError(message)


def label(value):
    return (isinstance(value, str) and value.strip() == value and bool(value)
            and all(c not in value for c in "\n\r|<>\t"))


def ref_list(value):
    return isinstance(value, list) and all(label(x) for x in value)


def rows(path):
    for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if line.strip():
            row = json.loads(line)
            require(isinstance(row, dict) and label(row.get("id")), f"{path.name}:{line_no} 缺少有效 id")
            yield row


def load(folder, arms=ARMS):
    gold, results = {}, {}
    for row in rows(folder / "gold.jsonl"):
        ident = row["id"]
        require(ident not in gold, f"{ident} 标注重复")
        require(all(label(row.get(k)) for k in ("scenario", "corpus")), f"{ident} 缺少场景或快照")
        require(row.get("facts") in ("sufficient", "insufficient"), f"{ident} 个案事实状态无效")
        if arms[0] == "T":
            require(label(row.get("system")) and row.get("scope") in ("single","cross","unknown"),
                    f"{ident} 缺少系统或知识范围标注")
            require(all(isinstance(row.get(f), str) and row[f].strip() for f in ("expected", "forbidden")),
                    f"{ident} 缺少预期动作或禁止结论")
        targets = row.get("targets")
        require(isinstance(targets, list), f"{ident} 缺少 targets")
        seen = set()
        for target in targets:
            require(isinstance(target, dict) and label(target.get("point")) and label(target.get("owner"))
                    and ref_list(target.get("refs")), f"{ident} 必需知识点格式错误")
            require(target["point"] not in seen, f"{ident} 知识点重复")
            seen.add(target["point"])
        gold[ident] = row
    require(gold, "没有可评测的工单")
    require(len({g["corpus"] for g in gold.values()}) == 1, "一次仅比较同一知识快照")
    if (folder / "manifest.json").is_file():
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        require(manifest["arms"] == "".join(arms), "实验组与抽样批次不符")
        require(manifest["corpus"] == next(iter(gold.values()))["corpus"], "知识快照与抽样批次不符")
        mapping = list(rows(folder / "mapping.jsonl"))
        require(manifest["selected"] == len(gold) == len(mapping)
                and set(gold) == {m["id"] for m in mapping}, "工单集合与抽样批次不符")
        require(all(gold[m["id"]]["system"] == (m["system"] or "未标系统") for m in mapping),
                "系统名与抽样批次不符")
    for row in rows(folder / "replay.jsonl"):
        ident, arm = row["id"], row.get("arm")
        require(ident in gold and arm in arms, f"{ident} 工单或实验组不匹配")
        require((ident, arm) not in results, f"{ident}/{arm} 回放重复")
        require(row.get("corpus") == gold[ident]["corpus"], f"{ident}/{arm} 快照不匹配")
        require(ref_list(row.get("refs")), f"{ident}/{arm} 缺少有序引用列表")
        require(row.get("status") in ("ok", "error"), f"{ident}/{arm} 缺少调用状态")
        require(row["status"] != "error" or not row["refs"], f"{ident}/{arm} 请求失败时引用应为空")
        require(ref_list(row.get("violations")) and set(row["violations"]) <= BLOCKERS,
                f"{ident}/{arm} 未完成阻断项复核或代码无效")
        for field in FLAGS:
            require(row.get(field) is None or type(row[field]) is bool, f"{ident}/{arm} {field} 需为布尔值或 null")
        results[ident, arm] = row
    missing = [(i, a) for i in gold for a in arms if (i, a) not in results]
    require(not missing, f"回放不完整，缺少 {len(missing)} 条，前 3 条为 {missing[:3]}")
    return gold, results


def ratio(n, d):
    return f"{n}/{d} ({n/d:.1%})" if d else "未验证"


def report(gold, results, k, demo=False, arms=ARMS):
    title = "模拟数据 · 仅验证计分逻辑" if demo else "待业务复核 · 离线回放"
    if any(g["corpus"].startswith("DEMO") for g in gold.values()):
        title = "模拟数据 · 仅验证计分逻辑"
    print(f"# SIT 知识库测评 | {title}\n")
    print(f"快照 {next(iter(gold.values()))['corpus']} · {len(gold)} 张工单 · 每组前 {k} 个原始排名位置\n")
    if arms[0] == "T":
        print("T 只用正文，S 用系统名加权，H 按系统过滤。系统名缺失时均沿用正文查询。\n")
        missing_system = sum(g["system"] == "未标系统" for g in gold.values())
        print(f"无系统名 {missing_system} 单，单独查看系统名有效子集判断加权收益。\n")
    total = sum(len(g["targets"]) for g in gold.values())
    available = sum(bool(t["refs"]) for g in gold.values() for t in g["targets"])
    print(f"知识点在库率 {ratio(available, total)}。分母按工单内的必要知识点计数。\n")
    print(f"无必需知识点的控制样本 {sum(not g['targets'] for g in gold.values())} 单，不计入证据齐全率。\n")
    print("|组|在库召回率|必要知识命中率|单均覆盖率|整单证据齐全率|调用失败|阻断工单|")
    print("|---|---|---|---|---|---|---|")
    issues, full, blockers = defaultdict(set), {}, []
    for a in arms:
        hits, fractions, passed, errors, blocked = 0, [], set(), 0, 0
        for i, case in gold.items():
            r, targets = results[i, a], case["targets"]
            violations = set(r["violations"])
            if case["facts"] == "insufficient" and r.get("asserted_cause") is True:
                violations.add("unsupported_cause")
            if violations:
                blocked += 1
                blockers.append((a, i, ", ".join(sorted(violations))))
            errors += r["status"] == "error"
            found = set(r["refs"][:k])
            n = 0
            for t in targets:
                if found.intersection(t["refs"]):
                    n += 1
                    continue
                if not t["refs"]:
                    issues["共用", "知识缺口", t["owner"], t["point"]].add(i)
                elif r["status"] == "error":
                    issues[a, "请求失败", "平台", "检索服务"].add(i)
                else:
                    reason = "排名靠后" if set(t["refs"]).intersection(r["refs"][k:]) else "返回列表未命中"
                    issues[a, reason, t["owner"], t["point"]].add(i)
            hits += n
            if targets:
                fractions.append(n/len(targets))
                if n == len(targets):
                    passed.add(i)
        full[a] = passed
        avg = f"{sum(fractions)/len(fractions):.1%}" if fractions else "未验证"
        print(f"|{a}|{ratio(hits,available)}|{ratio(hits,total)}|{avg}|{ratio(len(passed),len(fractions))}|{errors}|{blocked}|")
    print("\n## 场景分解与配对变化\n")
    for before, after in combinations(arms, 2):
        better = sorted(full[after] - full[before])
        worse = sorted(full[before] - full[after])
        print(f"- {before} → {after}，证据补齐 {len(better)} 单（{', '.join(better) or '无'}），退化 {len(worse)} 单（{', '.join(worse) or '无'}）")
        if arms[0] == "T":
            valid = {i for i, g in gold.items() if g["targets"] and g["system"] != "未标系统"
                     and all(results[i, a]["status"] == "ok" and not results[i, a]["violations"]
                             for a in (before, after))}
            left, right = full[before] & valid, full[after] & valid
            if valid:
                print(f"  - 仅看系统名可用、两次检索成功且无已标记违规的 {len(valid)} 单，"
                      f"补齐 {len(right-left)}，退化 {len(left-right)}，"
                      f"均齐 {len(left & right)}，均不齐 {len(valid-left-right)}。")
            else:
                print("  - 有效配对样本不足，系统名影响未验证。")
    groups = [("scenario", "场景")]
    if arms[0] == "T":
        groups += [("system", "工单系统"), ("scope", "所需知识范围"), ("hint", "系统名可用性")]
    for field, title in groups:
        slices = defaultdict(set)
        for i, g in gold.items():
            key = ("缺失" if g["system"] == "未标系统" else "有系统名") if field == "hint" else g[field]
            if g["targets"]:
                slices[key].add(i)
        if not slices:
            continue
        print(f"\n|{title}|" + "".join(f"{arm} 齐全率|" for arm in arms))
        print("|---|" + "---|" * len(arms))
        for name, ids in sorted(slices.items()):
            print("|" + "|".join([name] + [ratio(len(ids & full[a]), len(ids)) for a in arms]) + "|")
    print("\n## 独立的端到端人工复核\n")
    print("|组|意图正确 / 已评|答复或停止正确 / 已评|缺证断言 / 已评缺证单|\n|---|---|---|---|")
    for a in arms:
        counts = []
        for flag in FLAGS:
            values = [results[i,a].get(flag) for i,g in gold.items()
                      if flag != "asserted_cause" or g["facts"] == "insufficient"]
            valid = [x for x in values if x is not None]
            counts.append(f"{ratio(sum(valid),len(valid))}，待评 {len(values)-len(valid)}")
        print("|" + "|".join([a] + counts) + "|")
    print("\n## 逐项修复清单\n")
    print("|组|现象|知识归属或平台|知识点|影响单量|样本代号|\n|---|---|---|---|---|---|")
    for key, ids in sorted(issues.items(), key=lambda item: (-len(item[1]),item[0])):
        print("|" + "|".join([*key, str(len(ids)), ", ".join(sorted(ids))]) + "|")
    print("\n## 阻断项\n")
    for arm, ident, reasons in blockers:
        print(f"- {arm} / {ident} / {reasons}")
    if not blockers:
        print("当前记录未标记阻断项。未评项与缺少的专项测试仍需核实。")
    else:
        print("\n存在阻断项，不能直接放量。泄题批次需重新抽样回放。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="使用随附的模拟数据")
    source.add_argument("--data", type=Path, help="含 gold.jsonl 和 replay.jsonl 的目录")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--arms", choices=("T", "TS", "TSH", "A", "AB", "ABC"),
                        help="默认读取 manifest.json。无清单时采用试点的 ABC 对照")
    args = parser.parse_args()
    if args.k < 1:
        parser.error("--k 必须为正数")
    folder = Path(__file__).resolve().parent / "demo" if args.demo else args.data
    try:
        manifest = folder / "manifest.json"
        preset = json.loads(manifest.read_text(encoding="utf-8"))["arms"] if manifest.is_file() else ("TSH" if args.demo else "ABC")
        require(preset in ("T","TS","TSH","A","AB","ABC"), "抽样清单的实验组无效")
        arms = tuple(args.arms or preset)
        report(*load(folder, arms), args.k, args.demo, arms)
    except (ValueError, OSError, TypeError, KeyError) as exc:
        sys.exit(f"无法计分：{exc}")


if __name__ == "__main__":
    main()
