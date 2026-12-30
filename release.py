"""Local release steps for the current frontend layer."""

import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ci_release as ci
import layers
import toolkit
from author import git, installation, materialize, workspace
from starter import install_owner, read, require, save


def committed(project):
    require(
        not git(
            project,
            "status",
            "--porcelain",
            "--untracked-files=all",
            "--",
            ".",
            ":(exclude)candidate",
            ":(exclude)output",
        ),
        "Commit packaging edits first",
    )
    # Replay reads these from disk, and Git status hides ignored files.
    manifest = layers.manifest(project)
    inputs = [layers.safe(project, name) for name in manifest["patches"]]
    if not manifest["extends"]:
        # Only the root's direct modules are replayed.
        inputs += [":(glob)frontend/*.ts", "integration.patch"]
    require(
        not inputs or not git(project, "ls-files", "--others", "--", *inputs),
        "Commit or remove untracked and ignored replay inputs first",
    )
    return git(project, "rev-parse", "HEAD")


def replay(project, version, parents=None):
    commit = committed(project)
    target = (
        ci.stable_version(version) if version is not None else ci.validated_target()
    )
    if not target:
        parent = layers.manifest(project)["extends"]
        local = parent and parent.lower() in (parents or {})
        target = ci.latest_stable() if local else ci.pr_target()
    parent = workspace(project).parent
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="replay-", dir=parent))
    app = installation(run)
    app.local_parents = parents
    with contextlib.redirect_stdout(sys.stderr):
        job = ci.candidate(app, target, out=run)
    tree = Path(job["tree"])
    tree_hash = git(tree, "rev-parse", "HEAD^{tree}")
    result = dict(commit=commit, tree=tree_hash, version=target)
    print(f"v{target} tree {tree_hash}", file=sys.stderr)
    print(tree, flush=True)
    return run, tree, result


def failures(path, web):
    tests, files = [], []
    try:
        results = read(path)["testResults"]
        if not isinstance(results, list):
            raise ValueError
        for row in results:
            file = os.path.relpath(web / row["name"], web)
            assertions = row["assertionResults"]
            if not isinstance(assertions, list):
                raise ValueError
            failed = [t["fullName"] for t in assertions if t["status"] == "failed"]
            if not all(isinstance(name, str) for name in failed):
                raise ValueError
            tests.extend(dict(file=file, name=name) for name in failed)
            if row["status"] == "failed" and not failed:
                files.append(file)
    except FileNotFoundError:
        return dict(error="Missing Vitest report")
    except (OSError, ValueError, KeyError, TypeError):
        return dict(error="Unreadable Vitest report")
    return dict(tests=tests, files=files)


def test(project, run, tree, result, browser):
    prefix = shlex.split(os.environ.get("FRONTEND_RUN", ""))
    web = tree / "apps/web"
    env = dict(
        os.environ,
        PATH=str(tree / "node_modules/.bin") + os.pathsep + os.environ["PATH"],
    )
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(key, None)

    def suite(name, cwd, args, **extra):
        path = run / (name + ".log")
        with path.open("w") as log:
            try:
                code = subprocess.run(
                    prefix + args,
                    cwd=cwd,
                    env=env | extra,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                ).returncode
            except OSError as error:
                print(error, file=log)
                code = 1
        print(f"{name} exit={code} {path}", flush=True)
        return code

    require(suite("dependencies", tree, ["vp", "i"]) == 0, "Dependency install failed")

    def vitest(name):
        return [
            "vp",
            "test",
            "run",
            "--project",
            name,
            "--reporter=default",
            "--reporter=json",
            f"--outputFile.json={run / name}.json",
        ]

    suites = {
        "check": (tree, ["vp", "run", "check"], {}),
        "build": (web, ["vp", "build"], dict(APP_VERSION=result["version"])),
        "unit": (web, vitest("unit"), {}),
        "python": (project, [sys.executable, "-m", "unittest"], {}),
        "node": (
            project,
            ["node", "--test", "frontend.test.mjs"],
            dict(FRONTEND_TEST_SRC=str(web / "src")),
        ),
    }
    if browser:
        suites["browser"] = (
            web,
            [*vitest("browser"), "--browser.connectTimeout=300000", *browser],
            {},
        )
    else:
        print("browser skipped (no paths supplied)")
    with ThreadPoolExecutor(max_workers=len(suites)) as pool:
        jobs = {
            name: pool.submit(suite, name, cwd, args, **extra)
            for name, (cwd, args, extra) in suites.items()
        }
        codes = {name: job.result() for name, job in jobs.items()}
    path = run / "result.json"
    failed = {
        name: failures(run / (name + ".json"), web)
        for name in ("unit", "browser")
        if codes.get(name)
    }
    save(path, result | dict(suites=codes, browser=browser, failures=failed))
    print("Results:", path)
    require(not any(codes.values()), "One or more suites failed")


