import base64
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

import parent_ci as parent
from parent_ci import ci


class ParentUpdates(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(root))
        self.enterContext(
            patch.dict(
                os.environ,
                GITHUB_EVENT_NAME="schedule",
                GITHUB_RUN_ID="17",
                GITHUB_OUTPUT=str(root / "outputs"),
                IPD_LABEL="repair",
                BUILD_RESULT="success",
            )
        )
        self.enterContext(
            patch.multiple(ci, gh=self.gh, REV="a" * 40, REPO="private/child")
        )
        self.enterContext(
            patch.object(ci, "parent_targets", return_value={"1.2.3", "1.2.4"})
        )
        self.enterContext(
            patch.object(
                parent,
                "managed_changes",
                return_value={"starter.py": b"new", "obsolete.py": None},
            )
        )
        self.main = ci.REV
        self.stable = "v1.2.3"
        self.flags = {}
        self.data = b"new lock\n"
        self.issues = []
        self.writes = []
        self.tokens = []
        self.manifest = self.enterContext(
            patch.object(
                parent.layers, "manifest", return_value={"extends": "public/parent"}
            )
        )
        self.refresh = self.enterContext(
            patch.object(parent.layers, "refresh", side_effect=self.update)
        )

    def update(self, root):
        self.assertEqual(root, Path.cwd())
        (root / "frontend.lock").write_bytes(self.data)
        return True

    def gh(self, *args, payload=None, token=None):
        if token is not None:
            self.tokens.append((args[:2], token))
        if payload:
            self.request = json.loads(payload)
        if args[:2] == ("api", "repos/private/child/commits/main"):
            return self.main
        if args == (
            "api",
            "--paginate",
            "--slurp",
            "repos/private/child/issues?state=open&per_page=100",
        ):
            return json.dumps([self.issues])
        if args == ("api", ci.UPSTREAM + "/latest"):
            return json.dumps(
                {"tag_name": self.stable, "draft": False, "prerelease": False}
                | self.flags
            )
        self.writes.append(args)
        if args[:2] == ("api", "graphql"):
            return "b" * 40
        if args[:2] == ("issue", "create"):
            self.issues.append(
                dict(
                    title=args[3],
                    number=42,
                    user={"login": "github-actions[bot]"},
                    body=args[-1],
                )
            )
        elif args[:2] == ("issue", "edit"):
            self.issues[-1]["body"] = args[-1]
        elif args[:2] == ("issue", "close"):
            self.issues.pop()
        else:
            self.assertEqual(args[:2], ("workflow", "run"))
        return ""

    def plan(self):
        path = Path(os.environ["GITHUB_OUTPUT"])
        path.write_text("")
        parent.plan()
        return dict(line.split("=", 1) for line in path.read_text().splitlines())

    def schedule(self):
        result = self.plan()
        self.assertEqual(
            result,
            dict(target=self.stable[1:], digest=hashlib.sha256(self.data).hexdigest()),
        )
        os.environ.update(TARGET=result["target"], LOCK_DIGEST=result["digest"])

    def test_only_verified_lock_committed_then_dispatch(self):
        self.schedule()
        parent.check(parent.candidate())
        Path("frontend.lock").write_text("untrusted")
        parent.finish()
        mutation, dispatch = self.writes
        self.assertEqual(mutation[:4], ("api", "graphql", "--input", "-"))
        query = self.request["query"]
        self.assertIn("expectedHeadOid:$head", query)
        self.assertIn("$changes:FileChanges!", query)
        fields = self.request["variables"]
        self.assertEqual(fields["head"], ci.REV)
        self.assertEqual(fields["repo"], "private/child")
        changes = fields["changes"]
        self.assertEqual(changes["deletions"], [{"path": "obsolete.py"}])
        files = {
            entry["path"]: base64.b64decode(entry["contents"], validate=True)
            for entry in changes["additions"]
        }
        self.assertEqual(files["starter.py"], b"new")
        self.assertEqual(files["frontend.lock"], self.data)
        self.assertEqual(
            json.loads(files["frontend.validation.json"]),
            {"target": "1.2.3", "sha256": hashlib.sha256(self.data).hexdigest()},
        )
        self.assertEqual(
            dispatch,
            (
                "workflow",
                "run",
                "frontend-release.yml",
                "--ref",
                "main",
                "-f",
                "version=1.2.3",
            ),
        )

    def test_wait_for_parent_without_repair_issue(self):
        with patch.object(ci, "parent_targets", return_value={"1.2.2"}):
            self.assertEqual(self.plan(), {})
            self.assertFalse(self.writes)

    def test_unvalidated_upstream_latest_plans_nothing(self):
        for stable, flags in [
            ("v1.2.3", {"prerelease": True}),
            ("v1.2.3", {"draft": True}),
            ("v1.2.3-rc.1", {}),
            ("1.2.3", {}),
        ]:
            with self.subTest(stable=stable, flags=flags):
                self.stable, self.flags = stable, flags
                with self.assertRaises(ValueError):
                    self.plan()
                self.assertFalse(self.writes)

    def test_validated_stable_survives_new_release(self):
        self.schedule()
        self.stable = "v1.2.4"
        parent.finish()
        self.assertIn("version=1.2.3", self.writes[-1])

    def test_invalid_target_has_no_side_effects(self):
        self.schedule()
        self.refresh.reset_mock()
        for target in ("1.2.3-nightly.20261216.1", "v1.2.3", "1.2", ""):
            with self.subTest(target=target):
                os.environ["TARGET"] = target
                with self.assertRaises(ValueError):
                    parent.finish()
                with self.assertRaises(ValueError):
                    parent.validate()
        self.assertFalse(self.writes)
        self.refresh.assert_not_called()

    def test_races_do_not_publish(self):
        self.schedule()
        self.data = b"another parent"
        with self.assertRaisesRegex(ValueError, "Parent changed"):
            parent.check(parent.candidate())
        with self.assertRaisesRegex(ValueError, "Parent changed"):
            parent.finish()
        self.main = "c" * 40
        parent.finish()
        self.assertEqual(self.plan(), {})
        self.assertFalse(self.writes)

    def test_retry_keys_and_repair(self):
        self.issues.extend(
            [
                dict(title=parent.TITLE, number=1, user={"login": "human"}),
                dict(
                    title=parent.TITLE,
                    number=2,
                    user={"login": "github-actions[bot]"},
                    pull_request={},
                ),
            ]
        )
        self.schedule()
        os.environ.update(
            BUILD_RESULT="failure", DIAGNOSTIC="check failed\ntoken=bad\n@everyone"
        )
        parent.finish()
        (create,) = self.writes
        self.assertEqual(
            create[:6],
            ("issue", "create", "--title", parent.TITLE, "--label", "repair"),
        )
        self.assertIn("check failed", create[-1])
        self.assertNotIn("token", create[-1])
        self.assertNotIn("@everyone", create[-1])
        self.assertEqual(ci.failures(), {})
        self.assertEqual(self.plan(), {})
        os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        self.schedule()
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.stable = "v1.2.4"
        self.schedule()
        self.stable = "v1.2.3"
        self.main = ci.REV = "c" * 40
        self.schedule()
        self.main = ci.REV = "a" * 40
        self.data = b"changed"
        self.schedule()
        parent.finish()
        self.assertEqual(
            self.writes[-1][:5], ("issue", "edit", "42", "--add-label", "repair")
        )
        os.environ["BUILD_RESULT"] = "success"
        parent.finish()
        self.assertEqual(self.writes[-1][:3], ("issue", "close", "42"))

    def test_resolution_error_then_no_change(self):
        self.refresh.side_effect = ValueError("invalid pinned ancestry")
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "invalid pinned ancestry"):
                self.plan()
        (create,) = self.writes
        self.assertIn("invalid pinned ancestry", create[-1])
        self.refresh.side_effect = None
        self.refresh.return_value = False
        self.assertEqual(self.plan(), {})
        self.assertEqual(self.writes[-1][:3], ("issue", "close", "42"))
        self.manifest.return_value = {"extends": None}
        self.refresh.reset_mock()
        self.assertEqual(self.plan(), {})
        self.refresh.assert_not_called()

    def test_commit_race_cannot_dispatch_or_close(self):
        self.schedule()

        def race(*args, **kwargs):
            if args[:2] == ("api", "graphql"):
                raise RuntimeError("expectedHeadOid mismatch")
            return self.gh(*args)

        with (
            patch.object(ci, "gh", race),
            self.assertRaisesRegex(RuntimeError, "expectedHeadOid"),
        ):
            parent.finish()
        self.assertFalse(self.writes)

    def test_commit_token_used_only_for_branch_commit(self):
        os.environ["BUILD_RESULT"] = "failure"
        self.schedule()
        parent.finish()
        os.environ["BUILD_RESULT"] = "success"
        with patch.dict(os.environ, COMMIT_TOKEN="bypass-token"):
            parent.finish()
        self.assertEqual(self.tokens, [(("api", "graphql"), "bypass-token")])
        self.assertEqual(self.writes[-1][:3], ("issue", "close", "42"))


class LockCandidate(unittest.TestCase):
    def test_public_parent_pin_with_real_resolver(self):
        def fetch(repo, ref, dest, *, parents=None):
            self.assertIsNone(parents)
            self.assertEqual((repo, ref), ("public/parent", "refs/heads/main"))
            dest.mkdir()
            (dest / "frontend.yaml").write_text("extends: null\npatches: []\n")
            (dest / "frontend.lock").write_text("[]")
            return "b" * 40

        with (
            tempfile.TemporaryDirectory() as root,
            chdir(root),
            patch.object(parent.layers, "fetch", fetch),
        ):
            Path("frontend.yaml").write_text("extends: public/parent\npatches: []\n")
            Path("frontend.lock").write_text("[]")
            self.assertEqual(
                json.loads(parent.candidate()),
                [{"repo": "public/parent", "revision": "b" * 40}],
            )
            self.assertIsNone(parent.candidate())
