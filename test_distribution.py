import os
import shutil
import tarfile
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import ci_release as ci
import distribution as transport
import starter as st


class DistributionFixture:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home / "install"
        self.host = str(uuid.uuid4())
        (home / "userdata").mkdir()
        (home / "userdata/environment-id").write_text(self.host)
        self.runtime = home / "userdata/server-runtime.json"
        self.version("1.0.0")
        self.repo = "owner/project"
        st.main(self.root, "subscribe", home, self.repo)
        self.install = st.Installation(self.root)
        self.out = home / "output"
        self.out.mkdir()
        self.enterContext(
            patch.multiple(ci, OUT=self.out, REPO=self.repo, REV="a" * 40)
        )
        self.dist = home / "dist"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "index.html").write_text(
            '<head><script src="/assets/app.js"></script></head>'
        )
        self.package("1.0.0")
        self.fetch = self.enterContext(
            patch.object(transport, "fetch", side_effect=self.response)
        )

    def version(self, target):
        st.save(self.runtime, dict(pid=os.getpid(), serverVersion=target))

    def package(self, target):
        self.target = target
        (self.dist / "assets/app.js").write_text(f'"frontend-version:{target}"')
        ci.package(self.dist, target, "b" * 40)

    def response(self, url, limit, path):
        if url.startswith("https://api.github.com/"):
            st.save(path, [dict(tag_name=ci.tag(self.target), draft=False)])
        else:
            assert (
                url
                == f"https://github.com/{self.repo}/releases/download/{ci.tag(self.target)}/{path.name}"
            )
            shutil.copyfile(self.out / path.name, path)

    def run_steps(self, action, target):
        req = dict(
            action=action,
            target=target,
            host=self.host,
            id=str(uuid.uuid4()),
            generation=self.install.live_marker()["generation"],
        )
        for phase in st.STEPS if action == "prepare" else [action]:
            result = self.install.step(phase, req, os.getpid())
        return result

    def fake_gh(self):
        gh = self.out / "gh"
        gh.write_text("""#!/usr/bin/python3
import os, sys
from pathlib import Path
out = Path(__file__).parent
assert not {"GITHUB_TOKEN", "GH_DEBUG"} & os.environ.keys()
assert os.getenv("GH_TOKEN") == ("override" if (out / "explicit").exists() else None)
assert sys.argv[1:4] == ["api", "--hostname", "github.com"]
endpoint = sys.argv[4]
with (out / "calls").open("a") as log:
    print(endpoint, file=log)
if (out / "fail").exists():
    print("private diagnostic", file=sys.stderr)
    print("private response")
    sys.exit(1)
if endpoint == "repos/owner/project/releases?per_page=100&page=1":
    assert len(sys.argv) == 5
    name = "listing"
elif endpoint.startswith("repos/owner/project/releases/tags/"):
    name = "exact"
else:
    assert sys.argv[5:] == ["-H", "Accept: application/octet-stream"]
    name = {"repos/owner/project/releases/assets/10": "frontend.json",
            "repos/owner/project/releases/assets/11": "frontend.tar.gz"}[endpoint]
sys.stdout.buffer.write((out / name).read_bytes())
""")
        gh.chmod(0o700)
        self.enterContext(
            patch.dict(
                os.environ,
                PATH=str(self.out),
                GH_TOKEN="ignored-token",
                GITHUB_TOKEN="ignored-token",
                GH_DEBUG="api",
            )
        )
        st.save(
            self.out / "listing",
            [
                dict(
                    tag_name=ci.tag(self.target),
                    draft=False,
                    assets=[
                        dict(name="frontend.json", id=10),
                        dict(name="frontend.tar.gz", id=11),
                    ],
                )
            ],
        )
        return gh


