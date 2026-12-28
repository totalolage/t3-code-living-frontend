# Work on this layer

This public repository is the root of a chain of T3 Code frontends. It owns the updater, the release tooling, the hosted jobs and every file in `toolkit.txt`, which children receive unchanged. It adds no product features.

## Decide where a change belongs

- **Updater, release tooling, hosted jobs or guides every layer needs:** here.
- **Anything a person would see as a feature or a preference:** in a layer that extends this one.

A layer may know its parent. It never knows its children. Say "a child" and use `OWNER/parent-ui` style placeholders. Never name an actual child, its owner's employer, or the machine a command runs on, in code, docs, tests or commits. If a child needs something, describe the general need. Machine-specific settings come in through the environment, as `FRONTEND_RUN` does.

## Change it safely

- A new managed file must be listed in `toolkit.txt` and match the names `toolkit.py` accepts. Children check a proposed update with the copy they already have, so accept a new kind of name one release before using it.
- Hosted jobs run from this repository's `main` for every child as soon as a change merges, before those children take in the new files. Keep commands and arguments compatible with older children.
- Run `python3 -m unittest` and `node --test frontend.test.mjs`, then replay at least one disposable child with the changed tools.
- `main` takes pull requests only and requires the `verify` check. Merging publishes a release. Children decide when to take it in.

Release steps are in [LAYERS.md](LAYERS.md). User setup is in [README.md](README.md).
