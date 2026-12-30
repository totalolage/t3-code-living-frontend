"""Poll a public parent. Only trusted child code runs in plan and finish."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import ci_release as ci
import layers
import toolkit
import release

TITLE = "Frontend parent update failed"
LOCK = Path("frontend.lock")


def issue():
    return next(
        (
            item
            for item in ci.pages(f"repos/{ci.REPO}/issues?state=open&per_page=100")
            if item["title"] == TITLE
            and item["user"]["login"] == "github-actions[bot]"
            and "pull_request" not in item
        ),
        None,
    )


def close(opened, message):
    if opened:
        ci.gh("issue", "close", str(opened["number"]), "--comment", message)


def marker(key):
    return f"<!-- parent-update {ci.REV} {key} -->"


def matches(opened, key):
    return opened and (opened.get("body") or "").startswith(marker(key))


def report(opened, key, phase, detail):
    if not ci.current_main():
        return
    run = f"https://github.com/{ci.REPO}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    body = (
        f"{marker(key)}\nFailed during **{phase}** at `{ci.REV}`. [Diagnostics]({run})\n\n"
        f"Candidate: `{key}`\n\n"
    )
    if summary := ci.excerpt(detail[:2000], diagnostics_only=False):
        body += f"Untrusted diagnostics\n\n```text\n{summary}\n```\n\n"
    body += "Run Frontend parent updates manually on main to retry."
    args = ["edit", str(opened["number"])] if opened else ["create", "--title", TITLE]
    if label := os.getenv("IPD_LABEL"):
        args += ["--add-label" if opened else "--label", label]
    ci.gh("issue", *args, "--body", body)


def candidate():
    root = Path.cwd()
    if layers.manifest(root)["extends"] and layers.refresh(root):
        return LOCK.read_bytes()
    return None


def resolve(opened):
    try:
        return candidate()
    except Exception as error:
        # Git failures include random temporary checkout names in their command.
        if isinstance(error, subprocess.CalledProcessError):
            detail = f"Parent Git command failed with status {error.returncode}. See run logs."
        else:
            detail = f"{type(error).__name__}: {error}"
        key = "resolve-" + hashlib.sha256(detail.encode()).hexdigest()
        if (
            not matches(opened, key)
            or os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        ):
            report(opened, key, "parent resolution", detail)
        raise


def output(name, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
        print(f"{name}={value}", file=stream)


def plan():
    if not ci.current_main():
        return
    opened = issue()
    data = resolve(opened)
    if data is None:
        if opened and ci.current_main():
            close(opened, "No pending parent update on main.")
        return
    digest = hashlib.sha256(data).hexdigest()
    target = ci.latest_stable()
    if target not in ci.parent_targets():
        print(f"Waiting for parent to publish v{target} at the proposed revision.")
        return
    if os.environ["GITHUB_EVENT_NAME"] == "schedule" and matches(
        opened, f"{target} {digest}"
    ):
        return
    output("target", target)
    output("digest", digest)


def check(data):
    ci.st.require(
        data is not None
        and hashlib.sha256(data).hexdigest() == os.environ["LOCK_DIGEST"],
        "Parent changed during validation. Retry with the new candidate.",
    )


def diagnostic():
    path = ci.OUT / "status.json"
    if not path.exists():
        return
    status = ci.st.read(path)
    detail = [
        status["stage"],
        status.get("diagnostic", ""),
        *status.get("conflicts", [])[:5],
    ]
    output("diagnostic", json.dumps(detail)[:2000])


def managed_changes():
    previous = json.loads(
        subprocess.check_output(["git", "show", "HEAD:frontend.lock"])
    )
    proposed = layers.lock(Path.cwd())
    ci.st.require(
        previous and proposed and previous[0]["repo"] == proposed[0]["repo"],
        "Unexpected parent change",
    )
    data = LOCK.read_bytes()
    try:
        ci.st.save(LOCK, previous)
        return release.parent_edits(Path.cwd(), previous, proposed)
    finally:
        LOCK.write_bytes(data)


def validate():
    ci.stable_version(os.environ["TARGET"])
    check(candidate())
    toolkit.apply(Path.cwd(), managed_changes())


def commit(data, target):
    edits = managed_changes()
    edits["frontend.lock"] = data
    edits["frontend.validation.json"] = json.dumps(
        {"target": target, "sha256": hashlib.sha256(data).hexdigest()}
    ).encode()
    changes = {"additions": [], "deletions": []}
    for path, content in edits.items():
        if content is None:
            changes["deletions"].append({"path": path})
        else:
            changes["additions"].append(
                {"path": path, "contents": base64.b64encode(content).decode()}
            )
    query = """
    mutation($repo:String!, $head:GitObjectID!, $changes:FileChanges!) {
      createCommitOnBranch(input:{
        branch:{repositoryNameWithOwner:$repo, branchName:"main"},
        expectedHeadOid:$head,
        message:{headline:"Refresh frontend parent lock and updater"},
        fileChanges:$changes
      }) { commit { oid } }
    }
    """
    token = os.getenv("COMMIT_TOKEN")
    extra = {"token": token} if token else {}
    oid = ci.gh(
        "api",
        "graphql",
        "--input",
        "-",
        "--jq",
        ".data.createCommitOnBranch.commit.oid",
        payload=json.dumps(
            {
                "query": query,
                "variables": {"repo": ci.REPO, "head": ci.REV, "changes": changes},
            }
        ),
        **extra,
    )
    ci.st.require(oid and oid != "null", "No parent update commit returned")
    ci.gh(
        "workflow",
        "run",
        "frontend-release.yml",
        "--ref",
        "main",
        "-f",
        "version=" + target,
    )
    return oid


def finish():
    target = ci.stable_version(os.environ["TARGET"])
    if not ci.current_main():
        return
    opened = issue()
    data = resolve(opened)
    check(data)
    if os.environ["BUILD_RESULT"] != "success":
        report(
            opened,
            f"{target} {os.environ['LOCK_DIGEST']}",
            "stable build",
            os.getenv("DIAGNOSTIC") or "See the failed build step.",
        )
        return
    if target not in ci.parent_targets():
        return
    oid = commit(data, target)
    close(opened, f"Validated on v{target} and updated frontend.lock in {oid}.")


if __name__ == "__main__":
    {
        "plan": plan,
        "validate": validate,
        "diagnostic": diagnostic,
        "finish": finish,
    }[sys.argv[1]]()
