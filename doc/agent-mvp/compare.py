"""汇总同一工单在现有和增强 Agent 上的人工评审，按阶段分开报告。"""
import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path
import sys

STATUS = {"pass", "route_error", "action_error", "cause_error", "handoff", "error", "block"}
STAGES = ("route", "diagnosis", "end_to_end")


def compare(records):
    seen, groups = set(), defaultdict(list)
    for n, row in enumerate(records, 2):
        item, stage, bucket, expected, old, new = (
            (row.get(k) or "").strip() for k in
            ("id", "stage", "slice", "expected", "baseline", "candidate"))
        if not item or not bucket or not expected or stage not in STAGES or (stage, item) in seen:
            raise ValueError(f"第 {n} 行缺少工单信息、阶段错误或阶段内 ID 重复")
        if old not in STATUS or new not in STATUS:
            raise ValueError(f"第 {n} 行需补齐两组判定，允许值为 {', '.join(sorted(STATUS))}")
        seen.add((stage, item))
        groups[stage].append((item, bucket, old, new))
    if not groups:
        raise ValueError("没有待评审工单")
    lines = []
    for stage in STAGES:
        if stage not in groups:
            lines.append(f"{stage}  未验证")
            continue
        group = groups[stage]
        n = len(group)
        old = Counter(row[2] for row in group)
        new = Counter(row[3] for row in group)
        gained = [i for i, _, a, b in group if a != "pass" and b == "pass"]
        lost = [i for i, _, a, b in group if a == "pass" and b != "pass"]
        blocked = [i for i, _, _, b in group if b == "block"]
        delta = 100 * (new["pass"] - old["pass"]) / n
        lines.append(f"{stage}  现有 {old['pass']}/{n} → 增强 {new['pass']}/{n}，变化 {delta:+.1f} 个百分点")
        for label, ids in (("改善", gained), ("退化", lost), ("增强组阻断", blocked)):
            lines.append(f"  {label} {len(ids)}  {' '.join(ids)}".rstrip())
        lines.append(f"  不必要转交 {old['handoff']} → {new['handoff']}，调用错误 {old['error']} → {new['error']}")
        for bucket in sorted({row[1] for row in group}):
            subset = [(a, b) for _, s, a, b in group if s == bucket]
            lines.append(f"  {bucket}  通过 {sum(a=='pass' for a,b in subset)} → "
                         f"{sum(b=='pass' for a,b in subset)}，总数 {len(subset)}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review", type=Path)
    args = parser.parse_args()
    try:
        with args.review.open(encoding="utf-8-sig", newline="") as f:
            print(compare(csv.DictReader(f)))
    except (OSError, ValueError, csv.Error) as err:
        sys.exit(str(err))
