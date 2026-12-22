"""单条业务仓库到既有知识库的可信后台任务。默认预览，显式 --push 才写草稿分支。"""
import argparse
from collections import defaultdict
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args, data=None):
    proc = subprocess.run(["git", "-C", str(root), *args], input=data,
                          env={**os.environ, "GIT_TERMINAL_PROMPT":"0"},
                          capture_output=True, encoding="utf-8", timeout=180)
    if proc.returncode:
        raise ValueError(f"Git {args[0]} 失败，请在受控环境核对权限、提交历史和并发更新")
    return proc.stdout


def requirement(message, sha):
    """优先读单独的需求行，兼容 squash 标题。歧义提交独立待认领。"""
    lines = message.splitlines()
    keys = [line.partition(":")[2] for line in lines if line.startswith("Requirement:")]
    text = " ".join(keys) if keys else (lines[0] if lines else "")
    ids = set(re.findall(r"(?<![A-Za-z0-9_-])[A-Z][A-Z0-9]{0,15}-[0-9]{1,12}(?![A-Za-z0-9_-])", text))
    return ids.pop() if len(ids) == 1 else "unassigned-" + sha


def summarize(cfg, source, sha):
    message = git(source, "show", "-s", "--format=%B", sha)
    key = requirement(message, sha)
    files = git(source, "diff", "--name-only", "-z", "--no-renames", sha+"^1", sha).split("\0")[:-1]
    areas = [info for prefix, info in cfg["areas"].items() if any(p.startswith(prefix) for p in files)]
    unknown = sum(not any(p.startswith(k) for k in cfg["areas"]) for p in files)
    names = "、".join(a["name"] for a in areas) or "未登记模块"
    lines = [f"<!-- source:{sha} -->", f"## 业务提交 `{sha}`", "",
             f"本次涉及{names}，共 {len(files)} 处路径变化，未归类 {unknown} 处。"]
    lines.extend(f"- {a['check']}（{'、'.join(a['topics']) or '待关联'}）" for a in areas)
    if cfg.get("summarizer"):
        # 仅信任部署配置中的固定内网适配器。源代码、提交说明均不得作为命令执行。
        command = cfg["summarizer"]
        require(isinstance(command, list) and Path(command[0]).is_absolute(), "摘要器需配置绝对路径和参数数组")
        payload = {"project":cfg["project"], "requirement":key, "sha":sha, "areas":areas}
        proc = subprocess.run(command, input=json.dumps(payload, ensure_ascii=False),
                              capture_output=True, encoding="utf-8", timeout=60, check=True)
        output = json.loads(proc.stdout)
        for field, title in (("change","行为变化"), ("scope","业务范围"), ("evidence","证据"), ("unknown","待确认")):
            value = output[field]
            require(isinstance(value, str) and 0 < len(value.strip()) <= 500
                    and not re.search(r"[\x00-\x1f<>@\[\]`]|://", value), "摘要含空字段、长文本或不允许的标记")
            lines.append(f"- {title}（候选） {value}")
    else:
        lines.append("- 具体行为、生效时间和对客影响待业务负责人核实。")
    return key, "\n".join(lines)


