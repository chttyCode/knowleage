"""在临时业务库和既有知识库样例间执行真正的本地 Git push。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from example import HERE, commit, fixtures
from requirements import collect

TOOLS = HERE / "requirements"


class RequirementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        repos = fixtures(self.root)
        self.business, self.kb = repos["A"], repos["B"]
        self.remote = self.root/"business.git"
        self.git(self.root, "clone", "--bare", str(self.business), str(self.remote))
        hook = self.remote/"hooks"/"post-receive"
        shutil.copyfile(TOOLS/"post-receive", hook)
        hook.chmod(0o750)
        self.queue = self.root/"queue"
        self.queue.mkdir()
        self.cfg = json.loads((TOOLS/"route.example.json").read_text())
        self.cfg.update(source=str(self.remote), destination=str(self.kb),
                        baseline=self.git(self.business,"rev-parse","HEAD"))
        self.state = self.root/"state"
        self.cursor = self.state/"project-123.cursor"
        self.initial = self.git(self.kb, "rev-parse", "HEAD")

    @staticmethod
    def git(root,*args,env=None):
        return subprocess.run(["git","-C",str(root),*args],check=True,env=env,
                              capture_output=True,text=True).stdout.strip()

    def change(self, title):
        p = self.business/"src/appeal/handler.py"
        p.parent.mkdir(parents=True,exist_ok=True)
        with p.open("a") as handle:
            handle.write("# internal-secret\n")
        commit(self.business,title)

    def push(self, branch="main"):
        self.git(self.business,"-c","core.hooksPath=hooks","push",str(self.remote),"HEAD:refs/heads/"+branch,
                 env={**os.environ,"KB_QUEUE":str(self.queue),"GL_REPOSITORY":self.cfg["project"]})

    def run_job(self, *flags, success=True):
        route = self.root/"route.json"
        route.write_text(json.dumps(self.cfg))
        result = subprocess.run([sys.executable,"-B",str(TOOLS/"collect.py"),"--config",str(route),
                                 "--queue",str(self.queue),"--state",str(self.state),*flags],
                                 capture_output=True,text=True)
        self.assertEqual(result.returncode,0 if success else 1,result.stderr)
        return result.stdout

    def draft(self, key):
        return self.git(self.kb,"show",f"kb-auto/project-123/{key}:governance/intake/project-123/{key}.md")

    def test_real_hook_groups_requirements_and_keeps_default_branch(self):
        self.change("GOV-21 修改规则")
        self.push("feature/test")
        self.assertFalse(list(self.queue.iterdir()))
        self.change("第二次补充\n\nRequirement: GOV-21")
        self.change("GOV-23 调整例外")
        self.push()
        self.assertEqual(len(list(self.queue.iterdir())),1)
        self.assertIn("GOV-21",self.run_job())
        self.assertFalse(self.cursor.exists())
        self.run_job("--push")
        self.assertEqual(self.draft("GOV-21").count("<!-- source:"),2)
        self.assertIn("review@3#scope", self.draft("GOV-23"))
        self.assertNotIn("internal-secret", self.draft("GOV-23"))
        self.assertEqual(self.initial,self.git(self.kb,"rev-parse","HEAD"))
        self.assertFalse(list(self.queue.iterdir()))
        self.change("GOV-21 增加回归")
        self.push()
        self.run_job("--push")
        self.assertEqual(self.draft("GOV-21").count("<!-- source:"),3)
        self.cursor.write_text(self.cfg["baseline"])
        self.assertIn("已收录", self.run_job("--reconcile","--push"))
        self.assertEqual(self.draft("GOV-21").count("<!-- source:"),3)

    def test_lost_hook_and_failed_push_do_not_lose_work(self):
        self.change("GOV-32 修正覆盖范围")
        self.push()
        for event in self.queue.iterdir():
            event.unlink()
        self.assertIn("暂无更新",self.run_job("--push"))
        self.cfg["destination"] = str(self.root/"missing")
        self.run_job("--reconcile","--push",success=False)
        self.assertFalse(self.cursor.exists())
        self.cfg["destination"] = str(self.kb)
        self.run_job("--reconcile","--push")
        self.assertIn("申诉改判",self.draft("GOV-32"))

    def test_gitlab_push_requests_draft_only(self):
        self.git(self.kb, "config", "receive.advertisePushOptions", "true")
        hooks = self.kb/".git/hooks"
        self.git(self.kb, "config", "core.hooksPath", str(hooks))
        hook = hooks/"post-receive"
        hook.write_text("""#!/bin/sh
env | grep '^GIT_PUSH_OPTION_' > received-options
cat > received-refs
""")
        hook.chmod(0o750)
        self.change("GOV-71 调整审核范围")
        self.push()
        self.run_job("--push","--gitlab-mr")
        received = self.kb/".git"
        self.assertEqual(set((received/"received-options").read_text().splitlines()), {
            "GIT_PUSH_OPTION_COUNT=3", "GIT_PUSH_OPTION_0=merge_request.create",
            "GIT_PUSH_OPTION_1=merge_request.draft", "GIT_PUSH_OPTION_2=merge_request.target=main"})
        self.assertEqual((received/"received-refs").read_text().split()[2:],
                         ["refs/heads/kb-auto/project-123/GOV-71"])
        self.assertEqual(self.initial,self.git(self.kb,"rev-parse","HEAD"))

    def test_adapter_fails_closed_and_ambiguous_requirements_need_review(self):
        self.change("GOV-31 GOV-32 跨需求")
        self.push()
        self.cfg["summarizer"] = [sys.executable,"-c","print('{}')"]
        self.run_job("--push",success=False)
        self.assertFalse(self.cursor.exists())
        self.assertTrue(list(self.queue.iterdir()))
        self.cfg["summarizer"] = [sys.executable,"-c",'''import json,sys
item = json.load(sys.stdin)
print(json.dumps(dict(change="修改改判范围",scope="示例站点",evidence=item["sha"],unknown="生效时间")))''']
        self.run_job("--push")
        text = self.draft("unassigned-"+self.cursor.read_text().strip())
        self.assertIn("修改改判范围",text)
        self.assertEqual(collect.requirement("", "fake"), "unassigned-fake")
        self.assertEqual(collect.requirement("GOV-11\n\nRequirement: GOV-22", "fake"),"GOV-22")
