import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import chdir, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import author
import ci_release as ci
import release
import starter as st
import toolkit


class Release(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(chdir(self.root))
        self.enterContext(
            patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_GLOBAL=os.devnull)
        )
        self.tree = self.root / "source"
        (self.tree / "apps/web/src").mkdir(parents=True)
        self.commit = "a" * 40
        self.version = "1.2.3"
        self.result = dict(commit=self.commit, tree="b" * 40, version=self.version)

    def test_managed_frontend_references(self):
        allowed = {
            "totalolage/t3-code-living-frontend",
            "owner/example-ui",
            "owner/parent-ui",
            "owner/my-ui",
        }
        for name, data in toolkit.files(st.HERE).items():
            text = data.decode().replace(r"\/", "/")
            for slug in re.findall(r"\b[\w-]+/(?:t3-code-[\w-]+|[\w-]+-ui)\b", text):
                self.assertIn(slug.lower(), allowed, name)

    def test_replay_preserves_previous_outputs_and_uses_validated_target(self):
        for name in ("candidate", "output"):
            Path(name).mkdir()
            (Path(name) / "keep").touch()
        Path("frontend.yaml").write_text("extends: null\npatches: []\n")
        Path("integration.patch").touch()
        st.save(Path("frontend.lock"), [])
        st.save(
            ci.VALIDATION,
            dict(target=self.version, sha256=ci.checksum(Path("frontend.lock"))),
        )
        with (
            patch.object(release, "git", side_effect=["", "", self.commit, "b" * 40] * 2),
            patch.object(
                ci, "candidate", return_value=dict(tree=self.tree)
            ) as candidate,
            patch.dict(os.environ, SSH_AUTH_SOCK="agent"),
        ):
            first, _, result = release.replay(self.root, None)
            self.assertEqual(result, self.result)
            app, target = candidate.call_args.args
            self.assertEqual(target, self.version)
            self.assertEqual(app.env["SSH_AUTH_SOCK"], "agent")
            second, _, _ = release.replay(self.root, "1.2.4")
            self.assertEqual(candidate.call_args.args[1], "1.2.4")
            self.assertNotEqual(first, second)
        for name in ("candidate", "output"):
            self.assertTrue((Path(name) / "keep").exists())

    def test_tidy_removes_only_unused_copies_nobody_edited(self):
        home = self.root / "copies"
        current = home / "current"

        def git(tree, *args):
            return release.git(tree, "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args)

        def copy(name, age=2, edit=lambda source, work: None, packages=True):
            run = home / name
            source = run / "source"
            source.mkdir(parents=True)
            git(source, "init", "-q")
            (source / ".gitignore").write_text("node_modules/\n")
            (source / "file").touch()
            git(source, "add", ".")
            git(source, "commit", "-qm", "Start")
            tip = git(source, "rev-parse", "HEAD")
            st.save(run / "baseline.json", dict(tip=tip))
            work = run / ("work-" + "a" * 32)
            git(source, "worktree", "add", "-q", "--detach", str(work), tip)
            git(work, "commit", "-q", "--allow-empty", "-m", "Rebased")
            git(source, "update-ref", "refs/frontend/candidates/key", git(work, "rev-parse", "HEAD"))
            for tree in (source, work) if packages else ():
                (tree / "node_modules").mkdir()
            edit(source, work)
            when = time.time() - age * release.DAY
            for path in [*run.rglob("*"), run]:
                os.utime(path, (when, when), follow_symlinks=False)
            return run

        def commit(source, work):
            git(work, "commit", "-q", "--allow-empty", "-m", "By hand")

        def stash(source, work):
            (source / "file").write_text("edit")
            git(source, "stash")

        copy("current")
        copy("replay-done")
        copy("replay-recent", age=0.5)
        edited = [
            copy("replay-changed", edit=lambda source, work: (work / "file").write_text("edit")),
            copy("replay-staged", edit=lambda source, work: (
                (source / "new").touch(), git(source, "add", "new"))),
            copy("replay-untracked", edit=lambda source, work: (work / "new").touch()),
            copy("replay-committed", edit=commit),
            copy("replay-stashed", edit=stash),
            copy("b" * 64),
        ]
        later = copy("replay-edited-later", edit=lambda source, work: (work / "file").write_text("x"))
        os.utime(later / ("work-" + "a" * 32) / "file")
        (home / "test-logs").mkdir()
        (home / "old-interrupted/part").mkdir(parents=True)
        (home / "replay-broken/source/.git").mkdir(parents=True)
        os.utime(home / "replay-broken", (0, 0))
        with patch.object(release, "workspace", return_value=current), redirect_stderr(io.StringIO()):
            release.tidy(self.root)
        self.assertEqual(
            {path.name for path in home.iterdir()},
            {"current", "replay-recent", "replay-edited-later", "test-logs", "replay-broken"}
            | {run.name for run in edited},
        )
        for run in edited:
            self.assertFalse(list(run.glob("*/node_modules")), run.name)
            self.assertTrue((run / "source/file").exists())
        self.assertEqual((home / "replay-changed" / ("work-" + "a" * 32) / "file").read_text(), "edit")
        for name in ("current", "replay-recent", "replay-edited-later"):
            self.assertEqual(len(list((home / name).glob("*/node_modules"))), 2, name)

    def test_replay_refuses_inputs_git_status_hides(self):
        Path("frontend").mkdir()
        Path("frontend.yaml").write_text("extends: null\npatches: []\n")
        Path(".gitignore").write_text("local*\nnode_modules/\n")
        release.git(self.root, "init", "-q")
        release.git(self.root, "add", ".gitignore", "frontend.yaml")
        release.git(
            self.root,
            *("-c", "user.name=T", "-c", "user.email=t@example.invalid"),
            *("commit", "-qm", "Start"),
        )
        nested = Path("frontend/node_modules/example/index.d.ts")
        nested.parent.mkdir(parents=True)
        nested.touch()
        self.assertEqual(len(release.committed(self.root)), 40)
        module = Path("frontend/local.ts")
        module.touch()
        with self.assertRaisesRegex(ValueError, "ignored replay inputs"):
            release.committed(self.root)

        def extend(patches):
            Path("frontend.yaml").write_text(f"extends: owner/parent\n{patches}\n")
            release.git(
                self.root,
                *("-c", "user.name=T", "-c", "user.email=t@example.invalid"),
                *("commit", "-qam", "Extend"),
            )

        extend("patches: []")
        self.assertEqual(len(release.committed(self.root)), 40)
        Path("local.patch").touch()
        extend("patches:\n  - local.patch")
        with self.assertRaisesRegex(ValueError, "ignored replay inputs"):
            release.committed(self.root)

    def test_origin_accepts_ssh_aliases_for_the_same_repository_only(self):
        repo = "owner/example-ui"
        for remote in (
            "https://github.com/owner/example-ui.git",
            "git@github.com:owner/example-ui.git",
            "github-alias:owner/example-ui",
            "ssh://git@github.com/owner/example-ui.git",
        ):
            self.assertTrue(release.matches_origin(remote, repo), remote)
        for remote in (
            "https://example.invalid/owner/example-ui.git",
            "github-alias:owner/elsewhere.git",
            "/tmp/owner/example-ui",
        ):
            self.assertFalse(release.matches_origin(remote, repo), remote)

    def test_suite_commands_logs_and_failures(self):
        stub = self.root / "run command.py"
        stub.write_text("""import json, os, sys
assert sys.argv[1] == "one argument"
print(json.dumps([sys.argv[2:], os.getcwd(), os.getenv("APP_VERSION"), os.getenv("FRONTEND_TEST_SRC")]))
if "unit" in sys.argv:
    assert "--reporter=default" in sys.argv and "--reporter=json" in sys.argv
    path = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--outputFile.json="))
    with open(path, "w") as report:
        json.dump({"testResults": [
            dict(name=os.path.abspath("src/menu.ts"), status="failed", assertionResults=[
                dict(status="failed", fullName="menu opens"), dict(status="passed"),
            ]),
            dict(name="src/load.ts", status="failed", assertionResults=[]),
        ]}, report)
    sys.exit(4)
if "browser" in sys.argv:
    sys.exit(5)
""")
        paths = ["one file.ts", "src/two"]
        prefix = shlex.join([sys.executable, str(stub), "one argument"])
        with patch.dict(os.environ, FRONTEND_RUN=prefix):
            with self.assertRaisesRegex(ValueError, "suites failed"):
                release.test(self.root, self.root, self.tree, self.result, paths)
            result = st.read(Path("result.json"))
            for key, value in self.result.items():
                self.assertEqual(result[key], value)
            self.assertEqual(result["suites"]["unit"], 4)
            self.assertEqual(result["suites"]["browser"], 5)
            self.assertEqual(
                result["failures"]["unit"],
                dict(
                    tests=[dict(file="src/menu.ts", name="menu opens")],
                    files=["src/load.ts"],
                ),
            )
            self.assertIn("Missing", result["failures"]["browser"]["error"])
            self.assertEqual(st.read(Path("browser.log"))[0][-2:], paths)
            self.assertEqual(st.read(Path("dependencies.log"))[0], ["vp", "i"])
            self.assertEqual(st.read(Path("build.log"))[2], self.version)
            self.assertEqual(st.read(Path("check.log"))[1], str(self.tree))
            self.assertEqual(
                st.read(Path("node.log"))[3], str(self.tree / "apps/web/src")
            )
            self.assertEqual(st.read(Path("python.log"))[0][-2:], ["-m", "unittest"])
            stub.write_text("pass")
            with redirect_stdout(io.StringIO()) as out:
                release.test(self.root, self.root, self.tree, self.result, [])
            self.assertIn("browser skipped", out.getvalue())
            self.assertNotIn("browser", st.read(Path("result.json"))["suites"])

    def test_failed_suite_with_no_failed_tests_or_unreadable_report(self):
        report = Path("unit.json")
        st.save(report, dict(testResults=[]))
        self.assertEqual(release.failures(report, self.tree), dict(tests=[], files=[]))
        for data in ("{", "{}", '{"testResults":[null]}'):
            report.write_text(data)
            self.assertIn("Unreadable", release.failures(report, self.tree)["error"])

    def test_wait_for_success_and_complete_release(self):
        repo = "owner/project"
        main = json.dumps(dict(sha=self.commit))
        success = json.dumps(
            dict(workflow_runs=[dict(status="completed", conclusion="success")])
        )
        row = dict(
            draft=False,
            tag_name=f"frontend-v{self.version}-{self.commit}",
            assets=[
                dict(name=n, state="uploaded", size=1)
                for n in ("frontend.json", "frontend.tar.gz")
            ],
        )
        with (
            patch.object(release.subprocess, "check_output") as gh,
            patch.object(release.time, "sleep"),
        ):
            gh.side_effect = [
                main,
                '{"workflow_runs":[]}',
                main,
                success,
                "[[]]",
                main,
                success,
                json.dumps([[row]]),
            ]
            release.wait_for_release(repo, self.commit, self.version)
            self.assertIn("head_sha=" + self.commit, gh.call_args_list[1].args[0][-1])
            gh.side_effect = [main, success.replace("success", "failure")]
            with self.assertRaisesRegex(ValueError, "did not succeed"):
                release.wait_for_release(repo, self.commit, self.version)
            gh.side_effect = [json.dumps(dict(sha="c" * 40))]
            with self.assertRaisesRegex(ValueError, "origin/main"):
                release.wait_for_release(repo, self.commit, self.version)
            with self.assertRaisesRegex(ValueError, "Timed out"):
                release.wait_for_release(repo, self.commit, self.version, timeout=0)

    def test_install_waits_then_uses_the_named_transaction(self):
        state = self.root / "state"
        state.mkdir()
        (self.root / "userdata").mkdir()
        st.save(state / "config.json", dict(distribution="owner/project", home=str(self.root)))
        st.save(self.root / "userdata/server-runtime.json", dict(serverVersion=self.version))
        with (
            patch.object(release, "wait_for_release") as wait,
            patch.object(release, "git", return_value="git@github.com:owner/project.git"),
            patch.object(release, "committed", return_value=self.commit),
            patch.object(sys, "argv", ["tool", "install", "--wait", str(state)]),
            patch("transaction.install") as install,
            redirect_stdout(io.StringIO()) as out,
            redirect_stderr(io.StringIO()),
        ):
            receipt = dict(now="opaque", candidate="opaque", outcome="live", replaced=False)
            install.return_value = receipt, 0
            author.main()
            wait.assert_called_once_with("owner/project", self.commit, self.version)
            root, tag, name, timeout = install.call_args.args
            self.assertEqual((root, tag, timeout), (state, f"frontend-v{self.version}-{self.commit}", 120))
            self.assertIn(name, out.getvalue())
            self.assertIn("opaque", out.getvalue())
            self.assertIn("Healthy marker confirmed", out.getvalue())
            for code in (1, 3, 4, 5, 6, 7):
                install.return_value = receipt, code
                with self.assertRaises(SystemExit) as stopped:
                    author.main()
                self.assertEqual(stopped.exception.code, min(code, 4))
            install.return_value = receipt | dict(candidate=None), 0
            with self.assertRaises(SystemExit) as stopped:
                author.main()
            self.assertEqual(stopped.exception.code, 1)
            wait.reset_mock()
            with (
                patch.dict(os.environ, FRONTEND_INSTALL_BY="not valid"),
                self.assertRaisesRegex(ValueError, "FRONTEND_INSTALL_BY"),
            ):
                release.install(self.root, state)
            wait.assert_not_called()
            with patch.object(release, "git", return_value="other"):
                with self.assertRaisesRegex(ValueError, "origin"):
                    release.install(self.root, state)
