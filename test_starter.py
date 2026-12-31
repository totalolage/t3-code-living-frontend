"""Use real Git, file hashing and the platform's atomic directory exchange with a tiny local release fixture."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

import starter as st


class UpdateReplay(unittest.TestCase):
    def test_only_exact_conflict_inputs_can_be_resolved(self):
        import update_replay

        rows = update_replay.CONFLICTS.splitlines()
        for changed in (
            rows[:-1],
            [*rows, rows[0]],
            [rows[0].replace("100644", "100755"), *rows[1:]],
            [rows[0].replace(rows[0].split()[1], "0" * 40), *rows[1:]],
        ):
            install = Mock()
            install.git.return_value = "\n".join(changed)
            self.assertFalse(
                update_replay.resolve_reviewed_conflicts(install, Path("."))
            )
            install.git.assert_called_once_with("ls-files", "--unmerged", cwd=Path("."))

    def test_018_requires_the_reviewed_connection_label(self):
        import update_replay as replay

        install = Mock()
        install.git.return_value = replay.CONFLICTS_018.replace(
            next(row.split()[1] for row in replay.CONFLICTS_018.splitlines()
                 if row.endswith(replay.CONNECTIONS)), "0" * 40
        )
        self.assertFalse(replay.resolve_reviewed_conflicts(install, Path(".")))
        install.git.assert_called_once_with("ls-files", "--unmerged", cwd=Path("."))

        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            for path in replay.EXPECTED_BLOBS_018:
                target = tree / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("missing the expected content")

            def git(*args, cwd):
                if args[0] == "ls-files":
                    return replay.CONFLICTS_018
                if args[0] == "hash-object":
                    if args[1] == replay.CONNECTIONS:
                        return "0" * 40
                    return replay.EXPECTED_BLOBS_018[args[1]]

            install.git.side_effect = git
            self.assertFalse(replay.resolve_reviewed_conflicts(install, tree))
            self.assertEqual(install.git.call_args.args[:3], ("checkout", "-m", "--"))

    def test_partial_hook_edit_stays_unmerged_and_restores_markers(self):
        import update_replay

        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            for path in update_replay.REWRITERS:
                target = tree / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("missing the expected content")
            install = Mock()
            install.git.side_effect = [update_replay.CONFLICTS, "", "0" * 40, ""]
            self.assertFalse(update_replay.resolve_reviewed_conflicts(install, tree))
            self.assertEqual(
                [call.args[0] for call in install.git.call_args_list],
                ["ls-files", "checkout", "hash-object", "checkout"],
            )
            self.assertEqual(
                install.git.call_args_list[3].args[:3], ("checkout", "-m", "--")
            )

    def test_replay_uses_reviewed_resolver_and_preserves_later_conflicts(self):
        import update_replay

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            st.save(root / "config.json", {"home": tmp, "path": "", "git": "git"})
            install = st.Installation(root)
            job = dict(key="k", base="b", old="o", tip="t")
            err = subprocess.CalledProcessError(1, "git")
            install.git = Mock(side_effect=["", err])
            install.record_series = Mock(return_value={"commit": "resolved"})
            with patch.object(
                update_replay, "resolve_reviewed_conflicts", return_value=True
            ) as resolver:
                self.assertEqual(install.replay(job), {"commit": "resolved"})
            resolver.assert_called_once()
            install.record_series.assert_called_once()

            install.git = Mock(side_effect=["", err, "apps/web/src/child.ts"])
            with (
                patch.object(
                    update_replay, "resolve_reviewed_conflicts", side_effect=err
                ),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                install.replay(job)
            self.assertEqual(len(list(root.glob("conflict-work-*"))), 1)


class Exchange(unittest.TestCase):
    def test_swaps_directories_atomically(self):
        with tempfile.TemporaryDirectory() as temp:
            left, right = Path(temp, "live"), Path(temp, "swap")
            for path, text in ((left, "old"), (right, "new")):
                path.mkdir()
                (path / "index.html").write_text(text)
            st.exchange(left, right)
            self.assertEqual((left / "index.html").read_text(), "new")
            self.assertEqual((right / "index.html").read_text(), "old")

    def test_missing_side_fails_without_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            live = Path(temp, "live")
            live.mkdir()
            (live / "index.html").write_text("old")
            with self.assertRaises(OSError):
                st.exchange(live, Path(temp, "missing"))
            self.assertEqual((live / "index.html").read_text(), "old")


class Updates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.host = str(uuid.uuid4())
        self.repo = self.root / "source"
        self.repo.mkdir()
        (self.root / "userdata").mkdir()
        (self.root / "userdata/environment-id").write_text(self.host)
        self.version("1.0.0")
        vp = self.root / "vp"
        vp.write_text("""#!/bin/sh
