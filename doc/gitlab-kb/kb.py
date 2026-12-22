"""从两个本地 Git 快照构建内部评审材料。只读源库，不发布、不调用外部服务。"""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


def read(path):
    return Path(path).read_text(encoding="utf-8")


def load(path):
    return json.loads(read(path))


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    require(result.returncode == 0, "无法读取 Git 快照，请检查仓库、分支和文件映射")
    return result.stdout.decode("utf-8")


def section(markdown, heading):
    """读取唯一 ATX 标题及下级内容，排除围栏代码块内的伪标题。"""
    lines = markdown.splitlines()
    headers, fence = [], None
    for i, line in enumerate(lines):
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = None
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if match:
            fence = match[1]
            continue
        match = re.match(r"^ {0,3}(#{1,6})[ \t]+(.+)", line)
        if match:
            headers.append((i, len(match[1]), re.sub(r"\s+#+$", "", match[2].strip())))
    require(not fence, "文档有未闭合的代码块")
    if heading is None:
        start, stop = 0, len(lines)
    else:
        hits = [(i, level) for i, level, name in headers if name == heading]
        require(len(hits) == 1, "标题缺失或重复，需人工核对")
        start, level = hits[0]
        stop = next((i for i, depth, _ in headers if i > start and depth <= level), len(lines))
        require(any(line.strip() for line in lines[start+1:stop]), "引用的章节无正文")
    body = "\n".join(lines[start:stop]).strip()
    require(body, "文档为空")
    return body, start + 1, stop


def scan(sources, roots):
    """固定两个提交，再读取目录。只有明确登记的文件才读取正文。"""
    require(set(sources) == set(roots) == {"A","B"}, "需配置 A、B 两个来源")
    require(Path(roots["A"]).resolve() != Path(roots["B"]).resolve(), "请分别指定两个源仓库")
    commits = {}
    files = {}
    for alias, src in sources.items():
        root = roots[alias]
        top = git(root, "rev-parse", "--show-toplevel").strip()
        require(Path(top).resolve() == Path(root).resolve(), "需指定普通 Git 克隆的根目录")
        require(src["ref"] == "HEAD" or src["ref"].startswith("refs/"), "请使用 HEAD 或完整 Git ref")
        dirs = src["include_dirs"]
        require(isinstance(dirs, list) and dirs and all(d and not d.startswith("/")
                and ".." not in PurePosixPath(d).parts and str(PurePosixPath(d)) == d for d in dirs),
                "需配置有效的相对目录列表")
        sha = git(root, "rev-parse", "--verify", "--end-of-options", src["ref"] + "^{commit}").strip()
        commits[alias] = sha
        files[alias] = {}
        tree = git(root, "--literal-pathspecs", "ls-tree", "-rz", sha, "--", *dirs)
        for entry in tree.split("\0"):
            if not entry:
                continue
            meta, filename = entry.split("\t", 1)
            mode, kind, blob = meta.split()
            # 仅按引用读取场景配置。需求草稿、归档、审核记录均不能作为客服证据。
            if filename.startswith("governance/"):
                continue
            if kind == "blob" and mode in ("100644","100755") and filename.lower().endswith(".md"):
                files[alias][filename] = blob
    return {"commits":commits, "files":files}