class Distribution(DistributionFixture, unittest.TestCase):
    def test_fresh_prepare_repairs_cache_and_replaces_pin(self):
        target = self.target
        self.run_steps("prepare", target)
        entry = next(self.root.glob("release-*/apps/web/dist/assets/app.js"))
        entry.write_text("corrupt")
        self.run_steps("prepare", target)
        self.assertIn("frontend-version:", entry.read_text())
        ci.REV = "c" * 40
        self.package(target)
        receipt = self.run_steps("prepare", target)
        self.assertEqual(receipt["commit"], ci.REV)
        self.fetch.side_effect = AssertionError("offline")
        self.install.local("publish")
        marker = self.install.live_marker()
        self.assertEqual(
            st.read(self.root / (marker["generation"] + ".json"))["commit"], ci.REV
        )

    def test_requested_install_refuses_different_prepared_release(self):
        self.run_steps("prepare", self.target)
        self.install.expected_key = transport.release_key(
            self.repo, self.target, "c" * 40
        )
        with self.assertRaisesRegex(ValueError, "requested commit"):
            self.install.local("publish")
        self.assertFalse(self.install.live.exists())

    def test_prepare_offline_activate_confirm_and_repeat(self):
        self.install.local("publish")
        old = self.run_steps("healthy", "1.0.0")
        self.package("1.0.1")
        receipt = self.run_steps("prepare", "1.0.1")
        self.assertEqual(self.install.live_marker(), old)
        self.assertEqual(receipt["digest"], st.digest(self.dist))
        self.version("1.0.1")
        self.fetch.side_effect = AssertionError("Activation must work offline")
        self.install.local("publish")
        new = self.run_steps("healthy", "1.0.1")
        self.assertNotEqual(new, old)
        self.assertFalse((self.root / "baseline.json").exists())
        self.fetch.side_effect = self.response
        self.install.local("publish")
        self.assertEqual(self.install.live_marker(), new)

    def test_wrong_owner_bad_checksum_missing_release_preserve_live(self):
        self.install.local("publish")
        old = self.install.live_marker()
        with self.assertRaisesRegex(ValueError, "No published"):
            self.run_steps("prepare", "1.0.1")
        self.package("1.0.1")
        (self.out / "frontend.tar.gz").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.run_steps("prepare", "1.0.1")
        manifest = self.out / "frontend.json"
        st.save(manifest, st.read(manifest) | dict(repo="other/project"))
        with self.assertRaisesRegex(ValueError, "manifest"):
            self.run_steps("prepare", "1.0.1")
        self.assertEqual(old, self.install.live_marker())

    def test_prepare_picks_the_newest_build_in_any_listing_order(self):
        older, newer = "c" * 40, "d" * 40
        for rev in (older, newer):
            ci.REV = rev
            self.package(self.target)
            (self.out / f"{rev}.json").write_bytes((self.out / "frontend.json").read_bytes())
            (self.out / f"{rev}.tar.gz").write_bytes(
                (self.out / "frontend.tar.gz").read_bytes()
            )
        tags = {rev: f"frontend-v{self.target}-{rev}" for rev in (older, newer)}

        def response(url, limit, path):
            if url.startswith("https://api.github.com/"):
                st.save(
                    path,
                    [
                        dict(tag_name=tags[older], draft=False, created_at="2030-01-02"),
                        dict(tag_name=tags[newer], draft=True, created_at="2030-01-03"),
                        dict(tag_name=tags[newer], draft=False, created_at="2030-01-03"),
                        dict(tag_name=tags[older], draft=False, created_at="2030-01-01"),
                    ],
                )
                return
            rev = next(r for r, tag in tags.items() if f"/{tag}/" in url)
            suffix = ".json" if path.name == "frontend.json" else ".tar.gz"
            shutil.copyfile(self.out / (rev + suffix), path)

        self.fetch.side_effect = response
        self.assertEqual(self.run_steps("prepare", self.target)["commit"], newer)

    def test_unsafe_archive(self):
        path = self.out / "bad.tar.gz"
        for i, name in enumerate(["../x", "/tmp/x", "frontend.json", "link"]):
            with tarfile.open(path, "w:gz") as tar:
                info = tarfile.TarInfo(name)
                if name == "link":
                    info.type = tarfile.SYMTYPE
                    info.linkname = "elsewhere"
                tar.addfile(info)
            with self.assertRaises(ValueError):
                transport.unpack(path, self.out / str(i))

    def test_private_subscribe_and_offline_activation(self):
        gh = self.fake_gh()
        self.root = self.root.parent / "private-install"
        st.main(self.root, "subscribe", self.root.parent, self.repo, "--private")
        self.install = st.Installation(self.root)
        self.assertNotIn("ignored-token", (self.root / "config.json").read_text())
        self.assertNotIn("GH_TOKEN", self.install.env)
        receipt = self.run_steps("prepare", self.target)
        self.assertEqual(receipt["digest"], st.digest(self.dist))
        gh.unlink()
        self.install.local("publish")
        self.assertEqual(self.install.live_marker()["target"], self.target)
        self.fetch.assert_not_called()

    def test_explicit_private_install_uses_token_only_for_download(self):
        self.fake_gh()
        (self.out / "explicit").touch()
        os.environ["GH_TOKEN"] = "override"
        self.root = self.root.parent / "private-install"
        st.main(self.root, "subscribe", self.root.parent, self.repo, "--private")
        os.environ["FRONTEND_INSTALL_KEY"] = transport.release_key(
            self.repo, self.target, ci.REV
        )
        st.main(self.root, "publish")
        marker = st.read(self.root / "live/frontend.json")
        self.assertEqual(marker["key"], os.environ["FRONTEND_INSTALL_KEY"])
        self.assertNotIn("override", (self.root / "config.json").read_text())

    def test_private_failures_and_return_to_public(self):
        self.fake_gh()
        st.main(self.root, "releases", self.repo, "--private")
        self.install = st.Installation(self.root)
        (self.out / "fail").touch()
        with self.assertRaisesRegex(ValueError, "GitHub CLI download failed") as err:
            self.run_steps("prepare", self.target)
        self.assertNotIn("private", str(err.exception))
        (self.out / "fail").unlink()
        (self.out / "frontend.tar.gz").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.run_steps("prepare", self.target)
        (self.out / "frontend.json").write_bytes(b"x" * 16385)
        with self.assertRaisesRegex(ValueError, "size limit"):
            self.run_steps("prepare", self.target)
        listing = self.out / "listing"
        rows = st.read(listing)
        rows[0]["assets"][0]["id"] = "../other"
        st.save(listing, rows)
        with self.assertRaisesRegex(ValueError, "invalid release asset"):
            self.run_steps("prepare", self.target)
        self.fetch.assert_not_called()
        self.package(self.target)
        st.main(self.root, "releases", self.repo)
        self.install = st.Installation(self.root)
        self.assertNotIn("private_gh", self.install.config)
        self.install.local("publish")
        self.fetch.assert_called()

    def test_invalid_options_and_missing_gh_preserve_config(self):
        with patch.dict(os.environ, PATH=str(self.out)):
            with self.assertRaisesRegex(ValueError, "Install GitHub CLI"):
                st.main(self.root, "releases", self.repo, "--private")
            with self.assertRaises(ValueError):
                st.main(self.root, "releases", self.repo, "--privat")
        self.assertEqual(st.read(self.root / "config.json"), self.install.config)

    def probe(self, target):
        req = dict(
            action="probe",
            target=target,
            host=self.host,
            id=str(uuid.uuid4()),
            generation=self.install.live_marker()["generation"],
        )
        return self.install.step("probe", req, os.getpid())

    def test_probe_gating_lifecycle_no_release_parent_only_then_child_ready(self):
        self.install.local("publish")
        old_live = self.install.live_marker()
        # 1. Desktop downloaded 1.0.1 while child repo only has 1.0.0.
        pending = self.probe("1.0.1")
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["ok"], False)
        self.assertEqual(pending["code"], "release_not_published")
        self.assertEqual(pending["distribution"], self.repo)
        self.assertEqual(self.install.live_marker(), old_live)
        self.assertEqual(list(self.root.glob("prepared-*")), [])
        self.assertEqual(list(self.root.glob("release-*")), [next(self.root.glob("release-*"))])

        # 2. Parent-only manifest published under child tag must fail verification.
        self.package("1.0.1")
        manifest = self.out / "frontend.json"
        st.save(manifest, st.read(manifest) | dict(repo="owner/parent-ui"))
        parent_only = self.probe("1.0.1")
        self.assertEqual(parent_only["status"], "error")
        self.assertEqual(parent_only["ok"], False)
        self.assertEqual(parent_only["code"], "manifest_repo_mismatch")
        self.assertEqual(parent_only["step"], "manifest repository")

        # 3. Matching verified child release appears (probe never downloads tarball).
        self.package("1.0.1")
        urls = []
        orig = self.response

        def spy(url, limit, path):
            urls.append(url)
            orig(url, limit, path)

        self.fetch.side_effect = spy
        ready = self.probe("1.0.1")
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["ok"], True)
        self.assertEqual(ready["distribution"], self.repo)
        self.assertEqual(ready["target"], "1.0.1")
        self.assertEqual(ready["revision"], ci.REV)
        self.assertEqual(ready["recipe"], st.RECIPE)
        self.assertFalse(any(u.endswith("frontend.tar.gz") for u in urls))
        self.assertEqual(self.install.live_marker(), old_live)
        self.assertEqual(list(self.root.glob("prepared-*")), [])

    def test_probe_rejects_nightly_prerelease_offline_and_incomplete_assets(self):
        self.install.local("publish")
        # Nightly target is never selected.
        nightly = self.probe("1.0.1-nightly.20261216.1")
        self.assertEqual(nightly["status"], "unsupported")
        self.assertEqual(nightly["code"], "nightly_not_supported")
        with self.assertRaisesRegex(ValueError, "stable"):
            self.run_steps("prepare", "1.0.1-nightly.20261216.1")

        # Prerelease GitHub release is ignored.
        self.package("1.0.1")
        self.fetch.side_effect = lambda url, limit, path: st.save(
            path,
            [
                dict(
                    tag_name=ci.tag("1.0.1"),
                    draft=False,
                    prerelease=True,
                    assets=[
                        dict(name="frontend.json", state="uploaded", size=100),
                        dict(name="frontend.tar.gz", state="uploaded", size=100),
                    ],
                )
            ],
        )
        self.assertEqual(self.probe("1.0.1")["status"], "pending")

        # Incomplete release assets report distinct verification error.
        self.fetch.side_effect = lambda url, limit, path: st.save(
            path,
            [
                dict(
                    tag_name=ci.tag("1.0.1"),
                    draft=False,
                    prerelease=False,
                    assets=[dict(name="frontend.json", state="uploaded", size=100)],
                )
            ],
        )
        incomplete = self.probe("1.0.1")
        self.assertEqual(incomplete["status"], "error")
        self.assertEqual(incomplete["code"], "incomplete_release_assets")
        self.assertEqual(incomplete["step"], "release assets")

        # Offline network error returns distinct offline status.
        self.fetch.side_effect = OSError("network down")
        offline = self.probe("1.0.1")
        self.assertEqual(offline["status"], "offline")
        self.assertEqual(offline["code"], "network_unavailable")

    def test_probe_private_gh_failure_returns_offline_without_leaking_diagnostics(self):
        self.fake_gh()
        st.main(self.root, "releases", self.repo, "--private")
        self.install = st.Installation(self.root)
        (self.out / "fail").touch()
        result = self.probe("1.0.0")
        self.assertEqual(result["status"], "offline")
        self.assertEqual(result["code"], "github_cli_unavailable")
        self.assertNotIn("private", result["detail"].lower())

    def test_probe_treats_rate_limit_403_and_429_as_temporary_offline_with_retry_after(self):
        import io
        import time
        import urllib.error
        from email.message import Message

        self.install.local("publish")
        headers_403 = Message()
        headers_403["X-RateLimit-Remaining"] = "0"
        headers_403["X-RateLimit-Reset"] = str(int(time.time()) + 1200)
        self.fetch.side_effect = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/project/releases",
            403,
            "Forbidden",
            headers_403,
            io.BytesIO(b'{"message":"API rate limit exceeded"}'),
        )
        limited_403 = self.probe("1.0.1")
        self.assertEqual(limited_403["status"], "offline")
        self.assertEqual(limited_403["code"], "rate_limited")
        self.assertGreaterEqual(limited_403["retryAfterMs"], 1_000_000)

        headers_429 = Message()
        headers_429["Retry-After"] = "600"
        self.fetch.side_effect = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/project/releases",
            429,
            "Too Many Requests",
            headers_429,
            io.BytesIO(b""),
        )
        limited_429 = self.probe("1.0.1")
        self.assertEqual(limited_429["status"], "offline")
        self.assertEqual(limited_429["code"], "rate_limited")
        self.assertEqual(limited_429["retryAfterMs"], 600_000)

        # Regular non-rate-limit 403 remains an access error.
        headers_plain = Message()
        headers_plain["X-RateLimit-Remaining"] = "50"
        self.fetch.side_effect = urllib.error.HTTPError(
            "https://api.github.com/repos/owner/project/releases",
            403,
            "Forbidden",
            headers_plain,
            io.BytesIO(b'{"message":"Resource not accessible"}'),
        )
        forbidden = self.probe("1.0.1")
        self.assertEqual(forbidden["status"], "error")
        self.assertEqual(forbidden["code"], "distribution_unavailable")

    def test_latest_skips_incomplete_newer_release_and_picks_complete_older_release(self):
        older, newer = "c" * 40, "d" * 40
        ci.REV = older
        self.package("1.0.1")
        (self.out / f"{older}.json").write_bytes((self.out / "frontend.json").read_bytes())
        (self.out / f"{older}.tar.gz").write_bytes((self.out / "frontend.tar.gz").read_bytes())
        tags = {rev: f"frontend-v1.0.1-{rev}" for rev in (older, newer)}

        def response(url, limit, path):
            if url.startswith("https://api.github.com/"):
                st.save(
                    path,
                    [
                        dict(
                            tag_name=tags[newer],
                            draft=False,
                            prerelease=False,
                            created_at="2030-01-03",
                            assets=[dict(name="frontend.json", state="uploaded", size=128)],
                        ),
                        dict(
                            tag_name=tags[older],
                            draft=False,
                            prerelease=False,
                            created_at="2030-01-02",
                            assets=[
                                dict(name="frontend.json", state="uploaded", size=128),
                                dict(name="frontend.tar.gz", state="uploaded", size=256),
                            ],
                        ),
                    ],
                )
                return
            assert f"/{tags[older]}/" in url
            suffix = ".json" if path.name == "frontend.json" else ".tar.gz"
            shutil.copyfile(self.out / (older + suffix), path)

        self.fetch.side_effect = response
        probed = self.probe("1.0.1")
        self.assertEqual(probed["status"], "ready")
        self.assertEqual(probed["revision"], older)
        prepared = self.run_steps("prepare", "1.0.1")
        self.assertEqual(prepared["commit"], older)
