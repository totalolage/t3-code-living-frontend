"""GitHub Actions entry points. Builds run without publishing credentials."""

import contextlib
import io
import tempfile
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import starter as st
import layers

ROOT = Path.cwd() / "candidate"
OUT = Path("output")
UPSTREAM = "repos/pingdotgg/t3code/releases"
REPO = os.getenv("GITHUB_REPOSITORY")
REV = os.getenv("GITHUB_SHA")
VALIDATION = Path("frontend.validation.json")
TITLE = "Frontend release failed for v"


def gh(*args, payload=None, token=None):
    env = None if not token else {**os.environ, "GH_TOKEN": token}
    return subprocess.check_output(
        ["gh", *args], input=payload, text=True, env=env
    ).strip()


def pages(endpoint):
    data = gh("api", "--paginate", "--slurp", endpoint)
    return [item for page in json.loads(data) for item in page]


def failure_issues():
    issues = pages(f"repos/{REPO}/issues?state=open&per_page=100")
    return {
        version: issue
        for issue in issues
        if issue["user"]["login"] == "github-actions[bot]"
        and issue["title"].startswith(TITLE)
        and "pull_request" not in issue
        and is_stable(version := issue["title"][len(TITLE) :])
    }


def failures():
    return {version: issue["number"] for version, issue in failure_issues().items()}


def failure_revision(issue):
    match = re.match(
        r"Failed during [*]{2}[a-z]+[*]{2} at `([a-f0-9]{40})`[.]",
        issue.get("body") or "",
    )
    return match[1] if match else None


def is_stable(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){2}", value)
    )


def stable_version(value):
    st.require(
        is_stable(value), "Expected a bare stable T3 version (MAJOR.MINOR.PATCH)"
    )
    return value


def latest_stable():
    release = json.loads(gh("api", UPSTREAM + "/latest"))
    st.require(
        isinstance(release, dict)
        and release.get("draft") is False
        and release.get("prerelease") is False
        and isinstance(release.get("tag_name"), str)
        and release["tag_name"].startswith("v"),
        "Expected a published stable T3 release from releases/latest",
    )
    return stable_version(release["tag_name"][1:])


def tag(target):
    return f"frontend-v{stable_version(target)}-{REV}"


def validated_target():
    # Ignore stale or malformed optional metadata without losing normal channels.
    lock = Path("frontend.lock")
    if VALIDATION.is_symlink() or lock.is_symlink():
        return None
    try:
        record = json.loads(VALIDATION.read_bytes())
        if (
            isinstance(record, dict)
            and is_stable(record.get("target"))
            and record.get("sha256") == checksum(lock)
        ):
            return record["target"]
    except (OSError, ValueError):
        pass
    return None


def parent_targets():
    """Only complete, published releases for this exact direct parent qualify."""
    root = Path.cwd()
    parent = layers.manifest(root)["extends"]
    pins = layers.lock(root)
    if not parent:
        st.require(not pins, "Unexpected root pins")
        return None
    st.require(pins and pins[0]["repo"] == parent, "Missing direct parent pin")
    return release_targets(
        pins[0]["revision"], pages(f"repos/{parent}/releases?per_page=100")
    )


def release_targets(revision, rows):
    suffix = "-" + revision
    versions = set()
    for row in rows:
        name = row.get("tag_name")
        if (
            row["draft"]
            or row.get("prerelease")
            or not isinstance(name, str)
            or not name.startswith("frontend-v")
            or not name.endswith(suffix)
        ):
            continue
        assets = {
            asset["name"]
            for asset in row["assets"]
            if asset["state"] == "uploaded" and asset["size"] > 0
        }
        version = name[len("frontend-v") : -len(suffix)]
        if is_stable(version) and {"frontend.json", "frontend.tar.gz"} <= assets:
            versions.add(version)
    return versions


def plan():
    version = os.getenv("VERSION")
    if version or os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        targets = {stable_version(version)}
        allowed = parent_targets()
        st.require(
            allowed is None or version in allowed, "Waiting for pinned parent release"
        )
        opened = failures()
    else:
        allowed = parent_targets()
        if allowed is None:
            targets = {latest_stable()}
        else:
            targets = set(allowed)
            if not targets:
                print("Waiting for pinned parent releases", file=sys.stderr)
        if target := validated_target():
            targets.add(target)
        opened = failure_issues()
        if os.environ["GITHUB_EVENT_NAME"] == "push":
            targets.update(opened)
        elif os.environ["GITHUB_EVENT_NAME"] == "schedule":
            for version, issue in opened.items():
                if failure_revision(issue) == REV:
                    targets.discard(version)
                else:
                    targets.add(version)
        if allowed is not None:
            targets.intersection_update(allowed)
    released = published_tags()
    print("repairs=" + json.dumps(sorted(v for v in opened if tag(v) in released)))
    print("targets=" + json.dumps(sorted(v for v in targets if tag(v) not in released)))


def published_tags():
    return {
        row["tag_name"]
        for row in pages(f"repos/{REPO}/releases?per_page=100")
        if not row["draft"]
    }


