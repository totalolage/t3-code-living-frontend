"""Private per-installation state for the stock desktop frontend workflow."""

import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = "https://github.com/pingdotgg/t3code.git"
FIRST = "0.1.16"
PIN = "64fe9a63cd58b36bf61ef950796c1a2f7fcfcbff"
RECIPE = 1
STEPS = ["resolve", "rebase", "check", "build", "verify"]
HOOK = "frontend-hook.json"
# Written into the live folder after publication, so they are outside its digest.
LOCAL_FILES = ("frontend-progress.json", HOOK)


class Refusal(ValueError):
    """A stop this tool explains itself. The page may show its message, so keep paths out."""


def require(condition, reason):
    if not condition:
        raise Refusal(reason)


def read(path):
    return json.loads(path.read_text())


def save(path, data):
    tmp = path.with_name("." + uuid.uuid4().hex)
    tmp.write_text(json.dumps(data, sort_keys=True))
    tmp.replace(path)


def release(value):
    require(
        re.fullmatch(
            r"[0-9]{1,8}(?:\.[0-9]{1,8}){2}(?:-nightly\.[0-9]{8}\.[0-9]{1,12})?", value
        ),
        "Invalid release",
    )
    return value


def is_stable(value):
    return isinstance(value, str) and bool(
        re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,8}){2}", value)
    )


def digest(root, replacements=None):
    def files(folder):
        for path in folder.iterdir():
            mode = path.lstat().st_mode
            require(not stat.S_ISLNK(mode), "Unexpected symlink")
            if stat.S_ISDIR(mode):
                yield from files(path)
            elif stat.S_ISREG(mode) and path not in [root / name for name in LOCAL_FILES]:
                yield path

    h = hashlib.sha256()
    for path in sorted(files(root)):
        h.update(os.fsencode(path.relative_to(root)) + b"\0")
        if replacements and path in replacements:
            h.update(hashlib.sha256(replacements[path]).digest())
        else:
            with path.open("rb") as stream:
                h.update(hashlib.file_digest(stream, "sha256").digest())
    return h.hexdigest()


def install_owner():
    """The caller's own name for the build it is about to install, or None."""
    owner = os.getenv("FRONTEND_INSTALL_BY")
    require(
        not owner or re.fullmatch("[A-Za-z0-9-]{1,64}", owner),
        "FRONTEND_INSTALL_BY takes 1 to 64 letters, digits or hyphens",
    )
    return owner or None


def failure_reason(error):
    """Explain a failed step to the page without commands, output or file paths."""
    if isinstance(error, urllib.error.HTTPError):
        return f"The server answered with HTTP {error.code}."
    if isinstance(error, (urllib.error.URLError, TimeoutError)):
        return "The network is unavailable."
    if isinstance(error, subprocess.CalledProcessError):
        return f"{Path(str(error.cmd[0])).name} exited with status {error.returncode}."
    if isinstance(error, OSError) and error.strerror:
        return error.strerror + "."
    if isinstance(error, Refusal):
        return str(error)[:300]
    return f"Unexpected {type(error).__name__}."


def exchange(left, right):
    libc = ctypes.CDLL(None, use_errno=True)
    paths = os.fsencode(left), os.fsencode(right)
    # RENAME_SWAP on macOS and RENAME_EXCHANGE on Linux are both 2.
    if sys.platform == "darwin":
        failed = libc.renamex_np(*paths, ctypes.c_uint(2))
    else:
        failed = libc.renameat2(-100, paths[0], -100, paths[1], ctypes.c_uint(2))
    if failed:
        raise OSError(ctypes.get_errno(), "Atomic directory exchange failed")


