"""Prepare a local evaluation packet from an already redacted UTF-8 SIT CSV."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import random
import sys

from score import label, require


def collect(source, column):
    unique, skipped = {}, []
    with source.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        names = reader.fieldnames or []
        require(len(set(names)) == len(names) and "issueContent" in names,
                "请检查 CSV 表头，需有 issueContent 且不能有重名列")
        if not column:
            matches = [name for name in names if name in ("系统名", "systemName", "system_name")]
            require(len(matches) == 1, "请用 --system-column 指定唯一的系统名列")
            column = matches[0]
        require(column in names and column != "issueContent", "系统名列无效")
        for index, row in enumerate(reader, 1):
            require(None not in row and None not in row.values(), f"第 {index} 条 CSV 记录列数异常")
            text = row["issueContent"].strip()
            system = row[column].strip()
            if not text:
                skipped.append(index)
                continue
            require(not system or label(system), f"第 {index} 条系统名请先规范为单行别名")
            unique.setdefault((system, text), []).append(index)
    require(unique, "没有非空 issueContent")
    return unique, skipped


def sample(keys, size, seed):
    """Round-robin systems without replacement, not a traffic-weighted sample."""
    rng = random.Random(seed)
    pools = defaultdict(list)
    for key in sorted(keys):
        pools[key[0]].append(key)
    systems = list(pools)
    rng.shuffle(systems)
    for pool in pools.values():
        rng.shuffle(pool)
    chosen = []
    while systems and (not size or len(chosen) < size):
        for system in systems:
            chosen.append(pools[system].pop())
            if size and len(chosen) == size:
                break
        systems = [s for s in systems if pools[s]]
    return chosen


def prepare(args):
    require(args.sample >= 0, "抽样量应为非负数，0 表示全量")
    require(label(args.corpus), "请指定知识快照代号")
    unique, skipped = collect(args.csv, args.system_column)
    chosen = sample(unique, args.sample, args.seed)
    queries, mapping, gold, replay = [], [], [], []
    for n, (system, text) in enumerate(chosen, 1):
        ident = f"Q{n:05d}"
        base = dict(id=ident, corpus=args.corpus)
        mapping.append(dict(id=ident, records=unique[system,text], system=system,
                            needs_system_review=not system))
        gold.append(dict(**base, system=system or "未标系统", scenario=None, scope=None,
                         facts=None, targets=None, expected=None, forbidden=None))
        for arm in args.arms:
            request = dict(**base, arm=arm, issueContent=text)
            if arm != "T" and system:
                request["system_hint"] = system
            queries.append(request)
            replay.append(dict(**base, arm=arm, status=None, refs=None, violations=None))
    usable = sum(map(len, unique.values()))
    meta = dict(corpus=args.corpus, arms=args.arms, seed=args.seed, records=usable+len(skipped),
                empty_records=skipped, duplicate_records=usable-len(unique), unique=len(unique),
                selected=len(chosen), selected_without_system=sum(not s for s,_ in chosen),
                selected_by_system=dict(Counter(s or "未标系统" for s,_ in chosen)))
    args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, data in (("queries",queries), ("mapping",mapping), ("gold",gold), ("replay",replay)):
        with (args.out / (name+".jsonl")).open("x", encoding="utf-8") as out:
            for row in data:
                print(json.dumps(row, ensure_ascii=False), file=out)
    (args.out / "manifest.json").write_text(json.dumps(meta,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(f"输入 {meta['records']} 条，空正文 {len(skipped)} 条，重复 {meta['duplicate_records']} 条，"
          f"抽取 {len(chosen)} 条，生成 {len(queries)} 条检索请求。标注和结果均待填写。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("out", type=Path, help="全新的内网目录，建议放在仓库外")
    parser.add_argument("--system-column", help="默认识别 系统名、systemName 或 system_name")
    parser.add_argument("--sample", type=int, default=40)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--arms", choices=("T","TS","TSH"), default="TS")
    try:
        prepare(parser.parse_args())
    except (OSError, ValueError, csv.Error) as exc:
        sys.exit(f"无法生成评测包：{exc}")


if __name__ == "__main__":
    main()