def stage(name, conflicts=(), *, out=None):
    st.save(
        (out or OUT) / "status.json", {"stage": name, "conflicts": list(conflicts)[:20]}
    )


def candidate(install, target, *, out=None):
    install.setup(Path.cwd())
    original = install.snapshot()
    base = install.resolve(target, reuse=True)
    job = dict(
        target=target, key=target, base=base, old=original["base"], tip=original["tip"]
    )
    stage("replay", out=out)
    if base == original["base"]:
        return job | install.record_series(job, install.repo)
    try:
        return job | install.replay(job)
    except subprocess.CalledProcessError:
        for tree in install.root.glob("work-*"):
            paths = install.git("diff", "--name-only", "--diff-filter=U", cwd=tree)
            if paths:
                stage("replay", paths.splitlines(), out=out)
        raise


def pins(tree):
    package = st.read(tree / "package.json")
    workspace = (tree / "pnpm-workspace.yaml").read_text()
    vp = re.search(r"^  vite-plus: (\d+\.\d+\.\d+)\s*$", workspace, re.M)
    st.require(vp, "Missing Vite+ catalog pin")
    node = package["engines"]["node"]
    manager = package["packageManager"]
    st.require(re.fullmatch(r"\d+\.\d+\.\d+", node), "Missing Node pin")
    st.require(re.fullmatch(r"pnpm@\d+\.\d+\.\d+", manager), "Missing pnpm pin")
    return node, manager, "vite-plus@" + vp[1]


def pr_target():
    allowed = parent_targets()
    if allowed is None:
        return latest_stable()
    st.require(allowed, "No published parent release found for pinned frontend.lock")
    return max(allowed, key=lambda version: tuple(int(part) for part in version.split(".")))


def pr_prepare():
    target = pr_target()
    prepare(target)
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("target=" + target, file=output)


def prepare(target):
    stable_version(target)
    OUT.mkdir()
    stage("setup")
    ROOT.mkdir()
    st.save(
        ROOT / "config.json",
        dict(home=str(ROOT), path=os.environ["PATH"], git=shutil.which("git")),
    )
    try:
        job = candidate(st.Installation(ROOT), target)
    except ValueError as error:
        status = OUT / "status.json"
        st.save(
            status,
            st.read(status)
            | {"diagnostic": excerpt(str(error), diagnostics_only=False)},
        )
        raise
    stage("toolchain")
    st.save(ROOT / "job.json", job)
    node, _, _ = pins(Path(job["tree"]))
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("node=" + node, file=output)


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def package(dist, target, base):
    st.require(stat.S_ISDIR(dist.lstat().st_mode), "Invalid dist")
    archive = OUT / "frontend.tar.gz"
    with tarfile.open(archive, "w:gz", dereference=True) as tar:
        for path in sorted(dist.rglob("*")):
            mode = path.lstat().st_mode
            st.require(stat.S_ISREG(mode) or stat.S_ISDIR(mode), "Unexpected file type")
            tar.add(path, arcname=str(path.relative_to(dist)), recursive=False)
    st.save(
        OUT / "frontend.json",
        dict(
            target=target,
            repo=REPO,
            revision=REV,
            base=base,
            sha256=checksum(archive),
            digest=st.digest(dist),
        ),
    )


def current_main():
    return gh("api", f"repos/{REPO}/commits/main", "--jq", ".sha") == REV


def close_repair(target, number):
    # A successful repair can supersede an ancestor's failure, never a later one.
    issue = json.loads(gh("api", f"repos/{REPO}/issues/{number}"))
    if (
        issue["state"] != "open"
        or issue["title"] != TITLE + target
        or issue["user"]["login"] != "github-actions[bot]"
    ):
        return
    failed = failure_revision(issue)
    if not failed:
        return
    if (
        failed != REV
        and gh("api", f"repos/{REPO}/compare/{failed}...{REV}", "--jq", ".status")
        != "ahead"
    ):
        return
    if current_main():
        gh("issue", "close", str(number), "--comment", f"Published {tag(target)}")


def reconcile(target):
    """Retry a failed close independently of the build matrix."""
    stable_version(target)
    if not current_main():
        return
    # Re-read after acquiring the target's publication lock. Planning is advisory.
    number = failures().get(target)
    if number and tag(target) in published_tags():
        close_repair(target, number)


def excerpt(text, *, diagnostics_only=True):
    lines = []
    for line in re.sub(r"\x1b\[[0-9;]*m", "", text).splitlines():
        if diagnostics_only and not re.search(
            r"error|fail|TS\d{4}|exception|warning|^\s*[×x] ", line, re.I
        ):
            continue
        if re.search(
            r"token|secret|password|authorization|bearer|private.key|gh[pousr]_|github_pat_|https?://",
            line,
            re.I,
        ):
            continue
        line = re.sub(r"[^a-zA-Z0-9 .,:/()_=+\[\]'-]", " ", line)
        lines.append(line.strip()[:240])
    return "\n".join(lines[-6:])


