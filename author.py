"""Work only on the last layer of a pinned implementation."""

import argparse
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import layers
import toolkit
from starter import Installation, Refusal, read, require, save


def git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def init(project, parent):
    layers.slug(parent)
    require(
        not project.exists() or not any(project.iterdir()), "Choose an empty directory"
    )
    project.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=project.parent) as tmp:
        staged = Path(tmp) / "implementation"
        staged.mkdir()
        scaffold(staged, parent)
        staged.rename(project)
    print("New implementation:", project)


def scaffold(project, parent):
    (project / "frontend.yaml").write_text(
        f"extends: {parent}\npatches:\n  - patches/local.patch\n"
    )
    with layers.chain(project, latest=True) as (pins, nodes):
        save(project / "frontend.lock", pins)
        parent_root = nodes[-2]
        toolkit.apply(project, toolkit.files(parent_root))
        for name in ("t3-frontend", "LICENSE", ".gitignore", ".gitattributes"):
            shutil.copy2(layers.safe(parent_root, name), project / name)
        workflows = project / ".github/workflows"
        workflows.mkdir(parents=True)
        source = (
            "callers"
            if not layers.manifest(parent_root)["extends"]
            else ".github/workflows"
        )
        for name in ("frontend-parent.yml", "frontend-release.yml"):
            shutil.copy2(
                layers.safe(parent_root, source + "/" + name), workflows / name
            )
        pr_workflow = layers.safe(parent_root, source + "/frontend-pr.yml")
        if pr_workflow.exists():
            shutil.copy2(pr_workflow, workflows / "frontend-pr.yml")
    shutil.copy2(project / "LAYERS.md", project / "README.md")
    (project / "patches").mkdir()
    (project / "patches/local.patch").touch()
    git(project, "init", "-b", "main")
    git(project, "add", ".")
    git(project, "commit", "-m", f"Extend {parent}")


def workspace(project):
    slug = hashlib.sha256(os.fsencode(project)).hexdigest()[:16]
    return (
        Path.home()
        / ".local/share/t3-frontend-layers"
        / slug
        / layers.fingerprint(project)
    )


def installation(root):
    root.mkdir(parents=True, exist_ok=True)
    save(
        root / "config.json",
        dict(home=str(root), path=os.environ["PATH"], git="git"),
    )
    app = Installation(root)
    if "SSH_AUTH_SOCK" in os.environ:
        app.env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    return app


def materialize(project, parents=None):
    app = installation(workspace(project))
    app.local_parents = parents
    with contextlib.redirect_stdout(sys.stderr):
        app.setup(project)
    return app


def dev(project, port):
    if (
        "origin" in git(project, "remote").splitlines()
        and git(project, "branch", "--show-current") == "main"
    ):
        require(
            not git(project, "status", "--porcelain", "--untracked-files=all"),
            "Commit packaging edits before pulling",
        )
        git(project, "fetch", "origin", "main")
        if git(project, "rev-parse", "FETCH_HEAD") != git(project, "rev-parse", "HEAD"):
            root = workspace(project)
            baseline = root / "baseline.json"
            if baseline.exists() and (
                git(root / "source", "rev-parse", "HEAD") != read(baseline)["tip"]
                or git(
                    root / "source", "status", "--porcelain", "--untracked-files=all"
                )
            ):
                require(
                    layers.manifest(project)["patches"],
                    "Unpublished edits. Preserve your source changes before updating.",
                )
                patch, data = capture(project, root)
                require(
                    data == patch.read_bytes(),
                    "Unpublished edits. Run ./t3-frontend capture before integrating origin/main.",
                )
            git(project, "merge", "--ff-only", "FETCH_HEAD")
    app = materialize(project)
    local_bin = app.repo / "node_modules/.bin"
    if not (local_bin / "vp").is_file():
        subprocess.run(["vp", "i"], cwd=app.repo, check=True, env=app.env)
    print(f"Editing {app.repo} at http://127.0.0.1:{port}", flush=True)
    subprocess.run(
        [local_bin / "vp", "dev"],
        cwd=app.repo / "apps/web",
        check=True,
        env={
            **app.env,
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "T3CODE_WEB_SOURCEMAP": "false",
            "PATH": str(local_bin) + os.pathsep + app.env["PATH"],
        },
    )


