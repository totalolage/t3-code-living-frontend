"""Resolve pinned parent layers and assemble their Git history without touching the user's index."""

import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import starter
from starter import Refusal, read, require, save


def slug(name):
    require(
        isinstance(name, str)
        and re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_-][A-Za-z0-9._-]*", name),
        "Expected GitHub owner/repository",
    )
    return name


def safe(root, name):
    file = root
    for part in name.split("/"):
        require(part not in ("", ".", "..", ".git"), "Invalid layer path")
        file = file / part
        require(not file.is_symlink(), "Unexpected symlink in layer")
    return file


def manifest(root):
    # A deliberately small block-style YAML grammar with no implicit tags or includes.
    lines = safe(root, "frontend.yaml").read_text().splitlines()
    require(len(lines) >= 2 and lines[0].startswith("extends: "), "Missing extends")
    parent = lines[0].removeprefix("extends: ")
    require(
        lines[1] == ("patches:" if lines[2:] else "patches: []"),
        "Expected patches list",
    )
    patches = []
    for line in lines[2:]:
        require(
            re.fullmatch(r"  - (?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_.-]+[.]patch", line),
            "Invalid patch line",
        )
        name = line[4:]
        require(name not in patches, "Duplicate patch")
        safe(root, name)
        patches.append(name)
    return dict(extends=None if parent == "null" else slug(parent), patches=patches)


def lock(root):
    entries = read(safe(root, "frontend.lock"))
    require(isinstance(entries, list) and len(entries) <= 16, "Invalid parent chain")
    seen = set()
    for entry in entries:
        require(
            set(entry) == {"repo", "revision"}
            and re.fullmatch("[a-f0-9]{40}", entry["revision"]),
            "Invalid pin",
        )
        name = slug(entry["repo"]).lower()
        require(name not in seen, "Cyclic parent chain")
        seen.add(name)
    return entries


def local_parents(options):
    parents = {}
    for option in options:
        name, _, path = option.partition("=")
        name = slug(name).lower()
        require(path, "Expected --parent OWNER/REPO=PATH")
        require(name not in parents, f"Duplicate local parent: {name}")
        parents[name] = Path(path).expanduser().resolve()
    return parents


def fetch(repo, ref, dest, *, parents=None):
    # No parent code runs during discovery. The release builder later executes the trusted UI.
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(dest), *args], env=env, timeout=120, text=True
        ).strip()

    dest.mkdir()
    git("init", "-q")
    # Background maintenance would race the removal of this temporary checkout.
    git("config", "maintenance.auto", "false")
    source = f"https://github.com/{slug(repo)}.git"
    local = (parents or {}).get(repo.lower())
    if local:
        require((local / ".git").exists(), f"Expected a local checkout for {repo}")
        env["GIT_NO_LAZY_FETCH"] = "1"
        require(
            not git("-C", local, "status", "--porcelain", "--untracked-files=all"),
            f"Dirty local parent: {repo}",
        )
        source = str(local)
    try:
        target = "HEAD" if local and ref == "refs/heads/main" else ref
        git("fetch", "-q", "--depth=1", "--no-tags", source, target)
    except subprocess.CalledProcessError:
        if local:
            raise Refusal(f"Cannot fetch {target} from local parent {repo}") from None
        raise
    revision = git("rev-parse", "FETCH_HEAD^{commit}")
    require(ref == "refs/heads/main" or revision == ref, "Wrong parent revision")
    git("checkout", "-q", "--detach", revision)
    return revision