def editing_checkout(project, version, parents=None):
    commit = committed(project)
    app = materialize(project, parents)
    baseline = read(app.root / "baseline.json")
    target = baseline.get("version", ci.st.FIRST)
    if version is not None and ci.stable_version(version) != target:
        return replay(project, version, parents)
    require(app.snapshot()["tip"] == baseline["tip"], "Capture and commit source edits first")
    run = Path(tempfile.mkdtemp(prefix="test-", dir=app.root.parent))
    tree = git(app.repo, "rev-parse", "HEAD^{tree}")
    print(f"v{target} tree {tree}", file=sys.stderr)
    print(app.repo, flush=True)
    return run, app.repo, dict(commit=commit, tree=tree, version=target)


def regenerate(project, target, parents=None):
    """Replay the old lock, then reconstruct its local commits in a separate index."""
    spec = layers.manifest(project)
    names = [name for name in spec["patches"] if layers.safe(project, name).stat().st_size]
    modules = []
    if not spec["extends"]:
        names.insert(0, "integration.patch")
        modules = sorted(layers.safe(project, "frontend").glob("*.ts"))
    with tempfile.TemporaryDirectory() as tmp:
        run = Path(tmp).resolve()
        app = installation(run)
        app.local_parents = parents
        with contextlib.chdir(project), contextlib.redirect_stdout(sys.stderr):
            job = ci.candidate(app, target["version"], out=run)
        require(job["base"] == target.get("sha", job["base"]), "Unexpected editing base")
        tree = Path(job["tree"])
        start = f"HEAD~{len(names)}"
        commits = git(tree, "rev-list", "--reverse", start + "..HEAD").splitlines()
        edits = {}

        def index(*args):
            return app.command(tree, "git", *args, GIT_INDEX_FILE=str(run / "index"))

        index("read-tree", start)
        for name, commit in zip(names, commits, strict=True):
            injected = modules if name == "integration.patch" else []
            data = subprocess.check_output(
                ["git", "diff", "--binary", "--full-index", "--no-renames", "--no-ext-diff",
                 commit + "^", commit, "--", ".",
                 *(f":(exclude)apps/web/src/{module.name}" for module in injected)],
                cwd=tree,
            )
            edits[name] = data
            if data:
                patch = run / "check.patch"
                patch.write_bytes(data)
                index("apply", "--cached", patch)
            for module in injected:
                blob = index("hash-object", "-w", module)
                index("update-index", "--add", "--cacheinfo", f"100644,{blob},apps/web/src/{module.name}")
        require(index("write-tree") == git(tree, "rev-parse", "HEAD^{tree}"),
                "Regenerated patches changed the replay tree")
        if not spec["extends"]:
            edits[layers.BASE] = (json.dumps(dict(version=target["version"], sha=job["base"])) + "\n").encode()
        return edits


def parent_edits(project, previous, proposed, parents=None, version=None):
    edits = toolkit.changes(project, previous[0], proposed[0], parents=parents)
    if previous[-1] != proposed[-1] or version:
        with tempfile.TemporaryDirectory() as tmp:
            def base(pin, name):
                root = Path(tmp) / name
                layers.fetch(pin["repo"], pin["revision"], root, parents=parents)
                return layers.editing_base(root)

            target = base(proposed[-1], "new")
            if version:
                require(target["version"] == version, "Parent has a different editing base")
            if target != base(previous[-1], "old"):
                edits.update(regenerate(project, target, parents))
    return edits


def rebase(project, version, parents=None):
    version = ci.stable_version(version)
    committed(project)
    if layers.manifest(project)["extends"]:
        pin(project, parents, version=version)
    else:
        toolkit.apply(project, regenerate(project, dict(version=version), parents))
        print(f"Rebased integration on v{version}. Review the changes with git diff.")


def pin(project, parents=None, *, version=None):
    parent = layers.manifest(project)["extends"]
    require(parent, "This layer has no parent")
    lock = layers.safe(project, "frontend.lock")
    validation = layers.safe(project, ci.VALIDATION.name)
    require(
        not git(project, "status", "--porcelain", "--", lock, validation),
        "Commit or stash lock and validation edits first",
    )
    previous = layers.lock(project)
    require(previous and previous[0]["repo"] == parent, "Unexpected parent change")
    with layers.chain(project, latest=True, parents=parents) as (proposed, _):
        revision = proposed[0]["revision"]
        target = ci.latest_stable()
        local = parent.lower() in (parents or {})
        if not local:
            releases = ci.pages(f"repos/{parent}/releases?per_page=100")
            require(
                target in ci.release_targets(revision, releases),
                f"Waiting for a complete published parent release for v{target} at {revision}",
            )
        edits = parent_edits(project, previous, proposed, parents, version)
        if edits:
            require(
                not git(project, "status", "--porcelain", "--", *edits),
                "Commit or stash edits to affected files first",
            )
        toolkit.apply(project, edits)
        if proposed != previous:
            save(lock, proposed)
        if ci.validated_target() != target:
            save(validation, dict(target=target, sha256=ci.checksum(lock)))
    if local:
        print("Local parent pin is not published yet.")
    print(
        f"Pinned {parent} at {revision} for v{target}. Review the changes with git diff."
    )


