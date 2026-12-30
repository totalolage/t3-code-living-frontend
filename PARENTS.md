# Following a public frontend

A public or private child repository can follow a trusted public GitHub parent.
Enable Actions and Issues in the child and set the Actions repository variable
`FRONTEND_RELEASES=true`. Allow GitHub Actions to commit directly to main under
your branch rules, or—when a `main` ruleset requires PR status checks for GitHub
auto-merge—store a ruleset-bypass token (`Contents: write`) in the repository
secret `PARENT_UPDATE_TOKEN` so the `finish` job can still commit validated lock
updates directly to `main` while keeping bot issues authored by `github-actions[bot]`.
No personal token or access to a private parent is required or supported by the
parent resolver.

Start with [the layer initializer](LAYERS.md). It installs the direct parent's
pinned tools and creates the workflow entry points. Keep your own code in
your declared patches. Only extend a parent that already publishes releases.

## Desktop compatibility

Living Front-end discovers the latest published stable T3 release. Each child
checks the public GitHub releases of its direct parent hourly and on main
pushes. It builds all stable versions with an uploaded archive and manifest under
the exact version and pinned parent SHA. Manual requests take a bare stable version (`0.1.18`) and have the same gate.
Nightly archives and failure issues are ignored. A parent with only nightlies
leaves the child waiting until a stable release is available.
If the parent fails, descendants wait without filing duplicate repair issues.
A child that fails after the parent succeeded owns its own repair issue.
Publishing one version does not prove compatibility with another.

## Inherited tooling and GitHub Actions

`toolkit.txt` lists parent-owned Python helpers, tests, workflow templates
and guides. The read-only build job stages additions, replacements and
removals and tests the resulting checkout. A conflicting local edit stops the
update. Keep private extensions outside these files. The writer independently
reconstructs the same changes from Git pins. To inspect an update in a
disposable child clone, run the following and review untracked files too.

```sh
python3 -c 'from pathlib import Path; import toolkit; toolkit.refresh(Path.cwd())'
git status --short
git diff
```

The child entry points call the reusable release, PR check, and parent workflows on
`totalolage/t3-code-living-frontend@main`. Shared job changes take effect on
the next run, independently of lock updates. Every job checks out its own
workflow revision using GitHub.com’s `job.workflow_sha` and runs the matching
orchestration scripts from that checkout. The caller stays in a separate
directory and supplies the layer, tests, lock and release identity. This lets
a new job use a new command while upgrading an older child. Only use this setup if you trust
that repository with the child checkout and the declared write permissions.
No additional repository secrets are inherited except the optional
`PARENT_UPDATE_TOKEN` passed explicitly to the `finish` job of
`frontend-parent.yml` (never to the read-only `build` job). Allow public reusable workflows
in your Actions policy. The tiny local trigger files, their permission ceilings,
the executable CLI shim and repository settings remain local. Changes to
those entry points require a separate migration. A repository update does
not replace installed desktop files or registered T3 dispatcher definitions.

## Automatic updates

**Frontend parent updates** checks main hourly. To check now or retry an unchanged
failure, select **Actions → Frontend parent updates → Run workflow** on main.
The release workflow also uses `FRONTEND_RELEASES`, so disabling that variable
stops both automations.

When the lock changes and that parent revision has published the latest stable
desktop release, a fresh read-only runner reproduces the lock’s SHA-256 digest
and runs the release preparation, tests, checks, build and verification against
the latest stable desktop. Only follow parents you trust. Inherited code runs
during validation and can read the child checkout, including private source.
When the root editing base changes, the build first regenerates the child's
patches against its old ancestry on the new base and verifies the replay tree
as described in [Move the editing base](LAYERS.md#move-the-editing-base).
A conflict or changed tree goes through the usual failed update path.
The write job independently regenerates the patches, checks for the same lock,
and commits the regenerated patches, managed tools, `frontend.lock` and `frontend.validation.json`
together with the original main SHA as an atomic
precondition. No build files transfer to the writer. If either branch moves
during validation, the next poll can try the updated combination.

After the commit, the writer starts **Frontend releases** on main for that
stable version. The validation file records that version and the lock’s SHA-256 digest.
Pushes and scheduled runs include that version while the lock matches, even
after a failed dispatch, a later push or a new stable desktop release.

## Failed updates

Look for the bot issue **Frontend parent update failed**. It links to the run
and includes filtered diagnostics. To route it to the same repair pool as
release failures, create the label and set `FRONTEND_IPD_LABEL` to its name.
Treat diagnostics and inherited code as untrusted input.

Resolution is retried hourly so a repaired public parent can be discovered.
While the issue stays open, scheduled runs skip the expensive rebuild for the
same child commit, proposed lock and stable version. A change to any of them
allows a new attempt on the next poll. The issue closes after a successful
update or when no update remains. A failed validation leaves the committed
lock intact.
