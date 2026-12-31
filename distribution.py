"""GitHub Releases transport for the local frontend workflow."""

import contextlib
import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from starter import (
    LOCAL_FILES,
    FIRST,
    PIN,
    RECIPE,
    Refusal,
    STEPS,
    digest,
    exchange,
    is_stable,
    read,
    require,
    save,
    validate,
)


class TransportError(Refusal):
    pass


class ReleaseNotPublishedError(Refusal):
    code = "release_not_published"
    step = "release lookup"


class IncompleteReleaseAssetsError(Refusal):
    code = "incomplete_release_assets"
    step = "release assets"


class ManifestVerificationError(Refusal):
    def __init__(self, message, code, step):
        super().__init__(message)
        self.code = code
        self.step = step


def repository(name):
    require(
        re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", name),
        "Invalid repository",
    )
    return name


def release_config(repo, *options):
    require(options in ((), ("--private",)), "Expected OWNER/REPO [--private]")
    config = {"distribution": repository(repo)}
    if options:
        gh = shutil.which("gh")
        require(gh, "Install GitHub CLI and run gh auth login for github.com")
        config["private_gh"] = str(Path(gh).absolute())
    return config


def private_fetch(gh, endpoint, limit, destination, *, binary=False, token=None):
    # Let gh handle login and redirects. Never capture diagnostics or inherit
    # token overrides from the workflow environment.
    env = {
        key: os.environ[key]
        for key in (
            "HOME",
            "XDG_CONFIG_HOME",
            "GH_CONFIG_DIR",
            "DBUS_SESSION_BUS_ADDRESS",
            "XDG_RUNTIME_DIR",
        )
        if key in os.environ
    }
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    if token:
        env["GH_TOKEN"] = token
    args = [gh, "api", "--hostname", "github.com", endpoint]
    if binary:
        args.extend(["-H", "Accept: application/octet-stream"])
    with (
        destination.open("wb") as out,
        subprocess.Popen(
            args,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc,
    ):
        try:
            while True:
                ready, _, _ = select.select([proc.stdout], [], [], 30)
                if not ready:
                    raise TransportError("GitHub CLI download timed out")
                chunk = os.read(proc.stdout.fileno(), min(limit + 1, 128 << 10))
                if not chunk:
                    break
                limit -= len(chunk)
                require(limit >= 0, "Download exceeds size limit")
                out.write(chunk)
            status = proc.wait(timeout=30)
            require(status != 4, "GitHub CLI authentication required")
            if status:
                raise TransportError(
                    "GitHub CLI download failed. Check gh auth status and repository access"
                )
        finally:
            if proc.poll() is None:
                proc.kill()


def fetch(url, limit, destination):
    req = urllib.request.Request(url, headers={"User-Agent": "living-frontend"})
    with urllib.request.urlopen(req, timeout=30) as response:
        require(response.url.startswith("https://"), "Insecure redirect")
        with destination.open("wb") as out:
            while chunk := response.read(1024 * 128):
                limit -= len(chunk)
                require(limit >= 0, "Download exceeds size limit")
                out.write(chunk)
        if response.length:
            raise TransportError("Download ended early")


def release_assets_complete(row, *, private=False):
    if "assets" not in row:
        return not private
    assets = row.get("assets")
    if not isinstance(assets, list):
        return False
    by_name = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if name in ("frontend.json", "frontend.tar.gz"):
            by_name.setdefault(name, []).append(asset)
    for required_name in ("frontend.json", "frontend.tar.gz"):
        matches = by_name.get(required_name, [])
        if len(matches) != 1:
            return False
        asset = matches[0]
        if asset.get("state", "uploaded") != "uploaded":
            return False
        size = asset.get("size", 1)
        if type(size) is not int or size <= 0:
            return False
        if private:
            asset_id = asset.get("id")
            if type(asset_id) is not int or asset_id <= 0:
                return False
    return True


def verify_manifest(m, repo, rev, target):
    if not isinstance(m, dict):
        raise ManifestVerificationError(
            "Incompatible manifest format",
            "invalid_manifest",
            "manifest validation",
        )
    if m.get("repo") != repo:
        raise ManifestVerificationError(
            f"Incompatible manifest repository for {repo}",
            "manifest_repo_mismatch",
            "manifest repository",
        )
    if m.get("target") != target:
        raise ManifestVerificationError(
            f"Incompatible manifest target for {target}",
            "manifest_target_mismatch",
            "manifest target",
        )
    if m.get("revision") != rev:
        raise ManifestVerificationError(
            "Incompatible manifest revision",
            "manifest_revision_mismatch",
            "manifest revision",
        )
    base = m.get("base")
    if (
        not isinstance(base, str)
        or not re.fullmatch("[0-9a-f]{40}", base)
        or (target == FIRST and base != PIN)
    ):
        raise ManifestVerificationError(
            "Incompatible manifest base commit",
            "manifest_base_invalid",
            "manifest base",
        )
    sha256 = m.get("sha256")
    if not isinstance(sha256, str) or not re.fullmatch("[0-9a-f]{64}", sha256):
        raise ManifestVerificationError(
            "Incompatible manifest archive checksum",
            "manifest_checksum_invalid",
            "manifest checksum",
        )
    bundle_digest = m.get("digest")
    if not isinstance(bundle_digest, str) or not re.fullmatch("[0-9a-f]{64}", bundle_digest):
        raise ManifestVerificationError(
            "Incompatible manifest bundle digest",
            "manifest_digest_invalid",
            "manifest digest",
        )
    return m


def release_rows(endpoint, scratch, gh, token):
    listing = scratch / "releases.json"
    if gh:
        private_fetch(gh, endpoint, 16 << 20, listing, token=token)
    else:
        fetch(f"https://api.github.com/{endpoint}", 16 << 20, listing)
    return read(listing)


def published(row, prefix):
    if not isinstance(row, dict) or row.get("draft") or row.get("prerelease"):
        return False
    tag = row.get("tag_name")
    return (
        isinstance(tag, str)
        and tag.startswith(prefix)
        and re.fullmatch("[a-f0-9]{40}", tag[len(prefix) :])
    )


def latest(repo, target, scratch, gh, *, token=None):
    require(is_stable(target), "Custom frontend releases require a stable version")
    # GitHub does not list releases newest first, so compare creation times.
    prefix = f"frontend-v{target}-"
    found = []
    incomplete = []
    for page in range(1, 11):
        endpoint = f"repos/{repo}/releases?per_page=100&page={page}"
        rows = release_rows(endpoint, scratch, gh, token)
        require(isinstance(rows, list), "Invalid release listing")
        for row in rows:
            if published(row, prefix):
                tag = row["tag_name"]
                entry = (str(row.get("created_at") or ""), tag[len(prefix) :], row)
                if release_assets_complete(row, private=bool(gh)):
                    found.append(entry)
                else:
                    incomplete.append(entry)
        if len(rows) < 100:
            break
    if not found:
        if incomplete:
            raise IncompleteReleaseAssetsError(
                f"Missing or invalid release assets for {target} in {repo}"
            )
        raise ReleaseNotPublishedError(f"No published frontend for {target} in {repo}")
    _, rev, row = max(found, key=lambda item: item[0])
    return rev, row


def fetch_asset(repo, tag, release, path, limit, gh, *, token=None):
    if not gh:
        url = f"https://github.com/{repo}/releases/download/{tag}/{path.name}"
        return fetch(url, limit, path)
    ids = [a["id"] for a in release.get("assets", []) if a["name"] == path.name]
    require(
        len(ids) == 1 and type(ids[0]) is int and ids[0] > 0,
        f"Missing or invalid release asset {path.name}",
    )
    endpoint = f"repos/{repo}/releases/assets/{ids[0]}"
    private_fetch(gh, endpoint, limit, path, binary=True, token=token)


def _rate_limit_retry_after_ms(error):
    headers = getattr(error, "headers", None)
    retry_after = headers.get("Retry-After") if headers else None
    if retry_after:
        try:
            seconds = int(str(retry_after).strip())
            if seconds > 0:
                return min(max(seconds * 1000, 60_000), 3_600_000)
        except ValueError:
            pass
    reset = headers.get("X-RateLimit-Reset") if headers else None
    if reset:
        try:
            delta = int(str(reset).strip()) - int(time.time()) + 5
            if delta > 0:
                return min(max(delta * 1000, 60_000), 3_600_000)
        except ValueError:
            pass
    return 15 * 60_000


def _is_rate_limit_http_error(error):
    if error.code == 429:
        return True
    if error.code != 403:
        return False
    headers = getattr(error, "headers", None)
    if headers:
        remaining = headers.get("X-RateLimit-Remaining")
        if remaining is not None and str(remaining).strip() == "0":
            return True
        if headers.get("Retry-After"):
            return True
    try:
        body = error.read(4096) if hasattr(error, "read") else b""
        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="ignore")
        return "rate limit" in str(body).lower()
    except Exception:
        return False