def validate(root, target):
    index = (root / "index.html").read_text()
    entries = re.findall(r'<script[^>]+src="([^"]+)"', index)
    require(entries, "Missing entry")
    for path in entries + re.findall(r'href="(/assets/[^"]+)"', index):
        require(
            path.startswith("/assets/")
            and ".." not in path
            and (root / path[1:]).is_file(),
            "Unexpected asset path",
        )
    require(
        any(
            any(
                ("frontend-version:" + target + quote).encode() in p.read_bytes()
                for quote in ("`", chr(34), chr(39))
            )
            for p in (root / path[1:] for path in entries)
        ),
        "Version mismatch",
    )


class Installation:
    def __init__(self, root):
        self.lock_fds = ()
        self.expected_key = None
        self.owner = None
        self.local_parents = None
        self.root = root
        self.repo = root / "source"
        self.live = root / "live"
        self.config = read(root / "config.json")
        self.profile = Path(self.config["home"]) / "userdata"
        self.env = {
            "HOME": str(Path.home()),
            "PATH": self.config["path"],
            "LANG": "C.UTF-8",
            "CI": "true",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_COMMITTER_NAME": "T3 Code Living Front-end",
            "GIT_COMMITTER_EMAIL": "living-frontend@example.invalid",
        }

    @contextlib.contextmanager
    def transaction(self):
        with (self.root / "transaction.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True

    @contextlib.contextmanager
    def command_lock(self, read_only=False):
        with (self.root / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH if read_only else fcntl.LOCK_EX)
            self.lock_fds = (lock.fileno(),)
            try:
                if not read_only:
                    self.place_hook()
                yield
            finally:
                self.lock_fds = ()

    def command(self, cwd, *args, **env):
        return subprocess.check_output(
            args, cwd=cwd, env={**self.env, **env}, text=True, pass_fds=self.lock_fds
        ).strip()

    def git(self, *args, cwd=None):
        return self.command(cwd or self.repo, self.config["git"], *args)

    def running(self, pid):
        runtime = read(self.profile / "server-runtime.json")
        require(
            runtime["pid"] == pid and self.host() == self.config["host"],
            "Wrong workflow host",
        )
        os.kill(pid, 0)
        return release(runtime["serverVersion"])

    def host(self):
        return (self.profile / "environment-id").read_text().strip()

    def resolve(self, target, reuse=False):
        release(target)
        ref = "refs/frontend/releases/" + target
        tag = "refs/tags/v" + target
        pinned = self.git("for-each-ref", "--format=%(objectname)", ref)
        if reuse and pinned:
            return pinned
        self.git("fetch", "--depth=1", "--no-tags", UPSTREAM, tag)
        sha = self.git("rev-parse", "FETCH_HEAD^{commit}")
        require(not pinned or pinned == sha, "Moved release tag")
        require(target != FIRST or sha == PIN, "Unexpected initial release")
        self.git("update-ref", ref, sha)
        return sha

    def snapshot(self):
        baseline = read(self.root / "baseline.json")
        require(
            not self.git("status", "--porcelain"), "Commit your edits before preparing"
        )
        if self.git("branch", "--show-current") != baseline["branch"]:
            require(
                self.git("rev-parse", "HEAD") == baseline.get("previous")
                and self.git("rev-parse", "refs/heads/" + baseline["branch"])
                == baseline["tip"],
                "Commit edits and select " + baseline["branch"],
            )
            return baseline
        tip = self.git("rev-parse", "HEAD")
        self.git("merge-base", "--is-ancestor", baseline["tip"], tip)
        require(
            not self.git("rev-list", "--merges", baseline["base"] + ".." + tip),
            "Linear history required",
        )
        return {**baseline, "tip": tip}

    def replay(self, job):
        # A fresh directory leaves interrupted attempts and conflicts available for inspection.
        tree = self.root / ("work-" + uuid.uuid4().hex)
        self.git("worktree", "add", "--detach", str(tree), job["tip"])
        try:
            try:
                self.git(
                    "-c",
                    "rebase.updateRefs=false",
                    "rebase",
                    "--onto",
                    job["base"],
                    job["old"],
                    cwd=tree,
                )
            except subprocess.CalledProcessError:
                from update_replay import resolve_reviewed_conflicts

                if not resolve_reviewed_conflicts(self, tree):
                    raise
        except subprocess.CalledProcessError:
            save(self.root / ("conflict-" + tree.name), {"key": job["key"]})
            print(
                "Inspect",
                tree,
                self.git("diff", "--name-only", "--diff-filter=U", cwd=tree),
                file=sys.stderr,
            )
            raise
        return self.record_series(job, tree)

    def accept_resolution(self, tree):
        tree = tree.resolve()
        require(
            tree.parent == self.root and re.fullmatch("work-[0-9a-f]{32}", tree.name),
            "Unknown conflict directory",
        )
        key = read(self.root / ("conflict-" + tree.name))["key"]
        file = self.root / ("job-" + key)
        job = read(file)
        require(
            job["done"] == ["resolve"] and self.snapshot()["tip"] == job["tip"],
            "Candidate or source changed",
        )
        require(
            not self.git("status", "--porcelain", cwd=tree)
            and not self.git("branch", "--show-current", cwd=tree),
            "Finish the detached rebase first",
        )
        for state in ("rebase-merge", "rebase-apply"):
            require(
                not Path(
                    self.git(
                        "rev-parse",
                        "--path-format=absolute",
                        "--git-path",
                        state,
                        cwd=tree,
                    )
                ).exists(),
                "Rebase still active",
            )
        job.update(self.record_series(job, tree))
        job["done"].append("rebase")
        save(file, job)

    def record_series(self, job, tree):
        commit = self.git("rev-parse", "HEAD", cwd=tree)
        self.git("merge-base", "--is-ancestor", job["base"], commit)
        require(
            not self.git("rev-list", "--merges", job["base"] + ".." + commit),
            "Nonlinear candidate",
        )
        old, new = job["old"] + ".." + job["tip"], job["base"] + ".." + commit
        diff = self.git("range-diff", "--no-color", old, new)
        print(diff, file=sys.stderr)
        require(
            self.git("rev-list", "--count", old)
            == self.git("rev-list", "--count", new),
            "Lost customization",
        )
        for file, needle in [
            ("bootstrap.ts", "beforeMain()"),
            ("main.tsx", "<FrontendHealth"),
            ("components/desktopUpdate.logic.ts", "await prepare("),
            ("components/sidebar/useUpdateEverything.ts", "await prepare("),
            ("fork.ts", "getUpdateState()"),
            ("forkRun.ts", "workflowRun("),
            ("lib/bootError.ts", "bridge && import.meta.env.PROD"),
        ]:
            require(
                needle in (tree / "apps/web/src" / file).read_text(),
                "Missing integration in " + file,
            )
        self.git("update-ref", "refs/frontend/candidates/" + job["key"], commit)
        return {"tree": str(tree), "commit": commit}

    def build_step(self, phase, job):
        tree = Path(job["tree"])
        web = tree / "apps/web"
        require(
            self.git("rev-parse", "HEAD", cwd=tree) == job["commit"]
            and not self.git("status", "--porcelain", cwd=tree),
            "Candidate source changed",
        )
        local_bin = tree / "node_modules/.bin"
        local_vp = local_bin / "vp"

        def run(cwd, *args, **env):
            subprocess.run(
                args,
                cwd=cwd,
                env={**self.env, **env},
                stdout=sys.stderr,
                stderr=sys.stderr,
                pass_fds=self.lock_fds,
                check=True,
            )

        if phase == "check":
            run(tree, self.config["vp"], "i")
        if phase in ("check", "build"):
            # The bootstrap CLI can require a different core than this release pins.
            require(
                local_vp.is_file() and os.access(local_vp, os.X_OK),
                "Missing executable node_modules/.bin/vp after installation",
            )
            env_path = str(local_bin) + os.pathsep + self.env["PATH"]
            if phase == "check":
                run(tree, local_vp, "run", "check", PATH=env_path)
                return {}
            run(web, local_vp, "build", APP_VERSION=job["target"], PATH=env_path)
            validate(web / "dist", job["target"])
            return {"digest": digest(web / "dist")}
        if phase == "verify":
            validate(web / "dist", job["target"])
            require(digest(web / "dist") == job["digest"], "Damaged build")
        return {}

    def live_marker(self):
        return (
            read(self.live / "frontend.json")
            if self.live.exists()
            else {"generation": "initial"}
        )

    def stage(self, source, generation):
        new = self.root / ("swap-" + generation)
        if new.exists():
            shutil.rmtree(new)
        shutil.copytree(source, new, symlinks=True)
        return new

    def stamp(self, index):
        if self.live.exists():
            stamp = max(time.time(), (self.live / "index.html").stat().st_mtime + 1)
            os.utime(index, (stamp, stamp))

    def publish(self, job, guard, generation=None):
        source = Path(job["tree"]) / "apps/web/dist"
        generation = generation or uuid.uuid4().hex
        new = self.stage(source, generation)
        require(digest(new) == job["digest"], "Damaged candidate")
        marker = {
            "target": job["target"],
            "generation": generation,
            "key": job["key"],
        }
        save(new / "frontend.json", marker)
        index = new / "index.html"
        html = index.read_text()
        require("<head>" in html, "Missing head")
        index.write_text(
            html.replace(
                "<head>",
                '<head><meta name="frontend-v1" data-host="'
                + self.config["host"]
                + '" content="'
                + marker["generation"]
                + '">',
                1,
            )
        )
        self.stamp(index)
        save(
            self.root / (marker["generation"] + ".json"),
            {
                **job,
                "published": digest(new),
                **({"by": self.owner} if self.owner else {}),
            },
        )
        self.change_live(new, guard)
        return marker

    def change_live(self, new, guard):
        from transaction import reconcile

        reconcile(self)
        guard()
        if self.live.exists():
            self.swap(new)
        else:
            new.rename(self.live)
            self.place_hook()
        reconcile(self)

    def swap(self, new):
        """Put a new build live. No backup may ever hold the hook, even after a crash."""
        (self.live / HOOK).unlink(missing_ok=True)
        try:
            exchange(self.live, new)
        finally:
            self.place_hook()

    def place_hook(self):
        """Copy the installation's hook beside the live build if it is not there."""
        try:
            if (
                (self.root / HOOK).is_file()
                and self.live.is_dir()
                and not (self.live / HOOK).exists()
            ):
                self.write_private(self.live / HOOK, (self.root / HOOK).read_text())
        except OSError as error:
            # The build is already live. The next command tries again.
            print(
                "Could not place the update hook:",
                failure_reason(error),
                file=sys.stderr,
            )

    def find_hook(self):
        """Ask the running T3 for this workflow's private hook. Never print it."""
        require(self.host() == self.config["host"], "Wrong workflow host")
        t3 = shutil.which("t3", path=self.config["path"])
        require(t3, "The t3 command is not on the saved PATH")
        result = subprocess.run(
            [t3, "workflow", "hooks", "--base-dir", self.config["home"], "--json"],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=True,
        )
        rows = [
            tuple(row.get(key) for key in ("workflow", "name", "path"))
            for row in json.loads(result.stdout)
            if isinstance(row, dict)
        ]
        paths = [
            path for *owner, path in rows if owner == ["frontend-v1", "update"]
        ]
        require(
            len(paths) == 1
            and isinstance(paths[0], str)
            and re.fullmatch(
                r"/api/hooks/wf-frontend-v1\.update/[\w-]+", paths[0], re.A
            ),
            "T3 lists no usable frontend-v1 update hook",
        )
        hook = {"host": self.config["host"], "path": paths[0]}
        # Hooks of other frontend-* workflows, for features a layer adds.
        hooks = {}
        for workflow, name, path in rows:
            if (
                all(isinstance(part, str) for part in (workflow, name, path))
                and workflow != "frontend-v1"
                and re.fullmatch(r"frontend-[\w-]+", workflow, re.A)
                and re.fullmatch(r"[\w-]+", name, re.A)
                and re.fullmatch(
                    rf"/api/hooks/wf-{workflow}\.{name}/[\w-]+", path, re.A
                )
            ):
                hooks[f"{workflow}/{name}"] = path
        return hook | {"hooks": hooks} if hooks else hook

    def save_hook(self, hook):
        self.write_private(self.root / HOOK, json.dumps(hook))
        if self.live.is_dir():
            self.write_private(self.live / HOOK, json.dumps(hook))

    def write_private(self, path, text):
        tmp = self.root / ("." + uuid.uuid4().hex)
        with open(
            os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as file:
            file.write(text)
        tmp.replace(path)

    def refresh_hook(self):
        try:
            hook = self.find_hook()
        except (
            OSError,
            ValueError,
            AttributeError,
            TypeError,
            subprocess.SubprocessError,
        ) as error:
            hook = None
            print(
                "Could not read the update hook:",
                failure_reason(error),
                "Run the link action after fixing this, or paste the hook in Settings → App.",
                file=sys.stderr,
            )
        if hook:
            self.save_hook(hook)

    def publish_with_hook(self, action):
        self.refresh_hook()
        self.local(action)
        self.place_hook()

    def confirm(self, marker, failed=False, verify_only=False):
        from transaction import reconcile

        record = read(self.root / (marker["generation"] + ".json"))
        intact = digest(self.live) == record["published"]
        if verify_only and intact:
            return marker
        if failed or not intact:
            reconcile(self, failure=True, intact=intact)
            if not failed:
                raise Refusal("Live files changed")
            return marker
        require(not reconcile(self, intact=True), "Startup failure already recorded")
        baseline = self.root / "baseline.json"
        if (
            not record.get("distribution")
            and not record.get("rollback")
            and read(baseline)["tip"] != record["commit"]
        ):
            require(self.snapshot()["tip"] == record["tip"], "Source advanced")
            branch = (
                read(baseline)["branch"]
                if record["tip"] == record["commit"]
                else "custom-" + marker["generation"]
            )
            if branch != read(baseline)["branch"]:
                ref = "refs/heads/" + branch
                if self.git("branch", "--list", branch):
                    require(
                        self.git("rev-parse", ref) == record["commit"],
                        "Candidate branch changed",
                    )
                else:
                    self.git("branch", branch, record["commit"])
            save(
                baseline,
                {
                    "branch": branch,
                    "base": record["base"],
                    "tip": record["commit"],
                    "previous": self.git("rev-parse", "HEAD"),
                },
            )
        save(self.root / ("healthy-" + marker["generation"]), marker)
        reconcile(self, intact=True)
        return marker

    def probe_source(self, req, guard):
        target = req["target"]
        base_reply = {**req, "mode": "source", "distribution": None}
        if not is_stable(target):
            return {
                **base_reply,
                "ok": False,
                "status": "unsupported",
                "code": "nightly_not_supported",
                "step": "release channel",
                "detail": f"Nightly desktop release {target} is not supported on a custom frontend.",
            }
        try:
            snapshot = self.snapshot()
        except ValueError as error:
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "source_not_ready",
                "step": "source checkout",
                "detail": str(error),
            }
        except (OSError, subprocess.CalledProcessError):
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "source_unavailable",
                "step": "source checkout",
                "detail": "Could not inspect the local custom frontend source checkout.",
            }
        ref = "refs/frontend/releases/" + target
        tag = "refs/tags/v" + target
        pinned = self.git("for-each-ref", "--format=%(objectname)", ref)
        try:
            listed = self.git("ls-remote", "--tags", UPSTREAM, tag)
        except (OSError, subprocess.CalledProcessError):
            return {
                **base_reply,
                "ok": False,
                "status": "offline",
                "code": "network_unavailable",
                "step": "upstream release lookup",
                "detail": "Could not reach upstream release tags. Check your network connection and retry.",
            }
        sha = None
        for line in listed.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == tag:
                sha = parts[0]
                break
        if not sha:
            return {
                **base_reply,
                "ok": False,
                "status": "pending",
                "code": "release_not_published",
                "step": "upstream release lookup",
                "detail": f"No published stable tag for {target} yet.",
            }
        if not re.fullmatch("[0-9a-f]{40}", sha):
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "invalid_release_tag",
                "step": "upstream release lookup",
                "detail": f"Upstream tag for {target} returned an invalid commit hash.",
            }
        if pinned and pinned != sha:
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "moved_release_tag",
                "step": "upstream release lookup",
                "detail": f"Upstream release tag for {target} moved unexpectedly.",
            }
        if target == FIRST and sha != PIN:
            return {
                **base_reply,
                "ok": False,
                "status": "error",
                "code": "unexpected_initial_release",
                "step": "upstream release lookup",
                "detail": f"Upstream tag for {target} does not match the pinned commit.",
            }
        guard()
        return {
            **base_reply,
            "ok": True,
            "status": "ready",
            "code": "ready",
            "step": None,
            "base": sha,
            "tip": snapshot["tip"],
            "recipe": RECIPE,
            "detail": None,
        }

    def step(self, phase, req, pid):
        action = req["action"]
        target = release(req["target"])
        require(
            str(uuid.UUID(req["id"])) == req["id"]
            and req["host"] == self.config["host"],
            "Invalid request",
        )
        fields = {"id", "target", "action", "host", "generation"}
        verify_only = phase == action == "failed" and req.get("verifyOnly") is True
        if verify_only:
            fields.add("verifyOnly")
        require(set(req) == fields, "Unexpected fields")
        marker = self.live_marker()

        def guard():
            current = self.running(pid)
            require(
                self.live_marker()["generation"] == req["generation"],
                "Stale publication",
            )
            require(
                action in ("prepare", "probe") or target == current,
                "Wrong desktop version",
            )

        if (
            action == "activate"
            and marker["generation"] != req["generation"]
            and marker.get("target") == target
        ):
            require(self.running(pid) == target, "Wrong desktop version")
            return marker
        guard()
        if phase == action == "probe":
            if self.config.get("distribution"):
                import distribution

                return distribution.probe(self, req, guard)
            return self.probe_source(req, guard)
        if phase == action and action in ("healthy", "failed"):
            require(marker["target"] == target, "Wrong build")
            return self.confirm(marker, failed=action == "failed", verify_only=verify_only)
        require(action in ("prepare", "activate"), "Invalid phase")
        if self.config.get("distribution"):
            import distribution

            return distribution.step(self, phase, req, guard)
        snapshot = self.snapshot()
        request = self.root / ("run-" + req["id"])
        if phase == "resolve":
            base = self.resolve(target, reuse=action == "activate")
            key = hashlib.sha256(
                json.dumps([target, base, snapshot, RECIPE], sort_keys=True).encode()
            ).hexdigest()
            save(request, {"key": key, "request": req, "snapshot": snapshot})
            file = self.root / ("job-" + key)
            if not file.exists():
                save(
                    file,
                    {
                        "key": key,
                        "base": base,
                        "tip": snapshot["tip"],
                        "old": snapshot["base"],
                        "target": target,
                        "recipe": RECIPE,
                        "done": ["resolve"],
                    },
                )
        state = read(request)
        require(
            state["snapshot"] == snapshot and state["request"] == req,
            "Request or source changed",
        )
        file = self.root / ("job-" + state["key"])
        job = read(file)
        if phase == "resolve" and "build" in job["done"]:
            dist = Path(job["tree"]) / "apps/web/dist"
            if not dist.is_dir() or digest(dist) != job["digest"]:
                job["done"] = STEPS[:3]
                save(file, job)
        if phase == "activate":
            require(
                action == "activate" and job["done"] == STEPS, "Unverified activation"
            )

            def publish_guard():
                require(self.snapshot() == snapshot, "Source changed")
                guard()

            return self.publish(job, publish_guard)
        if phase not in job["done"] or phase == "verify":
            require(
                job["done"][: STEPS.index(phase)] == STEPS[: STEPS.index(phase)],
                "Missing phase",
            )
            job.update(
                self.replay(job) if phase == "rebase" else self.build_step(phase, job)
            )
            job["done"] = STEPS[: STEPS.index(phase) + 1]
            save(file, job)
        guard()
        require(self.snapshot() == snapshot, "Source changed")
        return {
            **req,
            **{
                k: job[k]
                for k in ("tip", "base", "recipe", "digest", "commit")
                if k in job
            },
        }

    def setup(self, project=None):
        if not self.repo.exists():
            self.repo.mkdir()
        if not (self.repo / ".git").exists():
            self.git("init", "-b", "custom")
        if not (self.root / "baseline.json").exists():
            from layers import assemble

            baseline = assemble(self, project or HERE)
            if not self.git("branch", "--list", "custom"):
                self.git("switch", "-c", "custom", baseline["tip"])
            require(
                self.git("rev-parse", "HEAD") == baseline["tip"]
                and self.git("branch", "--show-current") == "custom"
                and not self.git("status", "--porcelain"),
                "Inspect existing source before retrying setup",
            )
            save(self.root / "baseline.json", baseline)
        print("Source:", self.repo, "\nApproved folder:", self.live)

    def workflow(self, folder):
        folder.mkdir(exist_ok=True, parents=True)
        path = folder / "frontend-v1.ts"
        runner = [sys.executable, str(HERE / "starter.py"), str(self.root), "step"]
        script = (
            (HERE / "workflow.ts").read_text().replace("__RUNNER__", json.dumps(runner))
        )
        require(
            not path.exists()
            or path.read_text() in (script, script.replace('  failed: ["failed"],\n', "")),
            "Existing workflow differs",
        )
        path.write_text(script)
        print("Workflow:", path)

    def restore(self, copy, old, generation, marker, pid):
        gen = old["generation"]
        record = read(self.root / (gen + ".json"))
        require(digest(copy) == record["published"], "Damaged backup")
        new = self.stage(copy, generation)
        restored = {**old, "generation": generation}
        save(new / "frontend.json", restored)
        index = new / "index.html"
        html = (copy / "index.html").read_text().replace(
            'content="' + gen + '"', 'content="' + generation + '"', 1
        )
        index.write_text(html)
        self.stamp(index)
        # Compare every copied file with the predecessor, except the two generation edits.
        expected = digest(copy, {
            copy / "frontend.json": json.dumps(restored, sort_keys=True).encode(),
            copy / "index.html": html.encode(),
        })
        require(digest(new) == expected, "Restore differs from predecessor")
        record.pop("by", None)
        save(
            self.root / (generation + ".json"),
            {**record, "published": expected, "rollback": True},
        )

        def guard():
            require(
                self.running(pid) == old["target"] and self.live_marker() == marker,
                "Desktop changed",
            )

        self.change_live(new, guard)

    def local(self, action):
        pid = read(self.profile / "server-runtime.json")["pid"]
        target = self.running(pid)
        marker = self.live_marker()
        if action == "rollback":
            for copy in sorted(
                self.root.glob("swap-*"), key=lambda p: p.stat().st_ctime, reverse=True
            ):
                if not (copy / "frontend.json").is_file():
                    continue
                old = read(copy / "frontend.json")
                gen = old["generation"]
                if (
                    old["target"] != target
                    or not (self.root / ("healthy-" + gen)).exists()
                ):
                    continue
                if digest(copy) != read(self.root / (gen + ".json"))["published"]:
                    continue
                self.restore(copy, old, uuid.uuid4().hex, marker, pid)
                return
            raise Refusal("No compatible healthy backup. Restore Bundled Frontend.")
        req = {
            "action": "activate",
            "id": str(uuid.uuid4()),
            "generation": marker["generation"],
            "host": self.host(),
            "target": target,
        }
        for phase in [*STEPS, "activate"]:
            print(phase, flush=True)
            self.step(phase, req, pid)


