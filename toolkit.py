"""Transfer the direct parent's managed files as data, never import them in the writer."""

import re
import tempfile
from pathlib import Path

import layers
from starter import require


def files(root):
    listing = layers.safe(root, "toolkit.txt")
    names = listing.read_text().splitlines()
    result = {"toolkit.txt": listing.read_bytes()}
    for name in names:
        require(
            re.fullmatch(
                r"[a-zA-Z0-9_]+[.]py|workflow[.]ts|ipd[.]ts[.]in|frontend[.]test[.]mjs|(?:LAYERS|PARENTS|PRIVATE)[.]md",
                name,
            )
            and name not in result,
            "Invalid managed filename",
        )
        result[name] = layers.safe(root, name).read_bytes()
    require(
        {"starter.py", "parent_ci.py", "ci_release.py", "toolkit.py", "layers.py"}
        <= result.keys(),
        "Incomplete toolkit",
    )
    return result


def changes(root, previous, proposed, *, parents=None):
    """Refuse to replace a local divergence, even when removing a managed file."""
    with tempfile.TemporaryDirectory() as tmp:
        snapshots = []
        for i, pin in enumerate((previous, proposed)):
            checkout = Path(tmp) / str(i)
            layers.fetch(pin["repo"], pin["revision"], checkout, parents=parents)
            snapshots.append(files(checkout))
        old, new = snapshots
    edits = {}
    for name in sorted(old.keys() | new.keys()):
        path = layers.safe(root, name)
        current = path.read_bytes() if path.exists() else None
        if current == new.get(name):
            continue
        require(
            current == old.get(name),
            f"Local updater edit conflicts with parent: {name}",
        )
        edits[name] = new.get(name)
    return edits


def apply(root, edits):
    for name, data in edits.items():
        path = layers.safe(root, name)
        if data is None:
            path.unlink()
        else:
            path.write_bytes(data)


def refresh(root):
    """Prepare a pinned update for local review in a disposable packaging clone."""
    previous = layers.lock(root)
    with layers.chain(root, latest=True) as (proposed, _):
        if proposed == previous:
            return False
        require(
            previous and proposed and previous[0]["repo"] == proposed[0]["repo"],
            "Unexpected parent change",
        )
        from release import parent_edits

        edits = parent_edits(root, previous, proposed)
        apply(root, edits)
        layers.save(root / "frontend.lock", proposed)
        return True