def _classify_probe_exception(
    base_reply,
    error,
    *,
    repo,
    target,
    step,
    http_error_code,
    http_error_detail,
    network_detail,
    gh_detail,
    invalid_code,
    invalid_detail,
):
    if isinstance(error, urllib.error.HTTPError):
        if _is_rate_limit_http_error(error):
            return {
                **base_reply,
                "ok": False,
                "status": "offline",
                "code": "rate_limited",
                "step": step,
                "retryAfterMs": _rate_limit_retry_after_ms(error),
                "detail": f"GitHub API rate limit reached while checking {repo}. Waiting before retrying.",
            }
        if error.code == 408 or error.code >= 500:
            return {
                **base_reply,
                "ok": False,
                "status": "offline",
                "code": "network_unavailable",
                "step": step,
                "detail": network_detail,
            }
        return {
            **base_reply,
            "ok": False,
            "status": "error",
            "code": http_error_code,
            "step": step,
            "detail": http_error_detail(error.code),
        }
    if isinstance(error, (urllib.error.URLError, TimeoutError, OSError)):
        return {
            **base_reply,
            "ok": False,
            "status": "offline",
            "code": "network_unavailable",
            "step": step,
            "detail": network_detail,
        }
    if isinstance(error, ValueError):
        if "GitHub CLI" in str(error):
            return {
                **base_reply,
                "ok": False,
                "status": "offline",
                "code": "github_cli_unavailable",
                "step": step,
                "detail": gh_detail,
            }
        return {
            **base_reply,
            "ok": False,
            "status": "error",
            "code": invalid_code,
            "step": step,
            "detail": invalid_detail,
        }
    raise error


