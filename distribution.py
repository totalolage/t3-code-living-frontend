"""GitHub Releases transport for the local frontend workflow."""

import hashlib
import json
import os
import re
import select
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from starter import (
    FIRST,
    PIN,
    RECIPE,
    STEPS,
    exchange,
    digest,
    read,
    require,
    save,
    validate,
)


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


def private_fetch(gh, endpoint, limit, destination, *, binary=False):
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
                require(ready, "GitHub CLI download timed out")
                chunk = os.read(proc.stdout.fileno(), min(limit + 1, 128 << 10))
                if not chunk:
                    break
                limit -= len(chunk)
                require(limit >= 0, "Download exceeds size limit")
                out.write(chunk)
            require(
                proc.wait(timeout=30) == 0,
                "GitHub CLI download failed. Check gh auth status and repository access",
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


def latest(repo, target, scratch, gh):
    # GitHub does not list releases newest first, so compare creation times.
    prefix = f"frontend-v{target}-"
    listing = scratch / "releases.json"
    found = []
    for page in range(1, 11):
        endpoint = f"repos/{repo}/releases?per_page=100&page={page}"
        if gh:
            private_fetch(gh, endpoint, 16 << 20, listing)
        else:
            fetch(f"https://api.github.com/{endpoint}", 16 << 20, listing)
        rows = read(listing)
        for row in rows:
            tag = row["tag_name"]
            if (
                not row["draft"]
                and tag.startswith(prefix)
                and re.fullmatch("[a-f0-9]{40}", tag[len(prefix) :])
            ):
                found.append((str(row.get("created_at") or ""), tag[len(prefix) :], row))
        if len(rows) < 100:
            break
    require(found, f"No published frontend for {target} in {repo}")
    _, rev, row = max(found, key=lambda item: item[0])
    return rev, row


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
                and name not in ("frontend.json", "frontend-progress.json")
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


def download(root, repo, target, gh=None):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        scratch = Path(tmp)
        rev, release = latest(repo, target, scratch, gh)
        tag = f"frontend-v{target}-{rev}"
        key = hashlib.sha256(f"{repo}/{tag}".encode()).hexdigest()
        tree = root / ("release-" + key)

        def asset(path, limit):
            if not gh:
                url = f"https://github.com/{repo}/releases/download/{tag}/{path.name}"
                return fetch(url, limit, path)
            ids = [a["id"] for a in release.get("assets", []) if a["name"] == path.name]
            require(
                len(ids) == 1 and type(ids[0]) is int and ids[0] > 0,
                f"Missing or invalid release asset {path.name}",
            )
            endpoint = f"repos/{repo}/releases/assets/{ids[0]}"
            private_fetch(gh, endpoint, limit, path, binary=True)

        manifest = scratch / "frontend.json"
        asset(manifest, 16384)
        m = read(manifest)
        require(
            m["repo"] == repo
            and m["revision"] == rev
            and m["target"] == target
            and re.fullmatch("[0-9a-f]{40}", m["base"])
            and (target != FIRST or m["base"] == PIN),
            "Incompatible manifest",
        )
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
            job = download(root, repo, target, gh)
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
        dist = Path(job["tree"]) / "apps/web/dist"
        validate(dist, target)
        require(digest(dist) == job["digest"], "Downloaded files changed")
        guard()
        if req["action"] == "activate" and pin.exists():
            require(read(pin) == job, "Prepared release changed")
        if phase == "activate":
            require(req["action"] == "activate", "Invalid activation")
            marker = install.live_marker()
            if (
                marker.get("key") == job["key"]
                and digest(install.live)
                == read(root / (marker["generation"] + ".json"))["published"]
            ):
                return marker
            return install.publish(job, guard)
        if req["action"] == "prepare":
            require(read(intent) == req["id"], "Newer preparation started")
            save(pin, job)
    if phase not in state["done"]:
        state["done"].append(phase)
        save(request, state)
    return {**req, **{k: job[k] for k in ("tip", "base", "recipe", "digest", "commit")}}
