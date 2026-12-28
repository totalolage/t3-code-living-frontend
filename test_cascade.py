import io
import json
import os
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import ci_release as ci
import toolkit
import starter as st


class Cascade(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(chdir(self.root))
        self.enterContext(
            patch.dict(os.environ, VERSION="", GITHUB_EVENT_NAME="schedule")
        )
        self.enterContext(patch.multiple(ci, REV="a" * 40, REPO="private/work"))
        Path("frontend.yaml").write_text("extends: public/personal\npatches: []\n")
        st.save(
            Path("frontend.lock"), [dict(repo="public/personal", revision="b" * 40)]
        )
        self.releases = []

        def pages(endpoint):
            if endpoint == "repos/public/personal/releases?per_page=100":
                return self.releases
            self.assertTrue(endpoint.startswith("repos/private/work/"))
            return []

        self.enterContext(patch.object(ci, "pages", pages))
        self.enterContext(
            patch.object(
                ci, "gh", side_effect=AssertionError("child queried T3 directly")
            )
        )

    def plan(self):
        with redirect_stdout(io.StringIO()) as stream:
            ci.plan()
        return json.loads(stream.getvalue().split("targets=")[1])

    def test_mixed_parent_archives(self):
        assets = [
            dict(name=name, state="uploaded", size=5)
            for name in ("frontend.json", "frontend.tar.gz")
        ]

        def archive(version):
            return dict(
                tag_name=f"frontend-v{version}-" + "b" * 40, draft=False, assets=assets
            )

        self.releases.extend(
            archive("0.1.17-nightly.20261216." + n) for n in ("1", "2")
        )
        self.assertEqual(self.plan(), [])
        self.releases.extend(
            [
                archive("0.1.16"),
                archive("bad"),
                archive("0.1.17-rc.1"),
                archive("0.1.15") | dict(assets=assets[:1]),
                archive("0.1.14") | dict(tag_name="frontend-v0.1.14-" + "c" * 40),
            ]
        )
        self.assertEqual(self.plan(), ["0.1.16"])
        self.releases.append(archive("0.1.13"))
        self.assertEqual(self.plan(), ["0.1.13", "0.1.16"])

    def test_exact_parent_release_required_for_every_trigger(self):
        release = dict(
            tag_name="frontend-v1.2.3-" + "b" * 40,
            draft=False,
            assets=[
                dict(name=n, state="uploaded", size=5)
                for n in ("frontend.json", "frontend.tar.gz")
            ],
        )
        self.releases.extend(
            [
                release | dict(draft=True),
                release | dict(assets=[]),
                release | dict(tag_name="frontend-v1.2.3-" + "c" * 40),
            ]
        )
        st.save(
            ci.VALIDATION,
            dict(target="1.2.3", sha256=ci.checksum(Path("frontend.lock"))),
        )
        for trigger in ("push", "schedule"):
            os.environ["GITHUB_EVENT_NAME"] = trigger
            self.assertEqual(self.plan(), [])
        os.environ.update(GITHUB_EVENT_NAME="workflow_dispatch", VERSION="1.2.3")
        with self.assertRaisesRegex(ValueError, "Waiting"):
            self.plan()
        self.releases.append(release)
        self.assertEqual(self.plan(), ["1.2.3"])
        os.environ.update(GITHUB_EVENT_NAME="schedule", VERSION="")
        self.assertEqual(self.plan(), ["1.2.3"])

    def test_managed_files_conflicts_and_removal(self):
        old = toolkit.files(st.HERE)
        new = old.copy()
        new["starter.py"] = b"new parent"
        new["toolkit.txt"] = old["toolkit.txt"].replace(
            b"PRIVATE.md\n", b"extension.py\n"
        )
        new.pop("PRIVATE.md")
        new["extension.py"] = b"new module"
        toolkit.apply(self.root, old)
        Path("work.patch").write_bytes(b"private")

        def fetch(repo, ref, dest, *, parents=None):
            self.assertIsNone(parents)
            dest.mkdir()
            toolkit.apply(dest, old if ref == "old" else new)

        with patch.object(toolkit.layers, "fetch", fetch):

            def changes():
                return toolkit.changes(
                    self.root,
                    dict(repo="a/b", revision="old"),
                    dict(repo="a/b", revision="new"),
                )

            edits = changes()
            Path("starter.py").write_text("my override")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                changes()
            toolkit.apply(self.root, edits)
            self.assertEqual(toolkit.files(self.root), new)
            self.assertFalse(Path("PRIVATE.md").exists())
            self.assertEqual(Path("work.patch").read_bytes(), b"private")