def probe(install, req, guard):
    target = req["target"]
    raw_repo = install.config.get("distribution")
    try:
        repo = repository(raw_repo)
    except (TypeError, ValueError):
        return {
            **req,
            "ok": False,
            "status": "error",
            "code": "invalid_configuration",
            "step": "configuration",
            "mode": "distribution",
            "distribution": None,
            "detail": "Configured frontend distribution repository is invalid.",
        }
    base_reply = {**req, "mode": "distribution", "distribution": repo}
    if not is_stable(target):
        return {
            **base_reply,
            "ok": False,
            "status": "unsupported",
            "code": "nightly_not_supported",
            "step": "release channel",
            "detail": f"Nightly desktop release {target} is not supported on a custom frontend.",
        }
    gh = install.config.get("private_gh")
    with tempfile.TemporaryDirectory() as tmp:
        scratch = Path(tmp)
        try:
            rev, release = latest(repo, target, scratch, gh)
        except ReleaseNotPublishedError:
            return {
                **base_reply,
                "ok": False,
                "status": "pending",
                "code": "release_not_published",
                "step": "release lookup",
                "detail": f"No published stable frontend build for {target} in {repo} yet.",
            }
        except IncompleteReleaseAssetsError:
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "incomplete_release_assets",
                "step": "release assets",
                "detail": f"Published frontend release for {target} in {repo} is missing required assets.",
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            return _classify_probe_exception(
                base_reply,
                error,
                repo=repo,
                target=target,
                step="release lookup",
                http_error_code="distribution_unavailable",
                http_error_detail=lambda code: f"Could not access releases for {repo} (HTTP {code}).",
                network_detail=f"Offline or unable to reach GitHub releases for {repo}.",
                gh_detail=f"Could not read GitHub releases for {repo}. Check network access and gh authentication.",
                invalid_code="invalid_release_listing",
                invalid_detail=f"Could not verify the release listing for {repo}.",
            )
        tag = f"frontend-v{target}-{rev}"
        manifest = scratch / "frontend.json"
        try:
            fetch_asset(repo, tag, release, manifest, 16384, gh)
            m = read(manifest)
            verify_manifest(m, repo, rev, target)
        except ManifestVerificationError as error:
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": error.code,
                "step": error.step,
                "detail": str(error),
            }
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            return _classify_probe_exception(
                base_reply,
                error,
                repo=repo,
                target=target,
                step="manifest download",
                http_error_code="missing_manifest",
                http_error_detail=lambda _code: f"Published release for {target} in {repo} is missing frontend.json.",
                network_detail=f"Offline or unable to download the frontend manifest for {target}.",
                gh_detail=f"Could not download the frontend manifest for {repo}. Check network access and gh authentication.",
                invalid_code="invalid_manifest",
                invalid_detail=f"Could not verify the frontend manifest for {target} in {repo}.",
            )
        guard()
        return {
            **base_reply,
            "ok": True,
            "status": "ready",
            "code": "ready",
            "step": None,
            "revision": rev,
            "base": m["base"],
            "digest": m["digest"],
            "recipe": RECIPE,
            "detail": None,
        }


