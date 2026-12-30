# Build on an existing frontend

An implementation is an independent Git repository. The public parent provides
UI changes. Your repository controls its visibility, releases and update policy.
Start with Living Front-end for a blank customization or inherit changes from
a trusted public parent.
Private child repositories are supported. Parent discovery uses anonymous HTTPS.

## Start a child layer

From a clone of the frontend you want to extend, with Git identity configured,
Python 3.11+, Git and an authenticated GitHub CLI, run the following. Substitute
your own owner and repository. Use a new directory outside the clone.

```sh
./t3-frontend init ../my-ui --extends OWNER/parent-ui
cd ../my-ui
gh repo create OWNER/my-ui --private --source=. --remote=origin --push
gh variable set FRONTEND_RELEASES --body true
gh workflow run frontend-release.yml --ref main -f version=0.1.18
```

Enable Issues and Actions and allow Actions to update main. Dispatch the version
you actually run. The first push may precede the variable. Use [private
subscriptions](PRIVATE.md) on the desktop after publication. Keep a
private clone and its source checkout on a machine allowed to hold them.

## Edit locally

Install the Node, pnpm and Vite+ versions specified in the base T3 checkout
(package.json and pnpm-workspace.yaml). Put node and vp on PATH. From the
implementation directory run the following in separate terminals.

```sh
./t3-frontend dev
# In another terminal
src=$(./t3-frontend source)
git -C "$src" status
```

Select http://127.0.0.1:5733 in the desktop custom frontend menu for live edits.
Use --port to change it. Edit apps/web in the printed source checkout. The
pinned root sets the editable T3 version in `frontend.base.json`.
Use a compatible desktop for local development. Stop dev before publishing and
switch back to the installed folder for ordinary use.

`source` also creates the checkout without starting a server. Run it again after
changing the lock or a patch. Earlier checkouts stay on disk. `dev` fast-forwards
a clean main from origin. If origin advances while you edit, capture and commit
locally, rebase on origin/main and verify the combined source before pushing.

## Release a change

Run commands from this layer's repository root. A layer waits only for its
own parent's release. It never reaches down. A child decides when to take a
release in.

1. Run `src=$(./t3-frontend source)` and edit in `"$src"`. Stage new files
   explicitly with `git -C "$src" add <paths>`. Check status and the diff
   against HEAD. Add user-visible strings to every translation catalog.
2. Stop dev and run `./t3-frontend capture` with a clean packaging checkout.
   This replaces the last patch in `frontend.yaml` relative to the state just
   before it. It includes committed edits, staged additions and tracked working
   changes, including deletions. Inspect the patch and commit it locally.
   For a tooling-only change, commit the packaging edits directly.
3. Run `./t3-frontend test --version X --browser PATH ...` for the current
   stable T3 version. Use browser paths relative to `apps/web`. Omitting
   `--browser` skips that suite. At the editing version the command uses the clean, captured checkout
   printed by `source`. It runs `vp i`, then
   runs the check, web build, unit, browser and packaging suites in parallel.
   Inspect each log and the printed `result.json`. Reproduce any suspected
   known failure on the pinned parent's tree at the same T3 version before
   calling it known. Set `FRONTEND_RUN` to a command prefix if needed. It is
   split like shell arguments and applied separately to each heavy command.
4. Get an independent review of the exact commit. Run `./t3-frontend replay
   --version X`. Its tree hash **must equal the tested tree hash** in
   `result.json` before pushing. Check the commit and version too. Retest
   and repeat review after changes. `test` defaults to the editing base and uses a separate replay for any
   other explicit version. `replay` defaults to the target in
   `frontend.validation.json` when it matches the lock, otherwise the latest
   eligible stable release. Each replay prints a fresh source path and keeps
   earlier runs for inspection.
5. Put the reviewed commit on this layer's `main`. Push it directly if the
   branch allows that. If `main` takes pull requests only, push a branch, open
   the pull request and merge it once its required check passes. A squash or
   merge gives `main` a new commit, so run `git fetch` and confirm that
   `git diff <reviewed> origin/main` is empty. If `main` had moved, test and
   review the combined commit. Then wait for **Frontend releases** and the
   published `frontend-vX-<commit>` with both assets, where `<commit>` is the
   one on `main`.
