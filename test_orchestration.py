"""Regression coverage for reusable jobs running against older callers."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import author
import layers
import toolkit
from author import git
from test_layers import commit

HERE = Path(__file__).parent


class SharedJobs(unittest.TestCase):
    def test_job_scripts_match_workflow_revision(self):
        for file in (HERE / ".github/workflows").glob("frontend-*.yml"):
            workflow = file.read_text()
            self.assertIn("working-directory: implementation", workflow)
            for job in workflow.split("    steps:\n")[1:]:
                self.assertIn("path: implementation", job)
                self.assertIn("repository: ${{ job.workflow_repository }}", job)
                self.assertIn("ref: ${{ job.workflow_sha }}", job)
                self.assertIn("path: orchestration", job)
                for command in re.findall("run: python3 (.*)", job):
                    self.assertTrue(command.startswith("../orchestration/"), command)

    def test_new_planning_command_upgrades_old_caller(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root = tmp / "orchestration"
        root.mkdir()
        child = tmp / "implementation"
        self.enterContext(
            patch.dict(
                os.environ,
                HOME=str(tmp),
                GIT_CONFIG_GLOBAL=os.devnull,
                GIT_AUTHOR_NAME="Fixture",
                GIT_AUTHOR_EMAIL="fixture@example.invalid",
                GIT_COMMITTER_NAME="Fixture",
                GIT_COMMITTER_EMAIL="fixture@example.invalid",
                GIT_CONFIG_COUNT="1",
                GIT_CONFIG_KEY_0="url." + root.as_uri() + ".insteadOf",
                GIT_CONFIG_VALUE_0="https://github.com/fixture/root.git",
            )
        )
        git(root, "init", "-b", "main")
        toolkit.apply(root, toolkit.files(HERE))
        for name in (
            "frontend.yaml",
            "frontend.lock",
            "t3-frontend",
            "LICENSE",
            ".gitignore",
            ".gitattributes",
        ):
            shutil.copy2(HERE / name, root / name)
        shutil.copytree(HERE / "callers", root / "callers")
        shutil.copytree(HERE / ".github", root / ".github")
        commit(root)
        author.init(child, "fixture/root")
        script = root / "parent_ci.py"
        script.write_text(
            script.read_text().replace('"plan": plan,', '"discover": plan,')
        )
        workflow = root / ".github/workflows/frontend-parent.yml"
        workflow.write_text(
            workflow.read_text().replace("parent_ci.py plan", "parent_ci.py discover")
        )
        updated = commit(root)
        self.assertNotEqual(script.read_bytes(), (child / script.name).read_bytes())
        gh = tmp / "gh"
        gh.write_text("""#!/usr/bin/env python3
import json,os,sys
args=sys.argv[1:]
if args[1]=='graphql':
    payload=json.load(sys.stdin)
    json.dump(payload["variables"],open("../write.json","w"))
    print("e"*40)
elif args[0]=='workflow':
    assert args[-1]=='version=1.2.3'
elif 'commits/main' in args[1]: print(os.environ['GITHUB_SHA'])
elif 'issues?' in args[-1]: print('[[]]')
elif args[-1].endswith('/latest'): print('{"tag_name":"v1.2.3","draft":false,"prerelease":false}')
elif 'fixture/root/releases?' in args[-1]:
    assets=[dict(name=n,state='uploaded',size=1) for n in ('frontend.json','frontend.tar.gz')]
    print(json.dumps([[dict(tag_name='frontend-v1.2.3-'+os.environ['PARENT'],draft=False,assets=assets)]]))
else: raise AssertionError(args)
""")
        gh.chmod(0o755)
        output = tmp / "output"
        env = dict(
            os.environ,
            PATH=str(tmp) + os.pathsep + os.environ["PATH"],
            GITHUB_SHA=git(child, "rev-parse", "HEAD"),
            GITHUB_REPOSITORY="fixture/child",
            GITHUB_EVENT_NAME="schedule",
            GITHUB_OUTPUT=str(output),
            PARENT=updated,
        )
        commands = dict(
            (line.split()[-1], line.split())
            for line in re.findall(
                r"run: (python3 .*parent_ci.py .*)", workflow.read_text()
            )
        )
        subprocess.run(commands["discover"], cwd=child, env=env, check=True)
        env.update(
            {
                k.upper(): v
                for k, v in (
                    line.split("=", 1) for line in output.read_text().splitlines()
                )
            }
        )
        env["LOCK_DIGEST"] = env["DIGEST"]
        git(child, "restore", ".")  # Each job starts from a fresh checkout.
        subprocess.run(commands["validate"], cwd=child, env=env, check=True)
        self.assertEqual((child / script.name).read_bytes(), script.read_bytes())
        self.assertEqual(layers.lock(child)[0]["revision"], updated)
        git(child, "restore", ".")
        subprocess.run(
            commands["finish"],
            cwd=child,
            env=dict(env, BUILD_RESULT="success"),
            check=True,
        )
        request = json.loads((tmp / "write.json").read_text())
        self.assertEqual(request["head"], env["GITHUB_SHA"])
        self.assertEqual(
            {entry["path"] for entry in request["changes"]["additions"]},
            {"frontend.lock", "frontend.validation.json", "parent_ci.py"},
        )