@contextlib.contextmanager
def chain(project, *, latest=False, parents=None):
    """The direct parent's lock determines all transitive revisions."""
    with tempfile.TemporaryDirectory() as tmp:
        nodes = [project]
        parent = manifest(project)["extends"]
        pins = [] if latest else lock(project)
        if latest and parent:
            dest = Path(tmp) / "0"
            rev = fetch(parent, "refs/heads/main", dest, parents=parents)
            pins = [dict(repo=parent, revision=rev), *lock(dest)]
        require(len(pins) <= 16, "Too many layers")
        seen = set()
        for idx, pin in enumerate(pins):
            require(
                parent == pin["repo"] and parent.lower() not in seen,
                "Inconsistent parent chain",
            )
            seen.add(parent.lower())
            dest = Path(tmp) / str(idx)
            if not (latest and idx == 0):
                fetch(parent, pin["revision"], dest, parents=parents)
            require(lock(dest) == pins[idx + 1 :], "Transitive lock mismatch")
            nodes.append(dest)
            parent = manifest(dest)["extends"]
        require(parent is None, "Missing parent pin")
        for name in parents or ():
            require(name in seen, f"Local parent is not in the chain: {name}")
        yield pins, list(reversed(nodes))


def refresh(project):
    if not manifest(project)["extends"]:
        return False
    with chain(project, latest=True) as (pins, _):
        file = safe(project, "frontend.lock")
        if file.exists() and lock(project) == pins:
            return False
        save(file, pins)
        return True


BASE = "frontend.base.json"


def editing_base(root):
    path = safe(root, BASE)
    if path.exists():
        return read(path)
    return dict(version=starter.FIRST, sha=starter.PIN)


def fingerprint(project):
    spec = manifest(project)
    h = hashlib.sha256(json.dumps([spec, lock(project)], sort_keys=True).encode())
    if not spec["extends"]:
        h.update(json.dumps(editing_base(project), sort_keys=True).encode())
        h.update(safe(project, "integration.patch").read_bytes())
        for module in sorted(safe(project, "frontend").glob("*.ts")):
            h.update(module.name.encode())
            h.update(module.read_bytes())
    for name in spec["patches"]:
        h.update(hashlib.sha256(safe(project, name).read_bytes()).digest())
    return h.hexdigest()


def assemble(install, project):
    """Build the full series in a throwaway index. Only check out a complete series."""
    with (
        chain(project, parents=install.local_parents) as (pins, nodes),
        tempfile.TemporaryDirectory() as tmp,
    ):

        def git(*args):
            return install.command(
                install.repo,
                install.config["git"],
                *args,
                GIT_INDEX_FILE=str(Path(tmp) / "index"),
                GIT_AUTHOR_NAME="Living Front-end",
                GIT_AUTHOR_EMAIL="living-frontend@example.invalid",
                GIT_AUTHOR_DATE=date,
                GIT_COMMITTER_DATE=date,
            )

        root = nodes[0]
        editing = editing_base(root)
        base = install.resolve(editing["version"])
        require(base == editing["sha"], "Unexpected editing base")
        date = install.git("show", "-s", "--format=%cI", base)
        git("read-tree", base)
        git("apply", "--cached", str(safe(root, "integration.patch")))
        modules = safe(root, "frontend")
        for module in sorted(modules.glob("*.ts")):
            require(
                module.is_file() and not module.is_symlink(), "Invalid updater module"
            )
            blob = git("hash-object", "-w", str(module))
            git(
                "update-index",
                "--add",
                "--cacheinfo",
                f"100644,{blob},apps/web/src/{module.name}",
            )

        def commit(parent, message):
            return git("commit-tree", git("write-tree"), "-p", parent, "-m", message)

        tip = commit(base, "Integrate the local frontend workflow")
        for node in nodes:
            inherited = tip
            for name in manifest(node)["patches"]:
                patch = safe(node, name)
                if patch.stat().st_size:
                    try:
                        git("apply", "--cached", "--binary", str(patch))
                    except subprocess.CalledProcessError as error:
                        raise ValueError(f"Layer conflict applying {name}") from error
                    tip = commit(tip, "Apply frontend patch " + name)
        return dict(
            branch="custom",
            version=editing["version"],
            base=base,
            tip=tip,
            inherited=inherited,
            parents=pins,
            fingerprint=fingerprint(project),
        )
