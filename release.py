"""Local release steps for the current frontend layer."""

import contextlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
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


DAY = 24 * 60 * 60
REPLAY = "replay-[a-z0-9_]{8}"
WORK = "work-[0-9a-f]{32}"
# All that `replay` and `test` put into a copy. One with anything else in it is kept.
RUN_FILE = re.compile(
    r"(config|baseline|status|result|unit|browser)\.json"
    r"|(dependencies|check|build|unit|browser|python|node)\.log|source|" + WORK
)
# What installs, checks and builds leave in a tree, as Git lists it.
GENERATED = re.compile(
    r"(.+/)?node_modules/|apps/[^/]+/dist/|apps/marketing/\.astro/|\.vite-hooks/_/"
)
STATUS = (
    *("--no-optional-locks", "status", "--porcelain", "-z"),
    *("--untracked-files=all", "--ignored=matching"),
)
UNFINISHED = (
    "rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG",
)


def real_directory(path):
    return os.path.lexists(path) and stat.S_ISDIR(path.lstat().st_mode)


def source_trees(run):
    """The source trees of a copy, or none unless they are real folders inside it and its only ones."""
    trees = [run / "source", *(path for path in run.iterdir() if re.fullmatch(WORK, path.name))]
    if not all(map(real_directory, (run, run / "source/.git", *trees))):
        return []
    listed = git(run / "source", "worktree", "list", "--porcelain", "-z").split("\0")
    registered = {row.removeprefix("worktree ") for row in listed if row.startswith("worktree ")}
    return trees if registered == set(map(str, trees)) else []


def used_since(run, moment):
    """Whether a file in the copy changed. Installed packages count by when they were installed."""
    folders = [run]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                folder = entry.is_dir(follow_symlinks=False)
                packages = entry.name == "node_modules"
                if folder and not packages:
                    folders.append(entry.path)
                elif entry.stat(follow_symlinks=False).st_mtime > moment:
                    return True
    return False


def untouched(run, trees):
    """Whether a replay is only what the tool made, so the same commit can make it again."""
    baseline = read(run / "baseline.json")
    # Asked in every tree, since a worktree can have refs of its own.
    refs = dict(
        reversed(line.split())
        for tree in trees
        for line in git(tree, "for-each-ref", "--format=%(objectname) %(refname)").splitlines()
    )
    made = ("refs/frontend/candidates/", "refs/frontend/releases/")
    own = {name: refs[name] for name in refs if not name.startswith(made)}
    known = {refs[name] for name in refs if name.startswith("refs/frontend/candidates/")}
    if own != {"refs/heads/" + baseline["branch"]: baseline["tip"]} or not all(
        RUN_FILE.fullmatch(path.name) for path in run.iterdir()
    ):
        return False
    for tree in trees:
        state = Path(git(tree, "rev-parse", "--absolute-git-dir"))
        rows = git(tree, *STATUS).split("\0")
        if (
            git(tree, "rev-parse", "HEAD") not in known | {baseline["tip"]}
            or any(os.path.lexists(state / name) for name in UNFINISHED)
            # Git hides changes in files it was told to assume unchanged or to skip.
            or any(row[:2] != "H " for row in git(tree, "ls-files", "-v").splitlines())
            or not all(row[:3] == "!! " and GENERATED.fullmatch(row[3:]) for row in rows if row)
        ):
            return False
    return True


def remove(path, parent):
    # Renamed first, so the next run can finish an interrupted removal.
    old = parent / ("old-" + uuid.uuid4().hex)
    path.rename(old)
    shutil.rmtree(old)


def remove_replay(run, moment):
    """Take the copy away from its path, then look again, so a late change brings it back."""
    held = run.with_name("held-" + run.name)
    run.rename(held)
    if used_since(held, moment):
        held.rename(run)
    else:
        remove(held, run.parent)


def tidy_copy(run, moment):
    if re.fullmatch("old-[0-9a-f]{32}", run.name) and real_directory(run):
        shutil.rmtree(run)
        return
    if re.fullmatch("held-" + REPLAY, run.name) and real_directory(run):
        home = run.with_name(run.name.removeprefix("held-"))
        require(not os.path.lexists(home), f"{home.name} exists too")
        run = run.rename(home)
    replayed = re.fullmatch(REPLAY, run.name)
    if not (replayed or re.fullmatch("[0-9a-f]{64}", run.name)):
        return
    trees = source_trees(run)
    if not trees or used_since(run, moment):
        return
    if replayed and untouched(run, trees):
        remove_replay(run, moment)
        return
    for tree in trees:
        if (
            real_directory(tree / "node_modules")
            and git(tree, *STATUS, "--", "node_modules") == "!! node_modules/\0"
        ):
            remove(tree / "node_modules", run.parent)


def tidy(project):
    """Free the space of this checkout's copies that have not been used for a day.

    A replay that is only what the tool made goes. Any other replay and earlier editing checkouts
    only lose their installed packages, which `vp i` restores. The current editing checkout and
    the logs of `test` stay. Whatever goes wrong is reported and never stops the command.
    """
    problems = (OSError, ValueError, LookupError, TypeError, AttributeError, subprocess.SubprocessError)
    current = workspace(project)
    moment = time.time() - DAY
    if not os.path.lexists(current.parent):
        return
    try:
        # A link here could lead to the copies of another checkout.
        require(all(map(real_directory, current.parents[:2])), f"{current.parent} is not a folder")
        runs = sorted(current.parent.resolve().iterdir())
    except (OSError, ValueError) as error:
        print(f"Could not tidy: {error}", file=sys.stderr)
        return
    for run in runs:
        if run.name != current.name:
            try:
                tidy_copy(run, moment)
            except problems as error:
                print(f"Could not tidy {run}: {error}", file=sys.stderr)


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
    tidy(project)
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
    tidy(project)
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
    import transaction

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
    name = uuid.uuid4().hex
    tag = f"frontend-v{version}-{commit}"
    print(f"Release: {tag}  Request: {name}", flush=True)
    data, code = transaction.install(state, tag, name, health_timeout)
    if data["now"]:
        print("Active generation:", data["now"], flush=True)
    if code in (0, 3) and not data["candidate"]:
        print("Nothing published. The active release is unchanged.", file=sys.stderr)
        raise SystemExit(1)
    if code == 0:
        print("Healthy marker confirmed")
        return
    print("Installation:", "replaced" if data["replaced"] else data["outcome"], file=sys.stderr)
    raise SystemExit(code if code in (1, 3) else 4)