set -eu
test "$1" = i
mkdir -p node_modules/.bin
cat >node_modules/.bin/vp <<'LOCAL'
#!/bin/sh
set -eu
test "$(command -v vp)" = "$0"
if [ "$1" = run ]; then
  test "$2" = check
  touch node_modules/checked
elif [ "$1" = build ]; then
  test -f ../../node_modules/checked
  mkdir -p dist/assets
  echo '<head><script src="/assets/main.js"></script></head>' >dist/index.html
  echo '"frontend-version:'"$APP_VERSION"'"' >dist/assets/main.js
else
  exit 1
fi
LOCAL
chmod +x node_modules/.bin/vp
""")
        vp.chmod(0o700)
        st.save(
            self.root / "config.json",
            {
                "host": self.host,
                "git": shutil.which("git"),
                "path": os.environ["PATH"],
                "home": str(self.root),
                "vp": str(vp),
            },
        )
        self.app = st.Installation(self.root)
        self.app.env.update(HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
        self.git = self.app.git
        self.git("init", "-b", "custom")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.repo / ".gitignore").write_text("dist/\nnode_modules/\n")
        self.write("bootstrap.ts", "stock")
        base = self.commit("base")
        self.git("tag", "v1.0.0")
        self.git("switch", "-c", "upstream")
        self.write("release", "next")
        self.commit("next")
        self.git("tag", "v1.0.1")
        self.write("bootstrap.ts", "conflicting")
        self.commit("conflict")
        self.git("tag", "v1.0.2")
        self.git("switch", "custom")
        for file, text in {
            "bootstrap.ts": "beforeMain()",
            "lib/bootError.ts": "bridge && import.meta.env.PROD",
            "main.tsx": "<FrontendHealth",
            "components/desktopUpdate.logic.ts": "await prepare(",
            "components/sidebar/useUpdateEverything.ts": "await prepare(",
            "fork.ts": "getUpdateState()",
            "forkRun.ts": "workflowRun(",
        }.items():
            self.write(file, text)
        self.tip = self.commit("customize")
        st.save(
            self.root / "baseline.json",
            {"tip": self.tip, "base": base, "branch": "custom"},
        )
        upstream = patch.object(st, "UPSTREAM", self.repo.as_uri())
        upstream.start()
        self.addCleanup(upstream.stop)
        self.app.local("publish")

    def version(self, value):
        st.save(
            self.root / "userdata/server-runtime.json",
            {"pid": os.getpid(), "serverVersion": value},
        )

    def write(self, path, content):
        dest = self.repo / "apps/web/src" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)

    def commit(self, name):
        self.git("add", ".")
        self.git("commit", "-m", name)
        return self.git("rev-parse", "HEAD")

    def req(self, action="prepare", target="1.0.1"):
        return {
            "id": str(uuid.uuid4()),
            "host": self.host,
            "action": action,
            "target": target,
            "generation": self.app.live_marker()["generation"],
        }

    def steps(self, req, phases=st.STEPS):
        for phase in phases:
            receipt = self.app.step(phase, req, os.getpid())
        return receipt

    def test_prepared_reuse_host_race_and_replay(self):
        old = self.app.live_marker()
        before = (self.app.live / "index.html").stat().st_mtime_ns
        receipt = self.steps(self.req())
        self.assertEqual(self.app.live_marker(), old)
        self.version("1.0.1")
        activate = self.req("activate")
        duplicate = self.req("activate")
        with patch.object(self.app, "replay", side_effect=AssertionError):
            self.assertEqual(receipt["digest"], self.steps(activate)["digest"])
            self.steps(duplicate)
        self.version("1.0.2")
        with self.assertRaisesRegex(ValueError, "Wrong desktop"):
            self.steps(activate, ["activate"])
        self.assertEqual(self.app.live_marker(), old)
        self.version("1.0.1")
        result = self.steps(activate, ["activate"])
        for request in [activate, duplicate]:
            self.assertEqual(result, self.steps(request, ["activate"]))
        self.assertGreater((self.app.live / "index.html").stat().st_mtime_ns, before)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)
        self.steps(self.req("healthy"), ["healthy"])
        self.assertEqual(self.app.snapshot()["tip"], receipt["commit"])
        self.assertNotEqual(self.app.snapshot()["branch"], "custom")
        with self.assertRaisesRegex(ValueError, "compatible"):
            self.app.local("rollback")

    def test_resumed_build_requires_checkout_cli(self):
        req = self.req()
        self.steps(req, ["resolve", "rebase", "check"])
        key = st.read(self.root / ("run-" + req["id"]))["key"]
        tree = Path(st.read(self.root / ("job-" + key))["tree"])
        (tree / "node_modules/.bin/vp").unlink()
        with self.assertRaisesRegex(ValueError, "node_modules/.bin/vp"):
            self.steps(req, ["build"])

    def test_interrupt_and_corruption(self):
        req = self.req()
        self.steps(req, ["resolve", "rebase", "rebase", "check"])
        original = self.app.build_step

        def crash(*args):
            original(*args)
            raise InterruptedError()

        with (
            patch.object(self.app, "build_step", crash),
            self.assertRaises(InterruptedError),
        ):
            self.steps(req, ["build"])
        receipt = self.steps(req, ["build", "verify"])
        job = st.read(
            self.root / ("job-" + st.read(self.root / ("run-" + req["id"]))["key"])
        )
        (Path(job["tree"]) / "apps/web/dist/assets/main.js").write_text("broken")
        with self.assertRaises(ValueError):
            self.steps(req, ["verify"])
        self.assertEqual(self.steps(self.req())["digest"], receipt["digest"])
        self.version("1.0.1")
        old = self.app.live_marker()
        with (
            patch.object(st, "exchange", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.app.local("publish")
        self.assertEqual(old, self.app.live_marker())
        self.app.local("publish")
        self.assertEqual(self.app.live_marker()["target"], "1.0.1")

    def test_healthy_rollback_and_stale_request(self):
        self.steps(self.req("healthy", "1.0.0"), ["healthy"])
        stale = self.req()
        old = self.app.live_marker()
        self.write("custom", "edit")
        self.commit("edit")
        self.app.local("publish")
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.steps(stale)
        self.app.local("rollback")
        self.assertEqual(old["key"], self.app.live_marker()["key"])
        self.assertNotEqual(old["generation"], self.app.live_marker()["generation"])

    def record(self):
        generation = self.app.live_marker()["generation"]
        return st.read(self.root / (generation + ".json"))

    def test_owner_is_recorded_only_for_the_installation_it_names(self):
        self.enterContext(patch.object(st.Installation, "find_hook", return_value=None))
        owner = "run-0123"
        self.assertNotIn("by", self.record())
        with patch.dict(os.environ, FRONTEND_INSTALL_BY=owner):
            st.main(self.root, "publish")
        self.assertEqual(self.record()["by"], owner)
        for path in self.app.live.rglob("*"):
            if path.is_file():
                self.assertNotIn(owner.encode(), path.read_bytes())
        self.steps(self.req("healthy", "1.0.0"), ["healthy"])
        with patch.dict(os.environ, FRONTEND_INSTALL_BY=""):
            st.main(self.root, "publish")
        self.assertNotIn("by", self.record())
        with patch.dict(os.environ, FRONTEND_INSTALL_BY="run-9"):
            st.main(self.root, "rollback")
        self.assertTrue(self.record()["rollback"])
        self.assertNotIn("by", self.record())

    def test_invalid_owner_publishes_nothing(self):
        before = self.app.live_marker()
        for owner in ("a" * 65, "a b", "a/b", "a\n", "é"):
            with (
                self.subTest(owner=owner),
                patch.dict(os.environ, FRONTEND_INSTALL_BY=owner),
                self.assertRaisesRegex(ValueError, "FRONTEND_INSTALL_BY") as caught,
            ):
                st.main(self.root, "publish")
            self.assertNotIn(repr(owner), str(caught.exception))
        self.assertEqual(self.app.live_marker(), before)

    def fake_t3(self, rows, code=0):
        path = self.root / "bin/t3"
        path.parent.mkdir(exist_ok=True)
        (self.root / "rows.json").write_text(json.dumps(rows))
        path.write_text(
            f'#!/bin/sh\necho "$@" >{self.root}/t3-args\necho private >&2\n'
            f"cat {self.root}/rows.json\nexit {code}\n"
        )
        path.chmod(0o700)
        self.app.config["path"] = str(path.parent) + os.pathsep + os.environ["PATH"]

    def hook(self, token):
        path = "/api/hooks/wf-frontend-v1.update/" + token
        return {"workflow": "frontend-v1", "name": "update", "path": path}

    def test_publication_saves_one_private_hook_outside_the_digest(self):
        saved = self.app.live / st.HOOK
        other = {"workflow": "other", "name": "update", "path": "/api/hooks/x/y"}
        self.fake_t3([other, self.hook("first")])
        self.steps(self.req("healthy", "1.0.0"), ["healthy"])
        self.write("custom", "edit")
        self.commit("edit")
        log = self.root / "output"

        def run(action):
            with log.open("a") as out, redirect_stdout(out), redirect_stderr(out):
                self.app.publish_with_hook(action)

        run("publish")
        self.assertNotIn("first", log.read_text())
        self.assertEqual(
            st.read(saved), {"host": self.host, "path": self.hook("first")["path"]}
        )
        self.assertEqual(saved.stat().st_mode & 0o077, 0)
        self.assertEqual(
            (self.root / "t3-args").read_text().split(),
            ["workflow", "hooks", "--base-dir", str(self.root), "--json"],
        )
        self.assertEqual(list(self.root.glob("swap-*/" + st.HOOK)), [])
        self.steps(self.req("healthy", "1.0.0"), ["healthy"])

        # A failed lookup keeps the working hook and still publishes.
        self.fake_t3([self.hook("second")], code=1)
        before = self.app.live_marker()["generation"]
        run("rollback")
        self.assertNotEqual(before, self.app.live_marker()["generation"])
        self.assertEqual(st.read(saved)["path"], self.hook("first")["path"])
        self.assertEqual(list(self.root.glob("swap-*/" + st.HOOK)), [])
        self.assertIn("t3 exited with status 1", log.read_text())
        self.assertNotIn("second", log.read_text())

    def test_interrupted_exchange_leaves_no_hook_in_backups(self):
        live, new = self.app.live, self.root / "swap-new"
        new.mkdir()
        self.app.save_hook({"host": self.host, "path": self.hook("one")["path"]})
        hooks = lambda: sorted(self.root.rglob(st.HOOK))
        kept = sorted([self.root / st.HOOK, live / st.HOOK])

        def during(left, right):
            self.assertEqual(hooks(), [self.root / st.HOOK])
            raise InterruptedError

        with patch.object(st, "exchange", during):
            with self.assertRaises(InterruptedError):
                self.app.swap(new)
        self.assertEqual(hooks(), kept)

        # A process killed around the exchange leaves live without it. The next command heals it.
        (live / st.HOOK).unlink()
        st.main(self.root, "branch")
        self.assertEqual(hooks(), kept)
        self.assertEqual((live / st.HOOK).stat().st_mode & 0o077, 0)

        # A completed exchange stays successful even if the hook cannot be placed.
        with patch.object(
            self.app, "write_private", side_effect=PermissionError(13, "Denied")
        ):
            with redirect_stderr(None):
                self.app.swap(new)
        self.assertEqual(hooks(), [self.root / st.HOOK])

    def test_bad_asset_paths_stay_out_of_the_reason(self):
        site = self.root / "site"
        site.mkdir()
        (site / "index.html").write_text(
            '<script src="/Volumes/PrivateTeam/local.js"></script>'
        )
        with self.assertRaises(ValueError) as caught:
            st.validate(site, "1.0.0")
        self.assertEqual(st.failure_reason(caught.exception), "Unexpected asset path")

    def test_other_frontend_workflow_hooks_travel_with_the_update_hook(self):
        extra = {
            "workflow": "frontend-extra",
            "name": "send",
            "path": "/api/hooks/wf-frontend-extra.send/one",
        }
        bad = [
            {**extra, "workflow": "other", "path": "/api/hooks/wf-other.send/two"},
            {**extra, "name": "else"},
            {**extra, "name": "more", "path": "/api/hooks/wf-frontend-extra.more/a/b"},
            {**extra, "name": "none", "path": None},
            {**extra, "name": "a/b", "path": "/api/hooks/wf-frontend-extra.a/b/one"},
            {**extra, "name": None, "path": "/api/hooks/wf-frontend-extra.None/one"},
            None,
        ]
        self.fake_t3([self.hook("good"), extra, *bad])
        self.assertEqual(
            self.app.find_hook(),
            {
                "host": self.host,
                "path": self.hook("good")["path"],
                "hooks": {"frontend-extra/send": extra["path"]},
            },
        )

    def test_unusable_hooks_are_refused(self):
        good = self.hook("good")
        for rows in (
            [],
            [good, good],
            [{**good, "path": good["path"] + "/more"}],
            [{**good, "path": None}],
        ):
            self.fake_t3(rows)
            with self.assertRaisesRegex(ValueError, "no usable"):
                self.app.find_hook()
        self.fake_t3([good])
        (self.root / "userdata/environment-id").write_text(str(uuid.uuid4()))
        with self.assertRaisesRegex(ValueError, "Wrong workflow host"):
            self.app.find_hook()

    def test_failed_preparation_reports_a_safe_reason(self):
        progress = self.app.live / "frontend-progress.json"
        req = self.req()
        self.write("bootstrap.ts", "dirty")
        command = [sys.executable, str(st.HERE / "starter.py"), str(self.root), "step"]
        run = lambda phase, body: (
            subprocess.run(
                [*command, phase, json.dumps(body), str(os.getpid())],
                stdout=subprocess.PIPE,
            ).returncode
        )
        self.assertNotEqual(run("resolve", req), 0)
        self.assertEqual(
            st.read(progress),
            {
                "phase": "failed",
                "step": "resolve",
                "id": req["id"],
                "reason": "Commit your edits before preparing",
            },
        )
        progress.unlink()
        self.assertNotEqual(run("resolve", {**req, "generation": "stale"}), 0)
        self.assertFalse(progress.exists())

    def test_failed_download_reports_the_distribution_reason(self):
        gh = self.root / "gh"
        gh.write_text("#!/bin/sh\necho '[]'\n")
        gh.chmod(0o700)
        config = st.read(self.root / "config.json")
        st.save(
            self.root / "config.json",
            {**config, "distribution": "example/frontend", "private_gh": str(gh)},
        )
        for target, reason in (
            ("1.0.1", "No published frontend for 1.0.1 in example/frontend"),
            (
                "1.0.1-nightly.20261216.1",
                "Custom frontend releases require a stable version",
            ),
        ):
            req = self.req(target=target)
            starter = [sys.executable, str(st.HERE / "starter.py"), str(self.root)]
            result = subprocess.run(
                [*starter, "step", "resolve", json.dumps(req), str(os.getpid())],
                stdout=subprocess.DEVNULL,
            )
            self.assertNotEqual(result.returncode, 0)
            progress = st.read(self.app.live / "frontend-progress.json")
            self.assertEqual((progress["id"], progress["reason"]), (req["id"], reason))

    def test_failure_reasons_leave_out_private_details(self):
        for error, reason in (
            (st.Refusal("Archive checksum mismatch"), "Archive checksum mismatch"),
            (ValueError("/Volumes/private/x is not in y"), "Unexpected ValueError."),
            (
                subprocess.CalledProcessError(2, ["/private/bin/git", "secret"]),
                "git exited with status 2.",
            ),
            (
                OSError(28, "No space left on device", "/private/x"),
                "No space left on device.",
            ),
            (URLError("https://private.invalid"), "The network is unavailable."),
            (
                json.JSONDecodeError("secret", "secret", 0),
                "Unexpected JSONDecodeError.",
            ),
            (KeyError("secret"), "Unexpected KeyError."),
        ):
            self.assertEqual(st.failure_reason(error), reason)

    def test_dirty_source_conflict_missing_and_moved_tag(self):
        old = st.digest(self.app.live)
        with self.assertRaises(subprocess.CalledProcessError):
            self.steps(self.req(target="1.0.2"))
        self.assertTrue(
            any(
                self.git("diff", "--name-only", "--diff-filter=U", cwd=p)
                for p in self.root.glob("work-*")
            )
        )
        with self.assertRaises(subprocess.CalledProcessError):
            self.steps(self.req(target="1.0.3"))
        self.git("tag", "-f", "v1.0.0", "upstream")
        with self.assertRaisesRegex(ValueError, "Moved"):
            self.steps(self.req(target="1.0.0"))
        self.write("custom", "unsaved")
        with self.assertRaisesRegex(ValueError, "Commit"):
            self.steps(self.req())
        self.assertEqual(old, st.digest(self.app.live))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)

    def test_approval_and_rebase_ref_isolation(self):
        self.git("config", "rebase.updateRefs", "true")
        self.git("branch", "approved", self.tip)
        self.steps(self.req())
        self.assertEqual(self.git("rev-parse", "approved"), self.tip)
        req = self.req(target="1.0.2")
        with self.assertRaises(subprocess.CalledProcessError):
            self.steps(req)
        tree = next(
            p
            for p in self.root.glob("work-*")
            if (self.root / ("conflict-" + p.name)).exists()
        )
        with self.assertRaises(ValueError):
            self.app.accept_resolution(tree)
        (tree / "apps/web/src/bootstrap.ts").write_text("conflicting;beforeMain()")
        self.git("add", "apps/web/src/bootstrap.ts", cwd=tree)
        self.git("-c", "core.editor=true", "rebase", "--continue", cwd=tree)
        self.app.accept_resolution(tree)
        self.assertEqual(
            self.steps(req)["commit"], self.git("rev-parse", "HEAD", cwd=tree)
        )
        self.assertEqual(self.git("rev-parse", "approved"), self.tip)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)

    def test_strict_request(self):
        for request in [
            self.req(target="../branch"),
            dict(self.req(), cmd="no"),
            dict(self.req(), host="other"),
        ]:
            with self.assertRaises(ValueError):
                self.steps(request)
        self.assertEqual(
            st.release("0.1.16-nightly.20261201.3"), "0.1.16-nightly.20261201.3"
        )

    def test_source_probe_checks_without_building_or_mutating(self):
        old_live = st.digest(self.app.live)
        before_worktrees = list(self.root.glob("work-*"))
        ready = self.app.step("probe", self.req("probe", "1.0.1"), os.getpid())
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["mode"], "source")
        self.assertEqual(list(self.root.glob("work-*")), before_worktrees)
        self.assertEqual(st.digest(self.app.live), old_live)

        pending = self.app.step("probe", self.req("probe", "1.0.9"), os.getpid())
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["code"], "release_not_published")

        nightly = self.app.step(
            "probe", self.req("probe", "1.0.1-nightly.20261216.1"), os.getpid()
        )
        self.assertEqual(nightly["status"], "unsupported")
        self.assertEqual(nightly["code"], "nightly_not_supported")

        self.write("custom", "dirty")
        dirty = self.app.step("probe", self.req("probe", "1.0.1"), os.getpid())
        self.assertEqual(dirty["status"], "error")
        self.assertEqual(dirty["step"], "source checkout")

    def test_source_probe_offline_returns_offline_even_after_prior_resolve(self):
        # Resolve 1.0.1 first so refs/frontend/releases/1.0.1 is pinned.
        self.app.resolve("1.0.1")
        with patch.object(st, "UPSTREAM", (self.root / "unreachable.git").as_uri()):
            offline = self.app.step("probe", self.req("probe", "1.0.1"), os.getpid())
        self.assertEqual(offline["status"], "offline")
        self.assertEqual(offline["code"], "network_unavailable")
