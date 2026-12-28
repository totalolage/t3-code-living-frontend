import io
import os
import shutil
import toolkit
import subprocess
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

import author
import release
import layers
import starter as st
from author import git


def commit(repo):
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fixture")
    return git(repo, "rev-parse", "HEAD")


def git_config(home):
    """Fixtures are copied and removed at once, which background maintenance would race."""
    file = home / "gitconfig"
    file.write_text("[maintenance]\n\tauto = false\n")
    return str(file)


class Layers(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                HOME=str(self.home),
                GIT_CONFIG_GLOBAL=git_config(self.home),
                GIT_AUTHOR_NAME="Fixture",
                GIT_AUTHOR_EMAIL="f@example.invalid",
                GIT_COMMITTER_NAME="Test",
                GIT_COMMITTER_EMAIL="f@example.invalid",
            )
        )
        self.stock = self.home / "stock"
        self.root = self.home / "root"
        self.personal = self.home / "personal"
        self.work = self.home / "work"
        self.remote = self.home / "work.git"
        for repo in [self.stock, self.root]:
            repo.mkdir()
            git(repo, "init", "-b", "main")
        (self.stock / "stock").write_text("stock\n")
        pin = commit(self.stock)
        git(self.stock, "tag", "v" + st.FIRST)
        self.enterContext(patch.multiple(st, UPSTREAM=self.stock.as_uri(), PIN=pin))
        (self.root / "frontend").mkdir()
        (self.root / "frontend/fork.ts").write_text("integration")
        (self.root / "frontend.yaml").write_text("extends: null\npatches: []\n")
        (self.root / "frontend.lock").write_text("[]")
        self.addition(self.root / "integration.patch", "stock", "integration")
        toolkit.apply(self.root, toolkit.files(st.HERE))
        for name in ("t3-frontend", "LICENSE", ".gitignore", ".gitattributes"):
            shutil.copy2(st.HERE / name, self.root / name)
        callers = st.HERE / "callers"
        shutil.copytree(
            callers if callers.exists() else st.HERE / ".github/workflows",
            self.root / "callers",
        )
        commit(self.root)

        self.fetch = layers.fetch

        def local(repo, ref, dest, *, parents=None):
            if parents and repo.lower() in parents:
                return self.fetch(repo, ref, dest, parents=parents)
            source = {"fixture/root": self.root, "fixture/personal": self.personal}[
                repo
            ]
            git(self.home, "clone", "-q", "--no-checkout", str(source), str(dest))
            git(dest, "checkout", "-q", "--detach", ref)
            return git(dest, "rev-parse", "HEAD")

        self.enterContext(patch.object(layers, "fetch", local))
        author.init(self.personal, "fixture/root")
        self.addition(self.personal / "patches/local.patch", "personal", "one")
        commit(self.personal)
        author.init(self.work, "fixture/personal")
        git(self.home, "clone", "--bare", str(self.work), str(self.remote))
        git(self.work, "remote", "add", "origin", str(self.remote))

    def addition(self, patchfile, name, value):
        (self.stock / name).write_text(value + "\n")
        git(self.stock, "add", name)
        patchfile.write_bytes(
            subprocess.check_output(
                ["git", "diff", "--cached", "--binary"], cwd=self.stock
            )
        )
        git(self.stock, "reset", "--hard", "HEAD")

    def test_isolated_capture_push_and_parent_refresh(self):
        app = author.materialize(self.work)
        self.assertEqual((app.repo / "personal").read_text(), "one\n")
        (app.repo / "extension").write_text("work\n")
        with self.assertRaisesRegex(ValueError, "Stage new"):
            author.capture(self.work, app.root)
        git(app.repo, "add", "extension")
        author.publish(self.work, app.root, "Add work layer")
        self.assertEqual(
            git(self.remote, "rev-parse", "main"), git(self.work, "rev-parse", "HEAD")
        )
        data = (self.work / "patches/local.patch").read_text()
        self.assertIn("extension", data)
        self.assertNotIn("personal", data)
        self.addition(self.personal / "patches/local.patch", "personal", "two")
        commit(self.personal)
        old = author.materialize(self.work)
        self.assertEqual((old.repo / "personal").read_text(), "one\n")
        self.assertTrue(layers.refresh(self.work))
        with self.assertRaisesRegex(ValueError, "Layer changed"):
            author.capture(self.work, old.root)
        new = author.materialize(self.work)
        self.assertEqual((new.repo / "personal").read_text(), "two\n")
        self.assertEqual((new.repo / "extension").read_text(), "work\n")
        self.assertEqual(new.git("rev-list", "--count", st.PIN + "..HEAD"), "3")
        self.assertFalse(layers.refresh(self.work))

    def test_capture_only_last_patch(self):
        manifest = self.work / "frontend.yaml"
        manifest.write_text(manifest.read_text() + "  - last.patch\n")
        first = self.work / "patches/local.patch"
        self.addition(first, "early", "first")
        original = first.read_bytes()
        last = self.work / "last.patch"
        last.touch()
        commit(self.work)
        git(self.remote, "fetch", str(self.work), "main:main")
        app = author.materialize(self.work)
        (app.repo / "later").write_text("last\n")
        git(app.repo, "add", "later")
        author.publish(self.work, app.root, "Add last patch")
        self.assertEqual(first.read_bytes(), original)
        self.assertNotIn(b"early", last.read_bytes())
        self.assertIn(b"later", last.read_bytes())
        last.write_bytes(b"Subject: existing patch\n\n" + last.read_bytes())
        app = author.materialize(self.work)
        self.assertEqual(author.capture(self.work, app.root), (last, last.read_bytes()))
        (app.repo / "later").write_text("changed\n")
        _, data = author.capture(self.work, app.root)
        self.assertIn(b"+changed", data)
        self.assertNotIn(b"early", data)

    def test_pin_only_published_parent_with_local_patch_edits(self):
        with self.assertRaisesRegex(ValueError, "no parent"):
            release.pin(self.root)
        local = self.work / "patches/local.patch"
        local.write_text("pending")
        managed = self.personal / "workflow.ts"
        managed.write_text("updated")
        revision = commit(self.personal)
        before = layers.lock(self.work)
        assets = [
            dict(name=name, state="uploaded", size=1)
            for name in ("frontend.json", "frontend.tar.gz")
        ]
        row = dict(
            tag_name="frontend-v1.2.3-" + revision, draft=False, assets=assets[:1]
        )
        with (
            chdir(self.work),
            patch.object(release.ci, "latest_stable", return_value="1.2.3"),
            patch.object(release.ci, "pages", return_value=[row]),
        ):
            with self.assertRaisesRegex(ValueError, "complete published"):
                release.pin(self.work)
            self.assertEqual(layers.lock(self.work), before)
            row["assets"] = assets
            tool = self.work / "workflow.ts"
            tool.write_text("local change")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                release.pin(self.work)
            self.assertEqual(layers.lock(self.work), before)
            git(self.work, "restore", "workflow.ts")
            release.pin(self.work)
            self.assertEqual(release.ci.validated_target(), "1.2.3")
            self.assertEqual(layers.lock(self.work)[0]["revision"], revision)
            self.assertEqual(tool.read_text(), "updated")
            self.assertEqual(local.read_text(), "pending")
            with self.assertRaisesRegex(ValueError, "validation edits"):
                release.pin(self.work)

    def test_local_pin_and_replay_through_grandparent(self):
        parents = layers.local_parents(
            [f"fixture/root={self.root}", f"Fixture/Personal={self.personal}"]
        )
        git(self.root, "switch", "-c", "local")
        (self.root / "workflow.ts").write_text("new toolkit")
        root = commit(self.root)
        with (
            patch.object(release.ci, "latest_stable", return_value=st.FIRST),
            patch.object(release.ci, "pages", side_effect=AssertionError),
            redirect_stdout(io.StringIO()) as out,
        ):
            with chdir(self.personal):
                release.pin(self.personal, {"fixture/root": self.root})
                direct = commit(self.personal)
            with chdir(self.work):
                release.pin(self.work, parents)
                commit(self.work)
        self.assertIn("not published yet", out.getvalue())
        self.assertEqual((self.work / "workflow.ts").read_text(), "new toolkit")
        self.assertEqual(
            [p["revision"] for p in layers.lock(self.work)], [direct, root]
        )
        self.addition(self.personal / "patches/local.patch", "personal", "later")
        commit(self.personal)
        with (
            chdir(self.work),
            patch.object(
                st.Installation,
                "record_series",
                side_effect=lambda job, tree: dict(tree=tree),
            ),
        ):
            _, tree, _ = release.replay(self.work, None, parents)
            self.assertEqual((tree / "personal").read_text(), "one\n")

    def test_local_grandparent_still_requires_published_direct_parent(self):
        with (
            chdir(self.work),
            patch.object(release.ci, "latest_stable", return_value=st.FIRST),
            patch.object(release.ci, "pages", return_value=[]) as pages,
            self.assertRaisesRegex(st.Refusal, "complete published"),
        ):
            release.pin(self.work, {"fixture/root": self.root})
        pages.assert_called_once_with("repos/fixture/personal/releases?per_page=100")

    def test_local_parent_refusals(self):
        parents = {"fixture/personal": self.personal, "fixture/root": self.root}

        def resolve(**options):
            with layers.chain(self.work, parents=parents | options):
                self.fail("Unexpectedly resolved parent chain")

        with self.assertRaisesRegex(st.Refusal, "Duplicate"):
            layers.local_parents(["fixture/root=one", "Fixture/Root=two"])
        with self.assertRaisesRegex(st.Refusal, "Expected --parent"):
            layers.local_parents(["fixture/root"])
        with self.assertRaisesRegex(st.Refusal, "not in the chain"):
            resolve(**{"fixture/other": self.root})
        with self.assertRaisesRegex(st.Refusal, "Cannot fetch"):
            resolve(**{"fixture/root": self.stock})
        dirty = self.root / "untracked"
        dirty.touch()
        with self.assertRaisesRegex(st.Refusal, "Dirty"):
            resolve()
        dirty.unlink()
        pins = layers.lock(self.work)
        st.save(self.work / "frontend.lock", pins[:1])
        with self.assertRaisesRegex(st.Refusal, "Transitive lock mismatch"):
            resolve()

    def test_dev_empty_layer_advances_only_when_clean(self):
        (self.work / "frontend.yaml").write_text(
            "extends: fixture/personal\npatches: []\n"
        )
        old = commit(self.work)
        checkout = author.materialize(self.work)
        other = self.home / "other"
        git(self.home, "clone", "-q", str(self.work), str(other))
        (other / "readme").write_text("updated")
        new = commit(other)
        git(self.remote, "fetch", str(other), "main:main")
        runner = Mock(wraps=subprocess)
        runner.run = Mock()
        with patch.object(author, "subprocess", runner):
            (checkout.repo / "stock").write_text("local edits")
            with self.assertRaisesRegex(ValueError, "Unpublished"):
                author.dev(self.work, 5733)
            self.assertEqual(git(self.work, "rev-parse", "HEAD"), old)
            runner.run.assert_not_called()
            git(checkout.repo, "restore", "stock")
            git(checkout.repo, "config", "status.showUntrackedFiles", "no")
            new_file = checkout.repo / "feature.ts"
            new_file.write_text("work in progress")
            with self.assertRaisesRegex(ValueError, "Unpublished"):
                author.dev(self.work, 5733)
            self.assertEqual(git(self.work, "rev-parse", "HEAD"), old)
            runner.run.assert_not_called()
            new_file.unlink()
            author.dev(self.work, 5733)
            self.assertEqual(git(self.work, "rev-parse", "HEAD"), new)
            self.assertTrue(runner.run.called)

    def test_toolkit_moves_one_validated_layer_at_a_time(self):
        for project in (self.personal, self.work):
            caller = (project / ".github/workflows/frontend-release.yml").read_text()
            self.assertIn(
                "uses: totalolage/t3-code-living-frontend/.github/workflows/frontend-release.yml@main",
                caller,
            )
            if (self.root / "callers/frontend-pr.yml").exists():
                pr_caller = (project / ".github/workflows/frontend-pr.yml").read_text()
                self.assertIn(
                    "uses: totalolage/t3-code-living-frontend/.github/workflows/frontend-pr.yml@main",
                    pr_caller,
                )
        old = (self.work / "workflow.ts").read_bytes()
        (self.root / "workflow.ts").write_bytes(old + b"// new upstream tool")
        commit(self.root)
        self.assertFalse(toolkit.refresh(self.work))
        self.assertTrue(toolkit.refresh(self.personal))
        self.assertEqual((self.work / "workflow.ts").read_bytes(), old)
        commit(self.personal)
        self.assertTrue(toolkit.refresh(self.work))
        self.assertEqual(
            (self.work / "workflow.ts").read_bytes(), old + b"// new upstream tool"
        )
        self.assertEqual((self.work / "patches/local.patch").read_bytes(), b"")

    def test_conflict_keeps_previous_checkout(self):
        app = author.materialize(self.work)
        (app.repo / "personal").write_text("override\n")
        author.publish(self.work, app.root, "Override text")
        self.addition(self.personal / "patches/local.patch", "personal", "two")
        commit(self.personal)
        layers.refresh(self.work)
        with self.assertRaisesRegex(ValueError, "Layer conflict"):
            author.materialize(self.work)
        self.assertEqual((app.repo / "personal").read_text(), "override\n")

    def test_inconsistent_lineage_and_unsafe_paths(self):
        pins = layers.lock(self.work)
        st.save(self.work / "frontend.lock", pins + pins)
        with self.assertRaisesRegex(ValueError, "Cyclic"):
            author.materialize(self.work)
        st.save(self.work / "frontend.lock", pins[:1])
        with self.assertRaisesRegex(ValueError, "Transitive"):
            author.materialize(self.work)
        (self.work / "frontend.yaml").write_text(
            "extends: fixture/root\npatches:\n  - ../escape.patch\n"
        )
        with self.assertRaises(ValueError):
            layers.manifest(self.work)