def push_draft(dest, cfg, key, records, gitlab_mr):
    branch = "kb-auto/" + cfg["project"] + "/" + key
    ref = "refs/heads/" + branch
    base = "refs/heads/" + cfg["target_branch"]
    path = "governance/intake/" + cfg["project"] + "/" + key + ".md"
    tip = git(dest, "for-each-ref", "--format=%(refname)", ref).splitlines()
    parent = ref if ref in tip else base
    if parent == ref and not git(dest, "rev-list", base+".."+ref, "--max-count=1"):
        parent = base
    text = (git(dest, "show", parent+":"+path) if git(dest, "ls-tree", parent, "--", path)
            else f"# {key} · 需求摘要\n\n来源 {cfg['project']}。仅供内部复核，禁止直接用于客服推断。\n")
    updates = [body for sha, body in records if f"<!-- source:{sha} -->" not in text]
    if not updates:
        return "已收录"
    blob = git(dest, "hash-object", "-w", "--stdin", data=text+"\n"+"\n\n".join(updates)+"\n").strip()
    git(dest, "read-tree", parent)
    git(dest, "update-index", "--add", "--cacheinfo", "100644", blob, path)
    tree = git(dest, "write-tree").strip()
    commit = git(dest, "-c", "user.name=Knowledge Draft Bot", "-c", "user.email=kb@example.invalid",
                 "commit-tree", tree, "-p", parent, "-m", f"docs: {key} 需求摘要待复核").strip()
    options = ["-o", "merge_request.create", "-o", "merge_request.draft",
               "-o", "merge_request.target=" + cfg["target_branch"]] if gitlab_mr else []
    git(dest, "push", *options, "origin", commit+":"+ref)
    return "已推送 " + branch


def collect(cfg, args, cursor):
    project = cfg["project"]
    pending = list(args.queue.glob(project + ".*.pending"))
    if not pending and not args.reconcile:
        print("暂无更新信号")
        return
    start = cursor.read_text().strip() if cursor.exists() else cfg["baseline"]
    require(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", start), "需指定已确认的业务基线提交")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        src, dest = root/"business", root/"knowledge"
        git(root, "clone", "--quiet", "--bare", "--no-tags", "--single-branch",
            "--branch", cfg["branch"], "--", cfg["source"], str(src))
        head = git(src, "rev-parse", "--verify", "refs/heads/"+cfg["branch"]).strip()
        git(src, "merge-base", "--is-ancestor", start, head)
        for event in pending:
            sha = event.name.split(".")[1]
            require(re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", sha), "无效的待处理信号")
            git(src, "merge-base", "--is-ancestor", sha, head)
        commits = git(src, "rev-list", "--reverse", "--first-parent", start+".."+head).splitlines()
        if commits:
            require(git(src, "rev-parse", commits[0]+"^1").strip() == start, "基线不在主干首父链，请人工对账")
        groups = defaultdict(list)
        for sha in commits:
            key, body = summarize(cfg, src, sha)
            groups[key].append((sha, body))
        if args.push and groups:
            git(root, "clone", "--quiet", "--bare", "--no-tags", "--", cfg["destination"], str(dest))
            git(dest, "rev-parse", "--verify", "refs/heads/"+cfg["target_branch"])
        for key, records in groups.items():
            if args.push:
                print(key, push_draft(dest, cfg, key, records, args.gitlab_mr))
            else:
                print(key, *(body for _, body in records), sep="\n")
        if args.push:
            temp = cursor.with_suffix(".tmp")
            temp.write_text(head+"\n")
            temp.replace(cursor)
            for event in pending:
                event.unlink(missing_ok=True)
        print("业务提交数", len(commits), "需求及待认领数", len(groups))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--reconcile", action="store_true", help="忽略信号缺失，主动对账")
    parser.add_argument("--push", action="store_true", help="推送草稿并更新进度")
    parser.add_argument("--gitlab-mr", action="store_true", help="推送时请求 GitLab 创建草稿 MR")
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    require(re.fullmatch(r"project-[0-9]+", cfg["project"]), "来源项目无效")
    require(args.queue.is_dir() and cfg["source"] != cfg["destination"], "需要独立的队列和既有知识库")
    require(not cfg["target_branch"].startswith("kb-auto/"), "默认分支不能使用草稿前缀")
    require(not args.gitlab_mr or args.push, "创建草稿 MR 需同时指定 --push")
    args.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (args.state/(cfg["project"]+".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        collect(cfg, args, args.state/(cfg["project"]+".cursor"))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print("需求采集失败，请核对配置、队列、进度并重试。", type(exc).__name__,
              str(exc) if type(exc) is ValueError else "", file=sys.stderr)
        sys.exit(1)