def unpack(archive, dist):
    dist.mkdir(parents=True)
    total = 0
    seen = set()
    with tarfile.open(archive, "r|gz") as tar:
        for entry in tar:
            name = entry.name
            require(
                name
                and not any(p in ("", ".", "..") for p in name.split("/"))
                and name not in ("frontend.json", *LOCAL_FILES)
                and "\\" not in name
                and name not in seen,
                "Unexpected archive path",
            )
            seen.add(name)
            total += entry.size
            require(
                len(seen) <= 50000 and 0 <= entry.size and total <= 512 << 20,
                "Archive exceeds size limit",
            )
            path = dist / name
            if entry.isdir():
                path.mkdir(exist_ok=True, parents=True)
            else:
                require(
                    entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    and not entry.issparse(),
                    "Unsupported archive member",
                )
                path.parent.mkdir(exist_ok=True, parents=True)
                with tar.extractfile(entry) as src, path.open("xb") as out:
                    shutil.copyfileobj(src, out)


def qualified_key(release):
    return hashlib.sha256(release.encode()).hexdigest()


def release_key(repo, target, rev):
    return qualified_key(f"{repo}/frontend-v{target}-{rev}")


def download(root, repo, target, gh=None, *, token=None, revision=None, cache_lock=contextlib.nullcontext):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        scratch = Path(tmp)
        if revision is None:
            rev, release = latest(repo, target, scratch, gh, token=token)
        else:
            rev = revision
            prefix = f"frontend-v{target}-"
            endpoint = f"repos/{repo}/releases/tags/{prefix}{rev}"
            release = release_rows(endpoint, scratch, gh, token)
            if isinstance(release, dict) and release.get("draft"):
                raise ReleaseNotPublishedError("Release is still a draft")
            require(
                published(release, prefix) and release["tag_name"] == prefix + rev,
                "Expected the requested published release",
            )
            if not release_assets_complete(release, private=bool(gh)):
                raise IncompleteReleaseAssetsError("Release assets are not ready")
        tag = f"frontend-v{target}-{rev}"
        key = release_key(repo, target, rev)
        tree = root / ("release-" + key)

        def asset(path, limit):
            return fetch_asset(repo, tag, release, path, limit, gh, token=token)

        manifest = scratch / "frontend.json"
        asset(manifest, 16384)
        m = verify_manifest(read(manifest), repo, rev, target)
        try:
            valid = tree.is_dir() and digest(tree / "apps/web/dist") == m["digest"]
        except (OSError, ValueError):
            valid = False
        if not valid:
            archive = scratch / "frontend.tar.gz"
            asset(archive, 128 << 20)
            with archive.open("rb") as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == m["sha256"],
                    "Archive checksum mismatch",
                )
            dist = scratch / "tree/apps/web/dist"
            unpack(archive, dist)
            validate(dist, target)
            require(digest(dist) == m["digest"], "Invalid frontend digest")
            with cache_lock():
                if tree.exists() or tree.is_symlink():
                    exchange(scratch / "tree", tree)
                else:
                    (scratch / "tree").rename(tree)
        return dict(
            distribution=repo,
            target=target,
            key=key,
            tree=str(tree),
            tip=rev,
            commit=rev,
            base=m["base"],
            digest=m["digest"],
            recipe=RECIPE,
        )