def build(target):
    stable_version(target)
    with tempfile.TemporaryFile(mode="w+b") as log:
        with contextlib.redirect_stderr(
            io.TextIOWrapper(log, encoding="utf-8", write_through=True)
        ) as stream:
            try:
                build_candidate(target)
            except Exception as error:
                stream.flush()
                log.seek(max(0, log.tell() - 32768))
                tail = log.read().decode("utf-8", errors="replace")
                summary = excerpt(str(error), diagnostics_only=False).splitlines()
                reason = type(error).__name__ + (": " + summary[0] if summary else "")
                detail = (excerpt(tail) + "\n" + reason).strip()
                print(detail, file=sys.__stderr__)
                status = OUT / "status.json"
                if status.exists():
                    st.save(
                        status,
                        st.read(status) | {"diagnostic": detail},
                    )
                raise
            finally:
                stream.detach()


def build_candidate(target):
    job = st.read(ROOT / "job.json")
    tree = Path(job["tree"])
    _, manager, vp = pins(tree)
    tools = ROOT / "tools"
    subprocess.run(
        ["npm", "install", "--prefix", tools, manager, vp],
        check=True,
        stdout=sys.stderr,
        stderr=sys.stderr,
    )
    bin_dir = tools / "node_modules/.bin"
    install = st.Installation(ROOT)
    install.config["vp"] = str(bin_dir / "vp")
    install.env["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
    stage("tests")
    subprocess.run(
        [sys.executable, "-m", "unittest"],
        check=True,
        stdout=sys.stderr,
        stderr=sys.stderr,
    )
    subprocess.run(
        ["node", "--test", "frontend.test.mjs"],
        env=dict(os.environ, FRONTEND_TEST_SRC=str(tree / "apps/web/src")),
        check=True,
        stdout=sys.stderr,
        stderr=sys.stderr,
    )
    for phase in ("check", "build", "verify"):
        stage(phase)
        job.update(install.build_step(phase, job))
    stage("packaging")
    package(tree / "apps/web/dist", target, job["base"])
    stage("complete")


def report(target, number, status):
    phase = status["stage"]
    paths = [
        p
        for p in status.get("conflicts", [])[:20]
        if re.fullmatch(r"[a-zA-Z0-9_./+ -]{1,240}", p)
    ]
    run = f"https://github.com/{REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    body = f"Failed during **{phase}** at `{REV}`. [Diagnostics]({run})\n\n"
    if detail := excerpt(
        str(status.get("diagnostic", ""))[:2000], diagnostics_only=False
    ):
        body += f"Build diagnostics (untrusted output)\n\n```text\n{detail}\n```\n\n"
    if paths:
        body += "Conflicting files\n\n" + "".join(f"- `{p}`\n" for p in paths)
    body += (
        f"\nReproduce in a clean checkout of `{REV}` with Python 3.11+ and Git. "
        "Select the printed Node version before running the build.\n"
        f"\n```sh\nexport TARGET={target} GITHUB_SHA={REV} GITHUB_REPOSITORY={REPO}\n"
        "GITHUB_OUTPUT=/dev/stdout python3 ci_release.py prepare\n"
        "python3 ci_release.py build\n```\nA push to main retries open failures."
    )
    args = ["edit", str(number)] if number else ["create", "--title", TITLE + target]
    if label := os.getenv("IPD_LABEL"):
        args += ["--add-label" if number else "--label", label]
    gh("issue", *args, "--body", body)


def publish(target):
    stable_version(target)
    if not current_main():
        sys.exit("Main advanced. Discarding obsolete build.")
    number = failures().get(target)
    if tag(target) in published_tags():
        if number:
            close_repair(target, number)
        return
    status = {"stage": "artifact"}
    try:
        result = st.read(OUT / "status.json")
        st.require(
            result["stage"]
            in (
                "setup",
                "replay",
                "toolchain",
                "tests",
                "check",
                "build",
                "verify",
                "packaging",
                "complete",
            ),
            "Invalid stage",
        )
        if result["stage"] != "complete":
            status = result
            raise ValueError("Build failed")
        manifest = OUT / "frontend.json"
        archive = OUT / "frontend.tar.gz"
        data = st.read(manifest)
        st.require(
            data["target"] == target
            and data["repo"] == REPO
            and data["revision"] == REV
            and re.fullmatch("[0-9a-f]{40}", data["base"])
            and re.fullmatch("[0-9a-f]{64}", data["digest"])
            and data["sha256"] == checksum(archive),
            "Invalid release metadata",
        )
        status = {"stage": "publish"}
        gh(
            "release",
            "create",
            tag(target),
            str(archive),
            str(manifest),
            "--target",
            REV,
            "--title",
            tag(target),
            "--notes",
            f"T3 Code v{target}",
            "--latest=false",
        )
    except Exception:
        report(target, number, status)
        raise
    if number:
        close_repair(target, number)


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        plan()
    elif sys.argv[1] == "pr-prepare":
        pr_prepare()
    else:
        jobs = {
            "prepare": prepare,
            "build": build,
            "publish": publish,
            "reconcile": reconcile,
        }
        jobs[sys.argv[1]](os.environ["TARGET"])