def capture(project, root):
    files = layers.manifest(project)["patches"]
    require(files, "Capture requires a local patch")
    baseline = read(root / "baseline.json")
    require(
        baseline["fingerprint"] == layers.fingerprint(project),
        "Layer changed. Reconcile your work with the new checkout first.",
    )
    src = root / "source"
    git(src, "merge-base", "--is-ancestor", baseline["tip"], "HEAD")
    require(
        not git(src, "ls-files", "--others", "--exclude-standard"),
        "Stage new UI files explicitly with git add",
    )
    require(not git(src, "ls-files", "-u"), "Resolve conflicts first")
    with tempfile.TemporaryDirectory() as tmp:

        def index(*args):
            return subprocess.check_output(
                ["git", *args],
                cwd=src,
                env=dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index")),
            )

        # Include committed changes, staged additions, and tracked worktree edits.
        index("read-tree", git(src, "write-tree"))
        index("add", "-u")
        patch = layers.safe(project, files[-1])
        # Each nonempty patch contributes one commit to the assembled series.
        base = baseline["tip"] + ("^" if patch.stat().st_size else "")
        tree = index("write-tree")
        # A parent update can change blob IDs without changing any patch hunks.
        if tree == index("rev-parse", baseline["tip"] + "^{tree}"):
            data = patch.read_bytes()
        else:
            data = index(
                "diff",
                "--cached",
                "--no-ext-diff",
                "--no-renames",
                "--binary",
                "--full-index",
                base,
            )
        file = Path(tmp) / "check.patch"
        file.write_bytes(data)
        index("read-tree", base)
        if data:
            index("apply", "--cached", file)
        require(index("write-tree") == tree, "Captured patch failed replay")
    return patch, data


def publish(project, root, message):
    require(git(project, "branch", "--show-current") == "main", "Select main")
    require(
        not git(project, "status", "--porcelain", "--untracked-files=all"),
        "Commit or stash packaging edits first",
    )
    require(
        git(project, "ls-remote", "origin", "refs/heads/main").split()[0]
        == git(project, "rev-parse", "HEAD"),
        "Remote differs. Reconcile packaging changes before publishing.",
    )
    patch, data = capture(project, root)
    require(data != patch.read_bytes(), "No layer changes to publish")
    patch.write_bytes(data)
    git(project, "commit", "--only", "-m", message, "--", str(patch))
    git(project, "push", "origin", "HEAD:refs/heads/main")
    print("Published layer", git(project, "rev-parse", "HEAD"))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("init")
    create.add_argument("destination", type=Path)
    create.add_argument("--extends", required=True)
    sub.add_parser("dev").add_argument("--port", default=5733, type=int)
    sub.add_parser("capture")
    sub.add_parser("publish").add_argument(
        "-m", "--message", default="Update frontend customizations"
    )
    for action in ("source", "rebase", "replay", "test", "pin"):
        command = sub.add_parser(action)
        command.add_argument(
            "--parent", action="append", default=[], metavar="OWNER/REPO=PATH"
        )
        if action not in ("pin", "source"):
            command.add_argument("--version", required=action == "rebase")
        if action == "test":
            command.add_argument("--browser", nargs="+", action="extend", default=[])
    install = sub.add_parser("install")
    install.add_argument("--wait", type=Path, required=True, metavar="STATE_DIR")
    install.add_argument("--release", metavar="TAG")
    install.add_argument("--request", metavar="NAME")
    args = parser.parse_args()
    if args.action == "install" and (args.release is None) != (args.request is None):
        parser.error("--release and --request must be supplied together")
    project = Path.cwd()
    if args.action == "init":
        init(args.destination.resolve(), args.extends)
    elif args.action == "dev":
        dev(project, args.port)
    elif args.action == "capture":
        require(
            not git(project, "status", "--porcelain", "--untracked-files=all"),
            "Commit packaging edits first",
        )
        patch, data = capture(project, workspace(project))
        patch.write_bytes(data)
        print("Review and commit", patch)
    elif args.action == "source":
        print(materialize(project, layers.local_parents(args.parent)).repo)
    elif args.action == "publish":
        publish(project, workspace(project), args.message)
    else:
        import release

        try:
            if args.action == "install":
                state = args.wait.expanduser().resolve()
                if args.request is not None:
                    import transaction

                    result, code = transaction.install(state, args.release, args.request)
                    print(json.dumps(result))
                    if code:
                        raise SystemExit(code)
                    return
                release.install(project, state)
                return
            parents = layers.local_parents(args.parent)
            if args.action == "rebase":
                release.rebase(project, args.version, parents)
            elif args.action == "pin":
                release.pin(project, parents)
            else:
                prepare = release.editing_checkout if args.action == "test" else release.replay
                run, tree, result = prepare(project, args.version, parents)
                if args.action == "test":
                    release.test(project, run, tree, result, args.browser)
        except Refusal as error:
            parser.exit(1, f"{error}\n")
