import http.client
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import ci_release as ci
import distribution
import starter as st
import transaction as tx
from test_distribution import DistributionFixture

FETCH = distribution.fetch


class Transaction(DistributionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, FRONTEND_INSTALL_BY="runner"))
        self.install.config["path"] = str(self.out)
        st.save(self.root / "config.json", self.install.config)
        self.fetch.side_effect = self.exact
        self.tag = ci.tag(self.target)
        self.path = tx.receipt_path(self.root, "job")

    def exact(self, url, limit, path):
        if "/releases/tags/" in url:
            self.assertEqual(url.split("/tags/")[1], ci.tag(self.target))
            st.save(path, dict(tag_name=ci.tag(self.target)))
        else:
            self.response(url, limit, path)

    def call(self, name="job", code=3, timeout=0, tag=None):
        data, exit_code = tx.install(self.root, tag or self.tag, name, timeout)
        self.assertEqual(exit_code, code, data)
        return data

    def before(self, healthy=False):
        self.fetch.side_effect = self.response
        ci.REV = "c" * 40
        self.package(self.target)
        self.install.local("publish")
        if healthy:
            self.run_steps("healthy", self.target)
        ci.REV = "a" * 40
        self.package(self.target)
        self.fetch.side_effect = self.exact
        return self.install.live_marker()["generation"]

    def report(self, action):
        return self.run_steps(action, self.target)

    def test_direct_older_tag_does_not_consume_newer_pin(self):
        ci.REV = "c" * 40
        self.package(self.target)
        self.fetch.side_effect = self.response
        self.report("prepare")
        pin = next(self.root.glob("prepared-*"))
        newer = st.read(pin)
        ci.REV = "a" * 40
        self.package(self.target)
        self.fetch.side_effect = self.exact
        data = self.call()
        self.assertEqual(
            data,
            dict(
                request="job",
                release=self.repo + "/" + self.tag,
                by="runner",
                before=None,
                candidate=data["now"],
                restore=None,
                now=data["now"],
                outcome="unconfirmed",
                replaced=False,
            ),
        )
        self.assertEqual(st.read(pin), newer)
        record = st.read(self.root / (data["now"] + ".json"))
        self.assertEqual((record["commit"], record["by"]), (ci.REV, "runner"))
        self.assertEqual(self.call(code=1, tag="other")["outcome"], "refused")
        with patch.dict(os.environ, FRONTEND_INSTALL_BY="other"):
            self.assertEqual(self.call(code=1)["outcome"], "refused")
        self.assertEqual(data, st.read(self.path))
        self.fetch.side_effect = AssertionError("already published")
        self.report("healthy")
        self.assertEqual(st.read(self.path)["outcome"], "live")
        self.report("failed")
        self.assertEqual(self.call(code=0)["outcome"], "live")
        observer = self.call("observer", 0)
        self.assertIsNone(observer["candidate"])
        self.assertEqual(observer["now"], data["now"])

    def test_encoding_missing_and_unreadable_receipts_and_live(self):
        name = "A_9-z./%é~"
        path = tx.receipt_path(self.root, name)
        self.assertEqual(path.name, "%41_9-z%2E%2F%25%C3%A9%7E.json")
        self.assertIsNone(tx.load(path))
        self.assertFalse(path.parent.exists())
        original = self.call(name)
        self.assertEqual(tx.load(path), original)
        path.write_text("{")
        self.call(name, 4)
        self.assertEqual(path.read_text(), "{")
        st.save(path, original)
        marker = self.install.live / "frontend.json"
        previous = marker.read_bytes()
        marker.write_text("{}")
        self.call(name, 4)
        self.assertEqual(st.read(path), original)
        marker.write_bytes(previous)
        self.report("healthy")
        self.assertEqual(self.call(name, 0)["now"], original["now"])

    def test_network_is_retryable_and_manifest_errors_need_correction(self):
        for error in (
            TimeoutError(),
            urllib.error.URLError("offline"),
            urllib.error.HTTPError("", 503, "", {}, None),
            urllib.error.HTTPError("", 429, "", {}, None),
            distribution.TransportError("failed"),
        ):
            self.fetch.side_effect = error
            self.assertEqual(self.call(code=5)["outcome"], "running")
        self.fetch.side_effect = self.exact
        manifest = self.out / "frontend.json"
        st.save(manifest, st.read(manifest) | dict(repo="different/project"))
        self.assertEqual(self.call(code=1)["outcome"], "refused")
        self.package(self.target)
        self.fetch.reset_mock()
        self.call(code=1)
        self.fetch.assert_not_called()
        self.call("corrected")

    def test_download_cut_off_early_can_resume(self):
        def cut(url, limit, path):
            self.exact(url, limit, path)
            if path.name != "frontend.tar.gz":
                return
            data = path.read_bytes()
            head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(data)}\r\n\r\n".encode()
            sock = Mock(makefile=lambda *_: io.BytesIO(head + data[:20]))
            response = http.client.HTTPResponse(sock)
            response.begin()
            response.url = url
            with patch("urllib.request.urlopen", return_value=response):
                FETCH(url, limit, path)

        self.fetch.side_effect = cut
        self.assertEqual(self.call(code=5)["outcome"], "running")
        self.fetch.side_effect = self.exact
        self.call()

    def test_wrong_tag_and_prerelease_require_correction(self):
        for n, change in enumerate(
            (
                dict(prerelease=True),
                dict(tag_name="different"),
            )
        ):

            def bad(url, limit, path):
                st.save(path, dict(tag_name=self.tag) | change)

            self.fetch.side_effect = bad
            self.assertEqual(self.call(str(n), 1)["outcome"], "refused")
        self.assertFalse(self.install.live.exists())

    def test_release_not_ready_can_resume(self):
        for change in (
            dict(assets=[]),
            dict(
                assets=[
                    dict(name="frontend.json"),
                    dict(name="frontend.tar.gz", state="new"),
                ]
            ),
            dict(draft=True),
        ):

            def incomplete(url, limit, path):
                st.save(path, dict(tag_name=self.tag) | change)

            self.fetch.side_effect = incomplete
            self.assertEqual(self.call(code=5)["outcome"], "running")
        self.fetch.side_effect = self.exact
        self.call()

    def test_tag_and_asset_404_can_resume(self):
        for missing in ("releases.json", "frontend.json", "frontend.tar.gz"):

            def unavailable(url, limit, path):
                if path.name == missing:
                    raise urllib.error.HTTPError(url, 404, "", {}, None)
                self.exact(url, limit, path)

            self.fetch.side_effect = unavailable
            self.assertEqual(self.call(code=5)["outcome"], "running")
        self.fetch.side_effect = self.exact
        self.call()

    def test_rate_limit_can_resume_but_bad_credentials_require_correction(self):
        self.fetch.side_effect = urllib.error.HTTPError(
            "", 403, "", {"X-RateLimit-Remaining": "0"}, None
        )
        self.assertEqual(self.call(code=5)["outcome"], "running")
        for code in (401, 403):
            self.fetch.side_effect = urllib.error.HTTPError("", code, "", {}, None)
            self.assertEqual(self.call(str(code), 1)["outcome"], "refused")
        self.private()
        (self.out / "gh").write_text("#!/bin/sh\nexit 4\n")
        self.assertEqual(self.call("login", 1)["outcome"], "refused")

    def test_failed_load_only_proves_damage_after_comparison(self):
        self.before()
        receipt = self.call()
        req = dict(
            id=str(uuid.uuid4()),
            action="failed",
            verifyOnly=True,
            host=self.host,
            generation=receipt["now"],
            target=self.target,
        )
        with self.assertRaises(st.Refusal):
            self.install.step(
                "failed", req | dict(generation=receipt["before"]), os.getpid()
            )
        self.install.step("failed", req, os.getpid())
        self.assertEqual(st.read(self.path), receipt)
        self.assertFalse((self.root / ("healthy-" + receipt["now"])).exists())
        (self.install.live / "assets/app.js").unlink()
        self.install.step("failed", req, os.getpid())
        self.assertTrue(st.read(self.path)["restore"])
        self.call(code=6)

    def test_interrupted_progress_does_not_change_live_digest(self):
        self.before()
        data = self.call()
        self.interrupt("progress")
        self.report("healthy")
        self.assertEqual(self.call(code=0)["now"], data["now"])

    def test_interrupted_observer_checks_content_before_old_health(self):
        self.fetch.side_effect = self.response
        self.install.local("publish")
        self.report("healthy")
        self.interrupt("running")
        (self.install.live / "assets/app.js").unlink()
        self.fetch.side_effect = self.exact
        self.assertTrue(self.call()["candidate"])

    def test_damaged_candidate_cannot_inherit_legacy_health(self):
        receipt = self.call()
        st.save(self.root / ("healthy-" + receipt["now"]), self.install.live_marker())
        (self.install.live / "assets/app.js").unlink()
        self.assertEqual(self.call(), receipt)
        with self.assertRaises(st.Refusal):
            self.report("healthy")
        self.assertNotEqual(st.read(self.path)["outcome"], "live")

    def test_malformed_receipts_are_isolated(self):
        self.before(healthy=True)
        self.call()
        for name, body in (("bad", "{"), ("foreign", "{}"), ("wrong", "[]")):
            path = tx.receipt_path(self.root, name)
            path.write_text(body)
            self.call(name, 4)
            self.assertEqual(path.read_text(), body)
        self.report("healthy")
        self.call(code=0)
        st.main(self.root, "rollback")
        self.call(code=7)

    def test_locks_and_health_during_wait(self):
        def waiting(seconds):
            snapshot = st.read(self.path)
            other = subprocess.run(
                [
                    sys.executable,
                    st.HERE / "t3-frontend",
                    "install",
                    "--wait",
                    self.root,
                    "--release",
                    self.tag,
                    "--request",
                    "job",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(other.returncode, 5, other.stderr)
            self.assertEqual(json.loads(other.stdout), snapshot)
            busy = self.call("second", 5)
            self.assertEqual(busy["outcome"], "busy")
            for action, args in (
                ("publish", ()),
                ("rollback", ()),
                ("step", ("activate",)),
            ):
                with self.assertRaisesRegex(st.Refusal, "progress"):
                    st.main(self.root, action, *args)
            self.fetch.side_effect = self.response
            (self.out / "explicit").unlink()
            for action in ("probe", "healthy"):
                result = self.command(action)
                self.assertEqual(result.returncode, 0, result.stderr)
                if action == "probe":
                    self.assertTrue(json.loads(result.stdout)["ok"])
            self.assertEqual(st.read(self.path)["outcome"], "live")

        self.private()
        with patch.object(tx, "time", wraps=tx.time) as clock:
            clock.sleep.side_effect = waiting
            self.call(code=0, timeout=120)
        self.assertIsNone(self.call("second", 0)["candidate"])

    def test_failure_during_wait_records_intent_without_exchanging(self):
        self.before()

        def waiting(seconds):
            with self.install.transaction() as acquired:
                self.assertFalse(acquired)
            result = self.command("failed")
            self.assertEqual(result.returncode, 0, result.stderr)
            intent = st.read(self.path)
            self.assertTrue(intent["restore"])
            self.assertEqual(
                self.install.live_marker()["generation"], intent["candidate"]
            )
            st.save(
                self.root / ("healthy-" + intent["candidate"]),
                self.install.live_marker(),
            )

        with patch.object(tx, "time", wraps=tx.time) as clock:
            clock.sleep.side_effect = waiting
            self.assertEqual(self.call(code=6, timeout=120)["outcome"], "restored")

    def test_stale_failure_reports_are_inconclusive(self):
        self.before()
        data = self.call()
        request = dict(
            id=str(uuid.uuid4()),
            action="failed",
            target=self.target,
            generation=data["now"],
            host=self.host,
        )
        for changes in (
            dict(generation=data["before"]),
            dict(host="wrong"),
            dict(target="2.0.0"),
        ):
            with self.assertRaises(st.Refusal):
                self.install.step("failed", request | changes, os.getpid())
        with self.assertRaises(st.Refusal):
            self.install.step("failed", request, os.getpid() + 1)
        self.assertEqual(data, st.read(self.path))

    def test_runtime_disappears_at_publication_guard(self):
        self.before()
        with patch.object(st.Installation, "refresh_hook", self.runtime.unlink):
            intent = self.call(code=5)
        self.assertEqual(intent["before"], self.install.live_marker()["generation"])
        self.assertTrue(intent["candidate"])
        self.version(self.target)
        self.assertEqual(self.call()["now"], intent["candidate"])

    def test_unwritable_receipt_never_loses_the_original(self):
        with patch.object(tx, "save", side_effect=OSError):
            self.call(code=4)
        self.assertIsNone(tx.load(self.path))
        data = self.call()
        with patch.object(tx, "save", side_effect=OSError):
            self.call(code=4)
        self.assertEqual(st.read(self.path), data)

    def test_observer_does_not_restore_even_if_its_predecessor_was_healthy(self):
        self.before(healthy=True)
        self.fetch.side_effect = self.response
        self.install.local("publish")
        data = self.call()
        self.assertIsNone(data["candidate"])
        self.report("failed")
        self.assertEqual(self.call(code=4)["outcome"], "broken")
        self.assertEqual(self.install.live_marker()["generation"], data["before"])

    def test_same_release_with_damaged_files_is_published_again(self):
        self.fetch.side_effect = self.response
        self.install.local("publish")
        self.report("healthy")
        (self.install.live / "assets/app.js").write_text("damaged")
        self.fetch.side_effect = self.exact
        data = self.call()
        self.assertTrue(data["candidate"])
        self.assertNotEqual(data["candidate"], data["before"])

    def test_new_writer_repairs_bookkeeping_from_a_dead_installer(self):
        self.before(healthy=True)
        self.private()
        intent = self.interrupt("exchange")
        self.assertEqual(intent["before"], intent["now"])
        st.save(
            self.root / ("healthy-" + intent["candidate"]), self.install.live_marker()
        )
        st.main(self.root, "rollback")
        result = self.call(code=7)
        self.assertTrue(result["replaced"])
        self.assertEqual(result["outcome"], "live")
        self.assertEqual(result["now"], self.install.live_marker()["generation"])

    def test_silence_runtime_change_and_legacy_success(self):
        self.runtime.unlink()
        self.call(code=5)
        self.version(self.target)
        data = self.call()
        self.runtime.unlink()
        self.assertEqual(self.call(), data)
        self.version(self.target)
        st.save(self.root / ("healthy-" + data["now"]), self.install.live_marker())
        self.fetch.side_effect = AssertionError("no second download")
        self.assertEqual(self.call(code=0)["outcome"], "live")

    def test_broken_without_predecessor_and_observation_never_restores(self):
        self.call()
        self.call("observer")
        self.report("failed")
        with self.assertRaises(st.Refusal):
            self.report("healthy")
        for name in ("job", "observer"):
            result = self.call(name, 4)
            self.assertEqual(result["outcome"], "broken")
            self.assertIsNone(result["restore"])

    def test_only_completed_guarded_mismatch_is_evidence(self):
        self.before()
        data = self.call()
        with (
            patch.object(st, "digest", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.report("healthy")
        self.assertEqual(st.read(self.path), data)
        (self.install.live / "assets/app.js").write_text("different")
        with self.assertRaisesRegex(st.Refusal, "Live files changed"):
            self.report("healthy")
        intent = st.read(self.path)
        self.assertTrue(intent["restore"])
        self.assertEqual(intent["now"], data["candidate"])
        self.assertEqual(self.call(code=6)["now"], intent["restore"])

    def test_restore_exact_unconfirmed_backup_and_keep_both(self):
        before = self.before()
        data = self.call()
        backup = self.root / ("swap-" + data["candidate"])
        newer = self.root / "swap-other"
        shutil.copytree(backup, newer)
        old = st.read(newer / "frontend.json")
        st.save(newer / "frontend.json", old | dict(generation="other"))
        st.save(self.root / "other.json", dict(published=st.digest(newer)))
        (self.root / "healthy-other").touch()
        self.report("failed")
        intent = st.read(self.path)
        self.assertEqual(intent["outcome"], "running")
        self.assertEqual(self.install.live_marker()["generation"], data["candidate"])
        with self.assertRaises(st.Refusal):
            self.report("healthy")
        result = self.call(code=6)
        self.assertEqual(result["now"], intent["restore"])
        self.assertEqual(result["before"], before)
        self.assertNotEqual(result["now"], before)
        self.assertEqual(st.read(backup / "frontend.json")["generation"], before)
        self.assertEqual(
            st.read(self.root / ("swap-" + result["now"]) / "frontend.json")[
                "generation"
            ],
            data["candidate"],
        )
        self.assertNotIn("by", st.read(self.root / (result["now"] + ".json")))
        self.assertFalse((self.root / ("healthy-" + before)).exists())
        self.assertFalse((self.root / ("healthy-" + result["now"])).exists())
        self.assertEqual(result, self.call(code=6))

    def test_damaged_predecessor_never_uses_another_backup(self):
        self.before(healthy=True)
        data = self.call()
        self.report("failed")
        backup = self.root / ("swap-" + data["candidate"])
        shutil.copytree(backup, self.root / "swap-other")
        (backup / "index.html").write_text("damaged")
        self.assertEqual(self.call(code=4)["outcome"], "broken")
        self.assertEqual(self.install.live_marker()["generation"], data["candidate"])

    def test_missing_predecessor_and_changed_restore_are_broken(self):
        self.before()
        data = self.call()
        self.report("failed")
        shutil.rmtree(self.root / ("swap-" + data["candidate"]))
        self.assertEqual(self.call(code=4)["outcome"], "broken")

    def test_copy_corruption_is_detected_before_restore(self):
        self.before()
        self.call()
        self.report("failed")
        stage = st.Installation.stage

        def corrupt(*args):
            new = stage(*args)
            (new / "assets/app.js").write_text("corrupted copy")
            return new

        with patch.object(st.Installation, "stage", corrupt):
            self.assertEqual(self.call(code=4)["outcome"], "broken")

    def test_legacy_replacement_even_back_to_before_is_sticky(self):
        self.before()

        def waiting(seconds):
            self.report("failed")
            intent = st.read(self.path)
            st.exchange(self.install.live, self.root / ("swap-" + intent["candidate"]))

        with patch.object(tx, "time", wraps=tx.time) as clock:
            clock.sleep.side_effect = waiting
            result = self.call(code=7, timeout=120)
        self.assertEqual(result["before"], result["now"])
        self.assertTrue(result["replaced"])
        self.assertEqual(result["outcome"], "running")
        self.assertEqual(self.call(code=7), result)

    def test_later_manual_rollback_reconciles_every_observer(self):
        self.before(healthy=True)
        self.call()
        self.report("healthy")
        self.call("observer", 0)
        st.main(self.root, "rollback")
        for name in ("job", "observer"):
            data = st.read(tx.receipt_path(self.root, name))
            self.assertTrue(data["replaced"])
            self.assertEqual(data["now"], self.install.live_marker()["generation"])
            self.assertEqual(data["outcome"], "live")
            self.assertEqual(self.call(name, 7), data)

    def private(self):
        gh = self.fake_gh()
        (self.out / "explicit").touch()
        os.environ["GH_TOKEN"] = "override"
        self.install.config["private_gh"] = str(gh)
        st.save(self.root / "config.json", self.install.config)
        st.save(self.out / "exact", st.read(self.out / "listing")[0])

    def command(self, action):
        req = dict(
            id=str(uuid.uuid4()),
            generation=self.install.live_marker()["generation"],
            action=action,
            host=self.host,
            target=self.target,
        )
        return subprocess.run(
            [
                sys.executable,
                st.HERE / "starter.py",
                self.root,
                "step",
                action,
                json.dumps(req),
                str(os.getpid()),
            ],
            capture_output=True,
            text=True,
        )

    def test_named_cli_is_checkout_independent_and_private(self):
        self.private()
        work = self.root.parent / "unrelated"
        work.mkdir()
        (work / "local-edit").write_text("unchanged")
        args = [
            sys.executable,
            st.HERE / "t3-frontend",
            "install",
            "--wait",
            self.root,
            "--release",
            self.tag,
            "--request",
            "job",
        ]

        def cli(argv):
            return subprocess.run(argv, cwd=work, capture_output=True, text=True)

        self.assertEqual(cli(args[:-2]).returncode, 2)
        (self.out / "fail").touch()
        failed = cli(args)
        self.assertEqual(failed.returncode, 5, failed.stderr)
        self.assertEqual(json.loads(failed.stdout)["outcome"], "running")
        self.assertNotIn("private", failed.stderr + failed.stdout)
        (self.out / "fail").unlink()
        live = self.call()
        self.report("healthy")
        result = cli(args)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["now"], live["now"])
        self.assertEqual(list(work.iterdir()), [work / "local-edit"])
        self.assertEqual((work / "local-edit").read_text(), "unchanged")
        self.assertNotIn("override", result.stdout + result.stderr)

    def test_wait_budget_starts_after_download_and_reads_are_atomic(self):
        now = 0
        observations = []

        def slow(*args):
            nonlocal now
            now += 300
            self.exact(*args)

        def sleep(seconds):
            nonlocal now
            observations.append(seconds)
            now += seconds

        self.fetch.side_effect = slow
        finished = threading.Event()
        reads = []

        def read_continuously():
            while not finished.is_set():
                try:
                    data = tx.load(self.path)
                    if data:
                        reads.append(data["outcome"])
                except Exception as error:
                    reads.append(error)
                    break

        reader = threading.Thread(target=read_continuously)
        reader.start()
        try:
            with patch.object(tx, "time") as clock:
                clock.monotonic.side_effect = lambda: now
                clock.sleep.side_effect = sleep
                self.call(timeout=120)
        finally:
            finished.set()
            reader.join()
        self.assertEqual(sum(observations), 120)
        self.assertIn("running", reads)
        self.assertLessEqual(set(reads), {"running", "unconfirmed"})

    def test_workflow_upgrade_accepts_only_previous_generated_file(self):
        folder = self.root / "workflows"
        self.install.workflow(folder)
        file = folder / "frontend-v1.ts"
        script = file.read_text()
        self.assertIn('failed: ["failed"]', script)
        file.write_text(script.replace('  failed: ["failed"],\n', ""))
        self.install.workflow(folder)
        self.assertEqual(file.read_text(), script)
        file.write_text("custom")
        with self.assertRaises(st.Refusal):
            self.install.workflow(folder)

    def interrupt(self, boundary, name="job"):
        result = subprocess.run(
            [sys.executable, "-c", INTERRUPT, self.root, self.tag, name, boundary],
            cwd=st.HERE,
            text=True,
            capture_output=True,
        )
        self.assertEqual(
            result.returncode, -signal.SIGKILL, (boundary, result.stdout, result.stderr)
        )
        self.assertFalse(list(self.root.glob("swap-*/" + st.HOOK)))
        return tx.load(tx.receipt_path(self.root, name))

    def test_resume_every_publication_boundary(self):
        before = self.before()
        self.private()
        self.install.save_hook(dict(host=self.host, path="fixture"))
        self.assertIsNone(self.interrupt("no receipt"))
        self.assertIsNone(self.interrupt("download")["candidate"])
        intent = self.interrupt("stage")
        for point in ("metadata", "hook removed", "exchange"):
            self.assertEqual(self.interrupt(point), intent)
        self.assertEqual(self.install.live_marker()["generation"], intent["candidate"])
        self.assertFalse((self.install.live / st.HOOK).exists())
        (self.out / "fail").touch()
        self.version(self.target)
        observed = self.interrupt("wait")
        self.assertEqual(observed["now"], intent["candidate"])
        self.assertTrue((self.install.live / st.HOOK).is_file())
        self.assertEqual(self.call()["before"], before)
        self.assertEqual(self.interrupt("healthy marker")["outcome"], "unconfirmed")
        final = self.interrupt("reply")
        self.assertEqual(final["outcome"], "live")
        self.assertEqual(self.call(code=0), final)

    def test_resume_first_rename(self):
        self.private()
        intent = self.interrupt("rename")
        (self.out / "fail").touch()
        self.assertIsNone(intent["before"])
        self.assertEqual(self.call()["now"], intent["candidate"])

    def test_resume_every_restore_boundary(self):
        self.before()
        self.private()
        self.install.save_hook(dict(host=self.host, path="fixture"))
        self.call()
        intent = self.interrupt("failure")
        self.assertTrue(intent["restore"])
        for point in ("stage", "metadata", "hook removed", "exchange"):
            self.assertEqual(self.interrupt(point), intent)
        self.assertFalse((self.install.live / st.HOOK).exists())
        self.assertEqual(self.install.live_marker()["generation"], intent["restore"])
        final = self.interrupt("reply")
        self.assertTrue((self.install.live / st.HOOK).is_file())
        self.assertEqual(self.call(code=6), final)

    def test_changed_content_after_interrupted_restore_is_broken(self):
        self.before()
        self.private()
        self.call()
        self.report("failed")
        self.interrupt("exchange")
        (self.install.live / "assets/app.js").write_text("damaged")
        self.assertEqual(self.call(code=4)["outcome"], "broken")


INTERRUPT = """
import os, signal, sys, uuid
from pathlib import Path
import distribution, starter as st, transaction as tx

root, tag, name, point = sys.argv[1:]
root = Path(root)
def kill():
    os.kill(os.getpid(), signal.SIGKILL)

def intercept(obj, attr, after=False, when=lambda *args: True):
    original = getattr(obj, attr)
    def call(*args, **kwargs):
        if not after and when(*args):
            kill()
        result = original(*args, **kwargs)
        if after and when(*args):
            kill()
        return result
    setattr(obj, attr, call)

if point == "no receipt":
    intercept(tx, "save")
elif point == "running":
    intercept(tx, "save", True, lambda path, data: data.get("outcome") == "running")
elif point == "progress":
    import json
    app = st.Installation(root)
    req = dict(id=str(uuid.uuid4()), action="activate", host=app.host(), target="1.0.0",
               generation=app.live_marker()["generation"])
    intercept(Path, "replace", when=lambda src, dest: dest.name == "frontend-progress.json")
    st.main(root, "step", "resolve", json.dumps(req), str(os.getppid()))
elif point == "download":
    intercept(distribution, "fetch_asset")
elif point == "stage":
    intercept(st.shutil, "copytree", True, lambda src, dest, *args: Path(dest).name.startswith("swap-"))
elif point == "metadata":
    intercept(st, "save", True, lambda path, data: path.parent == root and path.suffix == ".json")
elif point in ("hook removed", "exchange"):
    intercept(st, "exchange", point == "exchange")
elif point == "rename":
    intercept(Path, "rename", True, lambda src, dest: dest == root / "live")
elif point == "wait":
    intercept(tx.time, "sleep")
elif point in ("healthy marker", "failure"):
    app = st.Installation(root)
    action = "failed" if point == "failure" else "healthy"
    if action == "healthy":
        intercept(st, "save", True, lambda path, data: path.name.startswith("healthy-"))
    else:
        intercept(tx, "save", True, lambda path, data: data.get("restore"))
    req = dict(id=str(uuid.uuid4()), action=action, host=app.host(), target="1.0.0",
               generation=app.live_marker()["generation"])
    with app.command_lock():
        app.step(action, req, os.getppid())
elif point == "reply":
    intercept(tx, "install", True)
print(tx.install(root, tag, name, 120 if point == "wait" else 0))
"""