def snapshot(config_path, roots):
    """对比用的 lock 只绑定选中文档和映射，完整提交号写入来源清单。"""
    config_path = Path(config_path)
    cfg = load(config_path)
    sources = cfg["sources"]
    inventory = scan(sources, roots)
    commits = inventory["commits"]

    def extract(locator):
        alias, path = locator["repo"], locator["path"]
        src = sources[alias]
        blob = inventory["files"][alias].get(path)
        require(blob, f"{alias} 未找到授权范围内的普通 Markdown 文件 {path}，检查删除、改名或范围变化")
        body, first, last = section(git(roots[alias], "cat-file", "blob", blob), locator.get("heading"))
        pointer = {**locator, "blob": blob, "lines": [first, last], "project": src["project"],
                   "owner": src["owner"], "branch": src["ref"]}
        return pointer, body

    topics, passages = {}, {}
    for ref, mapping in cfg["topics"].items():
        pointer, body = extract(mapping["authority"])
        others = [extract(loc)[0] for loc in mapping.get("references", [])]
        topics[ref] = {"authority": pointer, "references": others}
        passages[ref] = {"ref":ref, "title":pointer.get("heading") or pointer["path"], "text":body, "source":pointer,
                         "commit":commits[pointer["repo"]], "audience":"internal"}
    cards, dependencies, mismatches = {}, {}, []
    for relative in cfg["scenarios"]:
        page = load(config_path.parent / relative)
        sid = page["id"]
        require(sid not in cards and page["checks"], "场景重复或没有检查步骤")
        require(page.get("status") in ("example","approved") and page.get("conflicts") == [],
                f"{sid} 存在冲突或状态不可用")
        used = set()
        for step in page["checks"]:
            require(step["id"] not in used and step["evidence"], f"{sid} 重复步骤或缺少依据")
            used.add(step["id"])
            for e in step["evidence"]:
                ref = e["ref"]
                require(ref in topics, f"{sid} 有未映射的原文引用")
                dependencies.setdefault(ref, []).append(sid + "/" + step["id"])
                if not e["quote"].strip() or e["quote"] not in passages[ref]["text"]:
                    mismatches.append(sid + "/" + step["id"] + " → " + ref)
        cards[sid] = page
    require(cards and set(topics) == set(dependencies), "需配置场景，且仅收录明确被场景引用的知识点")
    lock = {"format":1, "topics":topics, "cards":{sid:digest(c) for sid,c in cards.items()}}
    return {"commits":commits, "lock":lock, "dependencies":dependencies, "mismatches":mismatches,
            "passages":passages, "cards":cards}


def changes(current, approved):
    lock = current["lock"]
    def changed(key):
        old, new = approved.get(key, {}), lock[key]
        return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    topics, cards = changed("topics"), changed("cards")
    affected = sorted({s for t in topics for s in current["dependencies"].get(t, [])})
    return {"commits":current["commits"], "changed_topics":topics, "changed_cards":cards,
            "affected_steps":affected, "quote_mismatches":current["mismatches"],
            "ready":lock == approved and not current["mismatches"]}


def build(current, approved, out):
    require(changes(current, approved)["ready"], "当前快照未通过复核，拒绝输出，请先执行 plan")
    manifest = {"commits":current["commits"], "lock_digest":digest(approved),
                "dependencies":current["dependencies"], "mode":"offline_internal_preview"}
    manifest["release_id"] = digest(manifest)
    out = Path(out)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    # manifest 最后写入，读取方忽略没有清单的目录。
    (out / "cards.json").write_text(encode(current["cards"]), encoding="utf-8")
    with (out / "evidence.jsonl").open("x", encoding="utf-8") as handle:
        for ref in sorted(current["passages"]):
            handle.write(json.dumps(current["passages"][ref], ensure_ascii=False) + "\n")
    (out / "manifest.json").write_text(encode(manifest), encoding="utf-8")
    return manifest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("inventory","plan","build"))
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--repo-a", type=Path, required=True)
    p.add_argument("--repo-b", type=Path, required=True)
    p.add_argument("--approved", type=Path, help="上一次经评审的锁文件")
    p.add_argument("--out", type=Path, required=True, help="inventory、plan 为新文件，build 为新目录")
    args = p.parse_args()
    if args.command == "build" and not args.approved:
        p.error("build 必须指定 --approved")
    roots = {"A":args.repo_a,"B":args.repo_b}
    if args.command == "inventory":
        inventory = scan(load(args.config)["sources"], roots)
        with args.out.open("x", encoding="utf-8") as handle:
            handle.write(encode(inventory))
        return
    current = snapshot(args.config, roots)
    approved = load(args.approved) if args.approved else {}
    if args.command == "plan":
        report = changes(current, approved)
        print(encode(report), end="")
        if current["mismatches"]:
            raise ValueError("场景引用与原文不一致，请先修正场景草稿")
        with args.out.open("x", encoding="utf-8") as handle:
            handle.write(encode(current["lock"]))
    else:
        print(encode(build(current, approved, args.out)), end="")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError) as error:
        sys.exit(f"构建停止，{error}")