def verify(job):
    dist = Path(job["tree"]) / "apps/web/dist"
    validate(dist, job["target"])
    require(digest(dist) == job["digest"], "Downloaded files changed")


def intact(install, marker):
    record = read(install.root / (marker["generation"] + ".json"))
    return digest(install.live) == record["published"]


def active(install, key):
    marker = install.live_marker()
    if marker.get("key") == key and intact(install, marker):
        return marker
    return None


def step(install, phase, req, guard):
    root = install.root
    repo = repository(install.config["distribution"])
    gh = install.config.get("private_gh")
    target = req["target"]
    identity = [repo, target, req["generation"]]
    if gh:
        identity.append("private")
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    pin = root / ("prepared-" + fingerprint)
    intent = root / ("preparing-" + fingerprint)
    request = root / ("run-" + req["id"])
    if phase == "resolve" and not request.exists():
        if req["action"] == "prepare":
            save(intent, req["id"])
        if req["action"] == "activate" and pin.exists():
            job = read(pin)
        else:
            token = os.getenv("GH_TOKEN") if install.expected_key else None
            job = download(root, repo, target, gh, token=token)
        require(
            not install.expected_key or job["key"] == install.expected_key,
            "Selected release differs from the requested commit",
        )
        save(request, dict(request=req, job=job, done=[]))
    state = read(request)
    job = state["job"]
    require(
        state["request"] == req
        and job["distribution"] == repo
        and job["target"] == target,
        "Release request changed",
    )
    phases = STEPS + ["activate"]
    index = phases.index(phase)
    require(state["done"][:index] == phases[:index], "Missing release phase")
    if phase in ("verify", "activate"):
        verify(job)
        guard()
        if req["action"] == "activate" and pin.exists():
            require(read(pin) == job, "Prepared release changed")
        if phase == "activate":
            require(req["action"] == "activate", "Invalid activation")
            return active(install, job["key"]) or install.publish(job, guard)
        if req["action"] == "prepare":
            require(read(intent) == req["id"], "Newer preparation started")
            save(pin, job)
    if phase not in state["done"]:
        state["done"].append(phase)
        save(request, state)
    return {**req, **{k: job[k] for k in ("tip", "base", "recipe", "digest", "commit")}}