6. In a child taking this release, run `./t3-frontend pin`. If that child's
   tools predate the command, take in the parent once with the snippet under
   [inherited tooling](PARENTS.md#inherited-tooling-and-github-actions), or
   let its **Frontend parent updates** job do it. `pin` requires the
   parent's main commit to have a complete release for the latest stable T3.
   Review the lock, managed files and validation record, including any new
   files. Commit patch edits first when the base changes. Commit and repeat testing, review,
   replay and release there.
7. On the desktop using this layer, with T3 running and a matching release
   subscription, run `./t3-frontend install --wait STATE_DIR` from the clean
   clone at origin/main. Supply the subscription directory containing
   `config.json`. It waits up to an hour for the run and release for the
   desktop version, invokes the starter and reports the active generation.
   Look for its healthy marker within two minutes. GitHub CLI uses its active
   account or `GH_TOKEN` for this command.

For a local rehearsal, repeat `--parent OWNER/REPO=PATH` for any ancestors.
Each path must be a clean checkout. Other parents still come from GitHub.

- `pin` takes a local direct parent's HEAD and managed files without waiting
  for publication. Keep the pin local until that commit is released.
- `source`, `replay` and `test` read the exact locked commits from those checkouts.
  A missing commit stops the command.
- For each failed unit or browser suite, `result.json` lists failed tests
  and files under `failures`, or an `error` if the Vitest report is unavailable.

`install --wait STATE_DIR` compares `live/frontend.json` before and after publication.

| Exit | Result |
| --- | --- |
| 0 | The new generation is active and confirmed healthy. |
| 1 | Nothing published. The command stopped before publication or the live version is unchanged. |
| 3 | Published, but the healthy marker did not appear in time. |
| 4 | Outcome unknown. Check the desktop after a timeout, unexpected change or unreadable marker. |

Automation that may roll back its own installation can set `FRONTEND_INSTALL_BY`
to 1 to 64 letters, digits or hyphens. The value is kept as `by` in
`STATE_DIR/GENERATION.json`, written before the build goes live. `GENERATION` is
the one in `live/frontend.json`. Without the variable the field is absent. A
rollback creates a new generation without it. An installer older than this
option ignores the variable, so treat a missing `by` as somebody else's build.

## Move the editing base

After a new stable T3 release, run `./t3-frontend rebase --version X` in
the clean root repository. This replays the integration on that tag and
updates `integration.patch` and the version and commit in `frontend.base.json`.
Keep the modules in `frontend/` separate. Review and commit the changes,
then test and release as above.

In each child, `pin` moves the base with the parent. The same `rebase`
command pins the parent and checks that its editing base is X. Both accept
local parents. During a base change the tools replay the old lock on the
new T3 tag, regenerate each local patch separately and reapply them to the
replayed old parent. The resulting tree must match the replay before the
new pin is applied. Test again with the new parent. Earlier roots without
a base file use the original T3 release.

For the first upgrade from tools without this command, run
`python3 /path/to/updated/root/t3-frontend pin` from the child or let the
hosted parent job upgrade it. An old local `pin` only updates the lock
and tools. A conflict during regeneration leaves the old patches in place.
Resolve it against the old pin before retrying.

`./t3-frontend publish -m "Add shortcuts"` combines capture, commit and push
on main. It pushes only to this layer's origin. Use separate steps above when
reviewing and testing before push.

## What is inherited

Use this exact block format in frontend.yaml. The root uses extends: null
and patches: [] on separate lines. Each patch is a Git binary-capable diff
against the previous layer, relative to the T3 source root.

```yaml
extends: OWNER/parent-ui
patches:
  - patches/local.patch
```

frontend.lock records the direct parent's main commit and its own committed
ancestry in order. Builds verify every pin and apply the root integration,
then each patch from oldest ancestor to child. Parent code runs during builds
and dev and can read private project files. Managed tooling follows the parent
lock. GitHub Actions jobs come from Living Front-end on each run. Review
[inheritance and permissions](PARENTS.md) before enabling automatic updates.
