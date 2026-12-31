"""Recover a named installation by observing the generation under the command lock."""

import contextlib
import http.client
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import uuid

import distribution
from starter import (
    Installation,
    Refusal,
    digest,
    install_owner,
    is_stable,
    read,
    require,
    save,
)

EXITS = dict(live=0, refused=1, unconfirmed=3, broken=4, busy=5, running=5, restored=6)


class ReceiptError(Exception):
    pass


def receipt_path(root, name):
    encoded = "".join(
        chr(b) if b in b"abcdefghijklmnopqrstuvwxyz0123456789-_" else f"%{b:02X}"
        for b in name.encode()
    )
    return root / "requests" / (encoded + ".json")


def snapshot(name, release, owner):
    return dict(
        request=name,
        release=release,
        by=owner,
        before=None,
        candidate=None,
        restore=None,
        now=None,
        outcome="busy",
        replaced=False,
    )


def load(path):
    try:
        data = read(path)
        if (
            not isinstance(data, dict)
            or data.keys() != snapshot(None, None, None).keys()
            or not isinstance(data["release"], str)
            or not isinstance(data["replaced"], bool)
            or any(
                data[key] is not None and not isinstance(data[key], str)
                for key in ("before", "candidate", "restore", "now", "by")
            )
            or data["outcome"] not in EXITS
            or receipt_path(path.parent.parent, data["request"]) != path
        ):
            raise ReceiptError
        return data
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError) as error:
        raise ReceiptError from error


def update(path, data, **changes):
    result = data | changes
    try:
        save(path, result)
    except OSError as error:
        raise ReceiptError from error
    data.update(changes)


def current(app):
    try:
        app.live.stat()
    except FileNotFoundError:
        return None
    marker = read(app.live / "frontend.json")
    if (
        not isinstance(marker, dict)
        or not isinstance(marker.get("generation"), str)
        or not marker["generation"]
    ):
        raise ValueError("Unreadable live generation")
    return marker


def generation(marker):
    return marker["generation"] if marker else None


def tracking(data, marker):
    if data["candidate"]:
        return data["candidate"] == generation(marker)
    return marker and marker.get("key") == distribution.qualified_key(data["release"])


def restored(app, data):
    try:
        record = read(app.root / (data["restore"] + ".json"))
        return digest(app.live) == record["published"]
    except (OSError, ValueError, KeyError):
        return False


def reconcile(app, *, failure=False, intact=None):
    """Repair interrupted swaps before applying evidence or displacing the outgoing build."""
    marker = current(app)
    now = generation(marker)
    pending = []
    failed = False
    folder = app.root / "requests"
    try:
        paths = list(folder.iterdir())
    except FileNotFoundError:
        return False
    for path in paths:
        if path.suffix != ".json":
            continue
        try:
            data = load(path)
        except ReceiptError:
            continue
        if data is None or data["outcome"] in ("busy", "refused"):
            continue
        if data["replaced"]:
            if data["now"] != now:
                update(path, data, now=now)
            continue
        if data["outcome"] == "running" and data["restore"] and now == data["restore"]:
            outcome = "restored" if restored(app, data) else "broken"
            update(path, data, now=now, outcome=outcome)
        elif now != data["now"]:
            if (
                data["candidate"]
                and now == data["candidate"]
                and data["now"] == data["before"]
            ):
                update(path, data, now=now)
            else:
                update(path, data, now=now, replaced=True)
                continue
        if not tracking(data, marker):
            continue
        if data["restore"] or data["outcome"] == "broken":
            failed = True
        elif data["outcome"] in ("running", "unconfirmed"):
            pending.append((path, data))
    healthy = now and (app.root / ("healthy-" + now)).is_file()
    if pending and healthy and not failed:
        if intact is None:
            intact = distribution.intact(app, marker)
        if not intact:
            return False
    for path, data in pending:
        if failed or (failure and not healthy):
            if data["before"] and data["candidate"]:
                update(path, data, outcome="running", restore=uuid.uuid4().hex)
            else:
                update(path, data, outcome="broken")
            failed = True
        elif healthy:
            update(path, data, outcome="live")
    return failed


def runtime(app):
    try:
        pid = read(app.profile / "server-runtime.json")["pid"]
        return pid, app.running(pid)
    except (OSError, ValueError, KeyError):
        return None, None


def recover(app, path, data, marker):
    pid, target = runtime(app)
    if pid is None:
        return
    try:
        copy = app.root / ("swap-" + data["candidate"])
        old = read(copy / "frontend.json")
        require(
            generation(old) == data["before"] and old["target"] == target,
            "Wrong backup",
        )
        app.restore(copy, old, data["restore"], marker, pid)
    except (OSError, ValueError, KeyError, TypeError):
        reconcile(app)
        result = load(path)
        if not result["replaced"] and result["outcome"] == "running":
            update(path, result, outcome="broken")