def wait_for_release(repo, commit, version, timeout=3600):
    deadline = time.monotonic() + timeout

    def api(endpoint, *options):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "Timed out waiting for Frontend releases")
        try:
            return json.loads(
                subprocess.check_output(
                    [
                        "gh",
                        "api",
                        "--hostname",
                        "github.com",
                        *options,
                        f"repos/{repo}/{endpoint}",
                    ],
                    timeout=min(remaining, 60),
                    stderr=subprocess.DEVNULL,
                )
            )
        except (subprocess.SubprocessError, ValueError):
            raise SystemExit(
                "GitHub request failed. Check gh authentication and repository access."
            ) from None

    while True:
        require(api("commits/main")["sha"] == commit, "HEAD differs from origin/main")
        runs = api(
            f"actions/workflows/frontend-release.yml/runs?branch=main&head_sha={commit}"
        )["workflow_runs"]
        if runs and runs[0]["status"] == "completed":
            require(
                runs[0]["conclusion"] == "success", "Frontend releases did not succeed"
            )
            pages = api("releases?per_page=100", "--paginate", "--slurp")
            if version in ci.release_targets(
                commit, (row for page in pages for row in page)
            ):
                return
        time.sleep(max(0, min(15, deadline - time.monotonic())))


def matches_origin(remote, repo):
    """Accept HTTPS and any SSH host, since an SSH alias can stand for GitHub."""
    return re.fullmatch(
        r"(?:https://github\.com/|ssh://(?:[^@/]+@)?[^/]+/|(?:[^@/:]+@)?[^@/:]+:)"
        + re.escape(repo)
        + r"(?:\.git)?",
        remote,
        re.I,
    )


def install(project, state, health_timeout=120):
    from distribution import release_key

    # The starter's own refusal is hidden below, and only comes after the wait.
    install_owner()
    config = read(state / "config.json")
    require(config.get("distribution"), "Select a desktop release subscription")
    repo = layers.slug(config["distribution"])
    remote = git(project, "config", "--get", "remote.origin.url")
    require(
        matches_origin(remote, repo),
        "The desktop subscription must match origin",
    )
    commit = committed(project)
    runtime = read(Path(config["home"]) / "userdata/server-runtime.json")
    version = ci.stable_version(runtime["serverVersion"])
    print(f"Waiting for Frontend releases at {commit} for v{version}", flush=True)
    wait_for_release(repo, commit, version)
    require(committed(project) == commit, "HEAD changed while waiting")
    key = release_key(repo, version, commit)

    def stop(code, message):
        print(message, file=sys.stderr)
        raise SystemExit(code)

    def active():
        try:
            marker = read(state / "live/frontend.json")
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            stop(4, "Cannot read the active release")
        generation = marker.get("generation") if isinstance(marker, dict) else None
        if not isinstance(generation, str) or not re.fullmatch(
            "[0-9a-f]{32}", generation
        ):
            stop(4, "Invalid active release")
        return marker

    before = active()
    # Starter diagnostics can contain the desktop hook. Never forward either stream.
    try:
        result = subprocess.run(
            [sys.executable, project / "starter.py", state, "publish"],
            env=dict(os.environ, FRONTEND_INSTALL_KEY=key),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        result = None
    except OSError:
        stop(1, "Cannot start publication")
    marker = active()
    if result is None:
        stop(4, "Publish timed out. Check the active release.")
    if marker == before:
        stop(1, "Nothing published. The active release is unchanged.")
    if (
        result.returncode
        or not marker
        or marker.get("key") != key
        or (before and before["generation"] == marker["generation"])
    ):
        stop(4, "Active release changed unexpectedly. Check the desktop.")
    generation = marker["generation"]
    print("Active generation:", generation, flush=True)
    deadline = time.monotonic() + health_timeout
    while True:
        healthy = (state / ("healthy-" + generation)).is_file()
        if active() != marker:
            stop(4, "Active generation changed")
        if healthy:
            print("Healthy marker confirmed")
            return
        if time.monotonic() >= deadline:
            stop(3, "Published, but the healthy marker did not appear before timeout")
        time.sleep(1)