def main(root, action, *args):
    require(sys.version_info >= (3, 11), "Use Python 3.11 or newer")
    os.umask(0o077)
    root = Path(root).expanduser().resolve()
    if action in ("init", "subscribe"):
        home = Path(args[0]).expanduser().resolve()
        host = (home / "userdata/environment-id").read_text().strip()
        require(str(uuid.UUID(host)) == host, "Invalid local environment")
        tools = {name: shutil.which(name) for name in ("vp", "git")}
        if action == "subscribe":
            from distribution import release_config

            tools = release_config(*args[1:])
        else:
            require(all(tools.values()), "Install Git and Vite+")
        root.mkdir(parents=True)
        save(
            root / "config.json",
            {"home": str(home), "path": os.environ["PATH"], "host": host, **tools},
        )
    install = Installation(root)
    read_only = action == "step" and bool(args) and args[0] == "probe"
    writer = action in ("publish", "rollback") or (
        action == "step" and args[0] == "activate"
    )
    with contextlib.ExitStack() as locks:
        if writer:
            require(locks.enter_context(install.transaction()), "Another publication is in progress")
        locks.enter_context(install.command_lock(read_only))
        if action == "subscribe":
            print("Release folder:", install.live)
        elif action == "releases":
            from distribution import release_config

            install.config.pop("private_gh", None)
            if args == ("off",):
                require(
                    "git" in install.config, "This installation has no source checkout"
                )
                install.config.pop("distribution", None)
            else:
                install.config.update(release_config(*args))
            save(root / "config.json", install.config)
        elif action in ("init", "setup"):
            install.setup()
        elif action == "accept-resolution":
            install.accept_resolution(Path(args[0]))
        elif action == "workflow":
            install.workflow(Path(args[0]).expanduser())
        elif action == "step":
            phase, body, pid = args
            with (root / "build.log").open("a") as log:
                os.dup2(log.fileno(), 2)
                request = json.loads(body)

                def progress(label, **failure):
                    # A preparation has no progress view, but its dialog needs the reason.
                    actions = ("activate", "prepare") if failure else ("activate",)
                    if (
                        request.get("action") in actions
                        and install.live.exists()
                        and request.get("generation")
                        == install.live_marker()["generation"]
                        and request.get("host") == install.config["host"]
                        and str(uuid.UUID(request["id"])) == request["id"]
                    ):
                        install.write_private(
                            install.live / "frontend-progress.json",
                            json.dumps({"phase": label, "id": request["id"], **failure}),
                        )

                progress(phase)
                try:
                    print(json.dumps(install.step(phase, request, int(pid))))
                except Exception as error:
                    progress("failed", step=phase, reason=failure_reason(error))
                    raise
        elif action in ("publish", "rollback"):
            if action == "publish":
                install.owner = install_owner()
            if action == "publish" and os.getenv("FRONTEND_INSTALL_KEY"):
                require(
                    install.config.get("distribution"), "Select a release subscription"
                )
                install.expected_key = os.environ["FRONTEND_INSTALL_KEY"]
            install.publish_with_hook(action)
        elif action == "link":
            require(install.live.is_dir(), "Publish a frontend first")
            install.save_hook(install.find_hook())
            print("Update hook saved. Reload T3 to use it.")
        elif action == "branch":
            print(read(root / "baseline.json")["branch"])
        else:
            raise ValueError(
                "Expected init, subscribe, releases, setup, workflow, publish, link, branch, accept-resolution or rollback"
            )


if __name__ == "__main__":
    # The workflow runs this file directly. Modules that import starter must share its classes.
    sys.modules["starter"] = sys.modules["__main__"]
    main(*sys.argv[1:])
