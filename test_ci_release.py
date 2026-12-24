import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import ci_release as ci


class Releases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "output"
        self.out.mkdir()
        self.gh = Mock()
        self.enterContext(patch.object(ci, "parent_targets", return_value=None))
        self.enterContext(
            patch.object(ci, "VALIDATION", self.root / "frontend.validation.json")
        )
        self.enterContext(
            patch.multiple(
                ci, OUT=self.out, REPO="owner/project", REV="a" * 40, gh=self.gh
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                VERSION="",
                GITHUB_EVENT_NAME="push",
                GITHUB_RUN_ID="123",
                IPD_LABEL="repair",
            )
        )

    def targets(self):
        with redirect_stdout(io.StringIO()) as output:
            ci.plan()
        values = dict(line.split("=", 1) for line in output.getvalue().splitlines())
        self.repairs = json.loads(values["repairs"])
        return json.loads(values["targets"])

    def latest(self, tag="v0.1.16", **flags):
        return json.dumps(dict(tag_name=tag, draft=False, prerelease=False) | flags)

    def test_root_uses_only_latest(self):
        def api(*args):
            if args == ("api", ci.UPSTREAM + "/latest"):
                return self.latest()
            if args[-1] == ci.UPSTREAM + "?per_page=100":
                return json.dumps(
                    [dict(tag_name="v0.1.17-nightly.20261216.1", draft=False)]
                )
            self.assertTrue(args[-1].startswith("repos/owner/project/"))
            return "[]"

        self.gh.side_effect = api
        self.assertEqual(self.targets(), ["0.1.16"])
        self.assertEqual(self.repairs, [])
        self.assertEqual(self.gh.call_count, 3)

    def test_invalid_latest(self):
        for response in (
            self.latest(draft=True),
            self.latest(prerelease=True),
            self.latest("v0.1.17-nightly.20261216.1"),
            self.latest("0.1.16"),
            self.latest("v0.1.17-rc.1"),
            "{}",
            "null",
            '{"tag_name":"v1.2.3"}',
        ):
            self.gh.return_value = response
            with self.subTest(response=response), self.assertRaises(ValueError):
                self.targets()

    def test_historical_failures(self):
        nightly = "0.1.17-nightly.20261216.1"

        def issue(version):
            return json.loads(self.issue("b" * 40)) | dict(
                title=ci.TITLE + version, number=7
            )

        def release(version):
            return dict(tag_name=f"frontend-v{version}-{ci.REV}", draft=False)

        issues = [
            issue(v)
            for v in (nightly, "bad", "0.1.17-rc.1", "0.1.17-nightly.20261216.2")
        ]
        published = [release("0.1.16"), release(nightly)]
        for event in ("push", "schedule"):
            os.environ["GITHUB_EVENT_NAME"] = event
            for retry, repaired in ((False, False), (True, False), (True, True)):
                self.gh.side_effect = [
                    self.latest(),
                    json.dumps([issues + ([issue("1.0.0")] if retry else [])]),
                    json.dumps([published + ([release("1.0.0")] if repaired else [])]),
                ]
                self.assertEqual(
                    self.targets(), ["1.0.0"] if retry and not repaired else []
                )
                self.assertEqual(self.repairs, ["1.0.0"] if repaired else [])
        self.assertTrue(all(call.args[0] == "api" for call in self.gh.call_args_list))

    def test_channels_retry_and_dedup(self):
        self.gh.side_effect = [
            self.latest("v1.2.3"),
            json.dumps(
                [
                    [
                        dict(title=ci.TITLE + v, user=dict(login=user), number=42)
                        for v, user in [
                            ("1.0.0", "github-actions[bot]"),
                            ("1.1.1", "other"),
                        ]
                    ]
                ]
            ),
            json.dumps([[dict(tag_name=ci.tag("1.2.3"), draft=False)]]),
        ]
        self.assertEqual(self.targets(), ["1.0.0"])

    def test_scheduled_failure_waits_for_push(self):
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.gh.side_effect = [
            self.latest("v1.2.3"),
            json.dumps(
                [
                    [
                        dict(
                            title=ci.TITLE + "1.2.3",
                            body=f"Failed during **build** at `{ci.REV}`.",
                            user=dict(login="github-actions[bot]"),
                            number=7,
                        )
                    ]
                ]
            ),
            "[]",
        ]
        self.assertEqual(self.targets(), [])

    def test_lock_target_survives_descendant_and_ignores_subject(self):
        with chdir(self.root):

            def git(*args):
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Test",
                        "-c",
                        "user.email=test@example.invalid",
                        "-c",
                        "commit.gpgsign=false",
                        *args,
                    ],
                    check=True,
                )

            git("init", "-q")
            lock = Path("frontend.lock")
            lock.write_text("[]")
            record = {"target": "1.2.3", "sha256": ci.checksum(lock)}
            ci.VALIDATION.write_text(json.dumps(record))
            git("add", ".")
            git("commit", "-qm", "Refresh frontend parent lock")
            Path("README.md").write_text("documentation")
            git("add", ".")
            git("commit", "-qm", "Refresh frontend parent lock for version 1.2.3")
            ci.REV = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip()

            def plan(event):
                os.environ["GITHUB_EVENT_NAME"] = event
                self.gh.side_effect = [self.latest("v1.2.4"), "[[]]", "[]"]
                return self.targets()

            for event in ("push", "schedule"):
                self.assertEqual(plan(event), ["1.2.3", "1.2.4"])
            lock.write_text("changed")
            self.assertEqual(plan("schedule"), ["1.2.4"])
            lock.write_text("[]")
            ci.VALIDATION.write_text(json.dumps(record | {"target": "ersion 1.2.3"}))
            self.assertEqual(plan("schedule"), ["1.2.4"])
            ci.VALIDATION.write_text(
                json.dumps(record | {"target": "1.2.5-nightly.20261216.1"})
            )
            self.assertEqual(plan("push"), ["1.2.4"])
            ci.VALIDATION.unlink()
            self.assertEqual(plan("schedule"), ["1.2.4"])

    def test_schedule_recovers_lock_commit_after_failed_dispatch(self):
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        issue = json.loads(self.issue("b" * 40)) | {"number": 7}
        for stable in ("v1.0.0", "v1.0.1"):
            self.gh.side_effect = [
                self.latest(stable),
                json.dumps([[issue]]),
                "[]",
            ]
            self.assertIn("1.0.0", self.targets())

    def issue(self, revision):
        return json.dumps(
            dict(
                state="open",
                title=ci.TITLE + "1.0.0",
                user=dict(login="github-actions[bot]"),
                body=f"Failed during **check** at `{revision}`.",
            )
        )

    def test_obsolete_run_and_newer_issue_are_never_closed(self):
        self.gh.return_value = "b" * 40
        ci.reconcile("1.0.0")
        self.assertEqual(self.gh.call_count, 1)
        self.gh.side_effect = [self.issue("b" * 40), "behind"]
        ci.close_repair("1.0.0", 7)
        self.assertFalse(any(c.args[0] == "issue" for c in self.gh.call_args_list))

    def test_repair_can_close_ancestor_failure(self):
        self.gh.side_effect = [self.issue("b" * 40), "ahead", ci.REV, ""]
        ci.close_repair("1.0.0", 7)
        self.assertEqual(self.gh.call_args.args[:3], ("issue", "close", "7"))

    def test_reconcile_closes_only_published_failures(self):
        self.gh.side_effect = [ci.REV, self.issue(ci.REV), ci.REV, ""]
        with (
            patch.object(ci, "failures", return_value={"1.0.0": 7, "1.1.0": 8}),
            patch.object(ci, "published_tags", return_value={ci.tag("1.0.0")}),
        ):
            ci.reconcile("1.0.0")
        self.gh.assert_called_with(
            "issue", "close", "7", "--comment", f"Published {ci.tag('1.0.0')}"
        )

    def test_stale_cleanup_rerun_cannot_displace_pending_publisher(self):
        workflow = (
            Path(ci.__file__).parent / ".github/workflows/frontend-release.yml"
        ).read_text()
        if "  cascade:" in workflow:
            self.assertIn(
                "uses: totalolage/t3-code-living-frontend/.github/workflows/frontend-release.yml@main",
                workflow,
            )
            return
        self.assertIn("  queue: max", workflow.split("jobs:")[0])
        jobs = {
            "cleanup": workflow.split("  reconcile:\n")[1].split("  build:\n")[0],
            "publish": workflow.split("  publish:\n")[1],
        }
        # A previous cleanup holds the lock while a push and an old rerun arrive.
        pending = []
        for name in ("publish", "cleanup"):
            job = jobs[name]
            if "      queue: max\n" not in job:
                pending.clear()
            pending.append(name)
        self.assertEqual(pending, ["publish", "cleanup"])
        self.assertIn("      queue: max\n", jobs["publish"])

    def test_publisher_restores_only_the_build_of_its_own_attempt(self):
        workflow = (
            Path(ci.__file__).parent / ".github/workflows/frontend-release.yml"
        ).read_text()
        if "  cascade:" in workflow:
            return
        build = workflow.split("  build:\n")[1].split("  publish:\n")[0]
        publish = workflow.split("  publish:\n")[1]
        key = "frontend-${{ matrix.target }}-${{ github.run_id }}-${{ github.run_attempt }}"
        (saved,) = build.split("actions/cache/")[1:]
        (restored,) = publish.split("actions/cache/")[1:]
        self.assertTrue(saved.startswith("save@v4\n        if: always()\n"))
        self.assertTrue(restored.startswith("restore@v4\n"))
        for step in (saved, restored):
            self.assertIn(f"          key: {key}\n", step)
            # The path is part of a cache's identity.
            self.assertIn("          path: implementation/output/\n", step)
        # A lost build must fail its release, not publish the build of an earlier attempt.
        self.assertNotIn("restore-keys", publish)
        self.assertNotIn("contents: write", build)

    def test_every_hosted_build_gets_swap_first(self):
        folder = Path(ci.__file__).parent / ".github/workflows"
        for file in folder.glob("frontend-*.yml"):
            workflow = file.read_text()
            if "  cascade:" in workflow:
                continue
            with self.subTest(file.name):
                before, build, _ = workflow.partition("ci_release.py build\n")
                self.assertTrue(build)
                job = before.rsplit("    steps:\n", 1)[1]
                self.assertIn("      - run: bash ../orchestration/swap.sh\n", job)

    def test_cleanup_and_publication_share_the_same_target_lock(self):
        workflow = (
            Path(ci.__file__).parent / ".github/workflows/frontend-release.yml"
        ).read_text()
        if "  cascade:" not in workflow:
            cleanup = workflow.split("  reconcile:\n")[1].split("  build:\n")[0]
            publish = workflow.split("  publish:\n")[1]
            for job in (cleanup, publish):
                self.assertIn(
                    "    concurrency:\n      group: frontend-publish-${{ matrix.target }}\n",
                    job,
                )
                self.assertIn("TARGET: ${{ matrix.target }}", job)
        with (
            patch.object(ci, "failures", return_value={"1.0.0": 7, "1.1.0": 8}),
            patch.object(ci, "published_tags", return_value={ci.tag("1.0.0")}),
        ):
            os.environ["VERSION"] = "1.0.0"
            self.assertEqual(self.targets(), [])
            self.assertEqual(self.repairs, ["1.0.0"])
            self.gh.side_effect = [ci.REV, self.issue(ci.REV), ci.REV, ""]
            ci.reconcile("1.0.0")
            self.assertEqual(self.gh.call_args.args[:3], ("issue", "close", "7"))
            # A newer publisher now owns the lock. The old issue has already closed.
            self.gh.side_effect = None
            self.gh.return_value = ""
            ci.stage("check")
            with (
                patch.object(ci, "failures", return_value={}),
                patch.object(ci, "REV", "b" * 40),
                patch.object(ci, "current_main", return_value=True),
                self.assertRaises(ValueError),
            ):
                ci.publish("1.0.0")
            self.assertEqual(self.gh.call_args.args[:2], ("issue", "create"))
            self.assertIn("b" * 40, self.gh.call_args.args[-1])

    def test_build_failure_excerpt(self):
        def fail(target):
            ci.stage("check")
            print("error token=private", file=ci.sys.stderr)
            print("TS2322: Type mismatch @someone ```" + "!" * 8000, file=ci.sys.stderr)
            raise ValueError("Version mismatch")

        with patch.object(ci, "build_candidate", fail), self.assertRaises(ValueError):
            ci.build("1.0.0")
        ci.report("1.0.0", None, ci.st.read(self.out / "status.json"))
        body = self.gh.call_args.args[-1]
        self.assertIn("TS2322: Type mismatch", body)
        self.assertIn("Version mismatch", body)
        self.assertNotIn("private", body)
        self.assertNotIn("@someone", body)
        self.assertLess(len(body), 2000)

    def test_manual(self):
        for version in (
            "1.0.0-nightly.20261216.1",
            "v1.0.0",
            "1.0.0-rc.1",
            "1.0.0-beta",
            "1.2",
            "123456789.0.0",
            "1.2.3 ",
            "１.2.3",
        ):
            os.environ["VERSION"] = version
            with (
                self.subTest(version=version),
                self.assertRaisesRegex(ValueError, "bare stable"),
            ):
                ci.plan()
            for job in (ci.prepare, ci.build, ci.publish, ci.reconcile):
                with (
                    self.subTest(job=job, version=version),
                    self.assertRaisesRegex(ValueError, "bare stable"),
                ):
                    job(version)
        ci.parent_targets.assert_not_called()
        self.gh.assert_not_called()
        self.assertFalse(list(self.out.iterdir()))
        os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        os.environ["VERSION"] = "1.0.0"
        self.gh.return_value = "[]"
        self.assertEqual(self.targets(), ["1.0.0"])

    def test_setup_and_replay(self):
        install = Mock(repo=self.root, root=self.root)
        install.snapshot.return_value = dict(base="old", tip="custom")
        install.resolve.return_value = "old"
        install.record_series.return_value = {"commit": "custom"}
        self.assertEqual(ci.candidate(install, "1.0.0")["commit"], "custom")
        install.setup.assert_called_once_with(Path.cwd())
        install.replay.assert_not_called()
        install.resolve.return_value = "new"
        install.replay.side_effect = subprocess.CalledProcessError(1, "git")
        (self.root / "work-example").mkdir()
        install.git.return_value = "apps/web/src/file.ts"
        with self.assertRaises(subprocess.CalledProcessError):
            ci.candidate(install, "1.0.1")
        self.assertEqual(install.replay.call_args.args[0]["old"], "old")
        self.assertEqual(
            ci.st.read(self.out / "status.json")["conflicts"], ["apps/web/src/file.ts"]
        )

    def test_archive_and_publish(self):
        dist = self.root / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "index.html").write_text("index")
        os.link(dist / "index.html", dist / "assets/file")
        ci.package(dist, "1.0.0", "b" * 40)
        with tarfile.open(self.out / "frontend.tar.gz") as tar:
            self.assertEqual(tar.getnames(), ["assets", "assets/file", "index.html"])
            self.assertTrue(all(m.isfile() or m.isdir() for m in tar))
        data = ci.st.read(self.out / "frontend.json")
        self.assertEqual(data["digest"], ci.st.digest(dist))
        ci.stage("complete")
        self.gh.side_effect = [ci.REV, "[]", "[]", ""]
        ci.publish("1.0.0")
        self.assertEqual(
            self.gh.call_args.args[:3],
            ("release", "create", "frontend-v1.0.0-" + "a" * 40),
        )
        (dist / "link").symlink_to("index.html")
        with self.assertRaises(ValueError):
            ci.package(dist, "1.0.0", "b" * 40)
        (dist / "link").unlink()
        os.mkfifo(dist / "fifo")
        with self.assertRaises(ValueError):
            ci.package(dist, "1.0.0", "b" * 40)

    def test_existing_release_is_untouched(self):
        self.gh.side_effect = [
            ci.REV,
            "[]",
            json.dumps([[dict(tag_name=ci.tag("1.0.0"), draft=False)]]),
        ]
        ci.publish("1.0.0")
        self.assertEqual(self.gh.call_count, 3)

    def test_failure_updates_issue_without_injecting_markdown(self):
        ci.stage("replay", ["apps/web/file.ts", "@someone", "foo\n```"])
        self.gh.side_effect = [
            ci.REV,
            json.dumps(
                [
                    [
                        dict(
                            title=ci.TITLE + "1.0.0",
                            user=dict(login="github-actions[bot]"),
                            number=7,
                        )
                    ]
                ]
            ),
            "[]",
            "",
        ]
        with self.assertRaises(ValueError):
            ci.publish("1.0.0")
        args = self.gh.call_args.args
        self.assertEqual(args[:5], ("issue", "edit", "7", "--add-label", "repair"))
        for fragment in [
            "apps/web/file.ts",
            "actions/runs/123",
            "ci_release.py prepare",
            "replay",
        ]:
            self.assertIn(fragment, args[-1])
        self.assertNotIn("@someone", args[-1])

    def test_pr_target_and_prepare(self):
        self.gh.return_value = self.latest("v0.1.17")
        self.assertEqual(ci.pr_target(), "0.1.17")
        with patch.object(ci, "parent_targets", return_value={"0.1.9", "0.1.17", "0.1.16"}):
            self.assertEqual(ci.pr_target(), "0.1.17")
        with patch.object(ci, "parent_targets", return_value=set()):
            with self.assertRaisesRegex(ValueError, "No published parent release"):
                ci.pr_target()
        output = self.root / "github-output"
        with (
            patch.dict(os.environ, GITHUB_OUTPUT=str(output)),
            patch.object(ci, "pr_target", return_value="0.1.17"),
            patch.object(ci, "prepare") as prepare,
        ):
            ci.pr_prepare()
        prepare.assert_called_once_with("0.1.17")
        self.assertEqual(output.read_text().splitlines(), ["target=0.1.17"])


class GhHelper(unittest.TestCase):
    def test_gh_token_override_scopes_env(self):
        with patch.object(ci.subprocess, "check_output", return_value="ok\n") as run:
            self.assertEqual(ci.gh("api", "user"), "ok")
            self.assertIsNone(run.call_args.kwargs["env"])
            self.assertEqual(ci.gh("api", "user", token="secret-token"), "ok")
            self.assertEqual(run.call_args.kwargs["env"]["GH_TOKEN"], "secret-token")