def observe(app, path, timeout):
    deadline = time.monotonic() + timeout
    while True:
        with app.command_lock():
            reconcile(app)
            data = load(path)
            if data["replaced"] or data["outcome"] not in ("running", "unconfirmed"):
                return data
            if data["restore"]:
                recover(app, path, data, current(app))
                return load(path)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                update(path, data, outcome="unconfirmed")
                return data
        time.sleep(min(1, remaining))


def prepare(app, path, target, revision):
    try:
        job = distribution.download(
            app.root,
            app.config["distribution"],
            target,
            app.config.get("private_gh"),
            token=os.getenv("GH_TOKEN"),
            revision=revision,
            cache_lock=app.command_lock,
        )
    except urllib.error.HTTPError as error:
        if (
            error.code in (404, 408)
            or error.code >= 500
            or distribution._is_rate_limit_http_error(error)
        ):
            return False
        raise Refusal("Release unavailable") from None
    except (
        distribution.TransportError,
        distribution.ReleaseNotPublishedError,
        distribution.IncompleteReleaseAssetsError,
        OSError,
        subprocess.TimeoutExpired,
        http.client.HTTPException,
        json.JSONDecodeError,
    ):
        return False
    with app.command_lock():
        reconcile(app)
        data = load(path)
        if data["replaced"] or data["outcome"] != "running" or data["restore"]:
            return True
        pid, version = runtime(app)
        if pid is None:
            return False
        require(target == version, "Wrong desktop version")
        distribution.verify(job)
        if distribution.active(app, job["key"]):
            update(path, data, candidate=None)
            return True
        if not data["candidate"]:
            update(path, data, candidate=uuid.uuid4().hex)
        with contextlib.redirect_stdout(None), contextlib.redirect_stderr(None):
            app.refresh_hook()

        def guard():
            if runtime(app) != (pid, target):
                raise ProcessLookupError
            require(generation(current(app)) == data["before"], "Stale publication")

        try:
            app.publish(job, guard, data["candidate"])
        except ProcessLookupError:
            return False
        return True


def run(app, path, requested, acquired, tag, timeout):
    with app.command_lock():
        path.parent.mkdir(exist_ok=True)
        data = load(path)
        if data and (data["release"], data["by"]) != (
            requested["release"],
            requested["by"],
        ):
            return requested | dict(outcome="refused"), 1
        if not acquired:
            if data is None:
                update(path, requested)
            return data or requested, 5
        reconcile(app)
        data = load(path)
        marker = current(app)
        if data is None or data["outcome"] == "busy":
            data = requested
            now = generation(marker)
            update(path, data, outcome="running", before=now, now=now)
        if data["replaced"] or data["outcome"] not in ("running", "unconfirmed"):
            return data, None
        match = re.fullmatch(r"frontend-v(.+)-([a-f0-9]{40})", tag)
        require(match and is_stable(match[1]), "Invalid release tag")
        target, revision = match.groups()
        repo = distribution.repository(app.config.get("distribution", ""))
        app.owner = install_owner()
        _, version = runtime(app)
        waiting = data["outcome"] == "unconfirmed" or (
            data["candidate"] and data["candidate"] == generation(marker)
        )
        if not waiting:
            if version is None:
                return data, 5
            require(version == target, "Wrong desktop version")
            key = distribution.release_key(repo, target, revision)
            if distribution.active(app, key):
                update(path, data, candidate=None)
                waiting = True
            elif marker and marker.get("key") == key and not data["candidate"]:
                update(path, data, candidate=uuid.uuid4().hex)
    if not waiting and not prepare(app, path, target, revision):
        with app.command_lock():
            reconcile(app)
            return load(path), None
    return observe(app, path, timeout), None


def install(root, tag, name, timeout=120):
    requested = snapshot(name, tag, os.getenv("FRONTEND_INSTALL_BY") or None)
    path = receipt_path(root, name)
    try:
        app = Installation(root)
        requested["release"] = app.config.get("distribution", "") + "/" + tag
        with app.transaction() as acquired:
            try:
                data, code = run(app, path, requested, acquired, tag, timeout)
            except (Refusal, tarfile.TarError):
                with app.command_lock():
                    reconcile(app)
                    data = load(path)
                    if not data["replaced"] and data["now"] == data["before"]:
                        update(path, data, outcome="refused", candidate=None)
                code = None
            if code is None:
                code = 7 if data["replaced"] else EXITS[data["outcome"]]
            return data, code
    except (ReceiptError, OSError, ValueError, KeyError, TypeError):
        print(
            "Cannot read or update installation state. Retry the same request.",
            file=sys.stderr,
        )
        try:
            return load(path) or requested, 4
        except ReceiptError:
            return requested, 4
