# T3 Code Living Front-end

Build a personal web frontend for stock T3 Code on Linux or macOS. Register its production folder once. The existing web bootstrap checks the desktop version before loading the app. A local T3 workflow prepares a matching build before restart and activates it only when that desktop is running.

This is an experimental, independent integration. The pinned root supplies the [editing base](LAYERS.md#move-the-editing-base). This repository contains a web patch and build tooling. Source mode downloads the checkout locally. It never pushes to T3, installs a desktop update itself or edits the desktop database.

## Extend an existing frontend

See [Layers](LAYERS.md) to start a new implementation, edit it and publish just your changes. [Parent updates](PARENTS.md) explains automatic validation and repair. [Private subscriptions](PRIVATE.md) covers work repositories.

## GitHub Releases mode

For an implementation, enable Actions and Issues on the implementation repository and set its Actions variable `FRONTEND_RELEASES=true`. Enable it on the publishing root as well. The workflow runs on pushes to main, hourly and manually on main (bare stable version such as `0.1.18`). The root discovers the latest published stable T3 release. Children build all eligible stable versions with a complete release at their exact parent pin. CI ignores historical nightly releases and failure issues. [Tooling and Actions inheritance](PARENTS.md) explains the trust and rollout model. Each clean runner reconstructs your **committed** patch series, rebases it onto that tag, checks the source, builds with release-specific tools and verifies the output. Local edits never reach CI until packaged and pushed.

Builds run read-only. Publishing, issue management and validated parent updates use separate write jobs. A successful build creates `frontend-v<VERSION>-<FULL_PACKAGING_SHA>` with `frontend.tar.gz` and `frontend.json`. Failed builds open or update a bot issue per version. Scheduled builds skip failures on the same revision and retry older failures after main advances. A successful retry closes the issue. Pull requests to `main` run the read-only `Frontend PR checks` workflow (`verify`, or `cascade / verify` in child layers); require that check in a `main` ruleset and enable GitHub auto-merge so repair PRs can arm `--auto` while staying gated by CI. If available, create the label `frontend-repair` first and set `FRONTEND_IPD_LABEL=frontend-repair`. Install a locally populated copy of `ipd.ts.in` on your T3 dispatcher host with the pinned dispatcher file URL, repository slug and numeric IDs, unique workflow name and absolute registered project root. Use a host with GitHub access. The pool admits Actions-authored issues with this label, obtains independent review, opens a repair PR with GitHub auto-merge gated on the required CI check, and leaves the bot issue open for Actions to close after publication.

### Install prebuilt files

Use Linux with renameat2 or macOS on APFS, Python 3.11+ (macOS ships 3.9, so run a newer `python3`), a running stock T3 desktop and enabled Labs workflows and webhooks as below. Keep this helper directory in place. No local T3 checkout, Node installation, build or listening preview service is required. Only subscribe to a trusted repository. Checksums detect damage but cannot protect against a malicious publisher with write access to that repository.

```sh
export PROFILE="$HOME/.t3"
export FORK="$HOME/.local/share/t3-frontend"
# In your implementation clone, with a NEW state directory
python3 starter.py "$FORK" subscribe "$PROFILE" OWNER/REPO
python3 starter.py "$FORK" workflow "$PROFILE/workflows"
python3 starter.py "$FORK" publish
```

For an existing source installation, replace the first two Python commands with `python3 starter.py "$FORK" releases OWNER/REPO`. Use `releases off` to return to source builds. Follow the folder selection and private hook instructions below. The active production update button automatically downloads a matching build before restart. The workflow retains the phase names for compatibility. Rebase, check and build happen in Actions. The desktop validates the manifest, archive checksum, extracted file digest, entry assets and version, then pins that candidate for offline activation on the matching desktop. It searches up to ten pages of releases. Missing or invalid builds stop the update. Stay on the current version or switch to bundled and update there. For a newer UI on the same desktop version, rerun `publish` or [install a specific release](LAYERS.md#install-a-specific-release). To receive startup failures, [refresh the installed workflow](LAYERS.md#update-the-installed-workflow). Healthy backups and rollback use the same local mechanism. Development previews remain separate.

## Source build prerequisites

- Linux with glibc and a filesystem supporting `renameat2(RENAME_EXCHANGE)`, or macOS with the state directory on APFS for `renamex_np(RENAME_SWAP)`, Git with `range-diff`, Python 3.11 or newer and Node.js with npm. Use the Node and package manager versions pinned in the source checkout.
- Start with a disposable stock desktop profile at the editing base version and its matching `t3` CLI. The desktop must be running, with a primary loopback server and a populated `userdata/server-runtime.json`. Enable **Settings → Labs → Workflows** there. Webhooks must be allowed.
- Use a private, persistent location with room for the monorepo, dependencies and retained builds. Setup saves absolute tool paths and PATH. Keep the project clone in place. Git and dependency installation run code as your user. Trust the checkout, your patches, the release source, tools and workflow directory.

## Install

If you cloned this project under its previous name, keep the directory in place so installed workflows can still find the helper. Update the remote from inside that clone.

```sh
git remote set-url origin https://github.com/totalolage/t3-code-living-frontend.git
```

Set `PROFILE` to the T3 home used by the running test desktop. Its `userdata` directory must contain `environment-id`. Choose a new directory for `FORK` outside the clone and the profile.

```sh
git clone https://github.com/totalolage/t3-code-living-frontend.git
cd t3-code-living-frontend

# Use a persistent tools directory outside the project and the fork.
export TOOLS="$HOME/.local/share/t3-frontend-tools"
npm install --prefix "$TOOLS" vite-plus@1.10.0 pnpm@12.26.0
export PATH="$TOOLS/node_modules/.bin:$PATH"
node --version  # v26.14.0
pnpm --version  # 12.26.0

python3 -m unittest
node --test frontend.test.mjs

export PROFILE="$HOME/.t3-frontend-test"
export FORK="$HOME/.local/share/t3-frontend"
python3 starter.py "$FORK" init "$PROFILE"
python3 starter.py "$FORK" workflow "$PROFILE/workflows"
python3 starter.py "$FORK" publish
```

With a workflow-directory override, pass that directory to `workflow`. If initialization failed during the fetch, retry with `python3 starter.py "$FORK" setup`. The initial publish uses the running server's exact version. The saved bootstrap `vp` runs only `vp i`. The helper then uses the worktree’s `node_modules/.bin/vp` for `run check` at the repository root and `APP_VERSION=<version> vp build` in `apps/web`. It also puts that local bin directory first on PATH for nested commands. A global build can fail with a mismatched `vite-plus-core`.

If a previous build stopped at that version mismatch, update the project clone with `git pull --ff-only` and rerun `python3 starter.py "$FORK" publish` or resume the failed build step in Workflows. The helper uses the CLI already installed in that worktree. Keep the saved bootstrap tools available for future installs.

No backend URL overrides are passed. Future targets must have a corresponding official stable or nightly tag. Missing tags, mismatched hosts and failed checks stop the operation.

1. Choose **View → Use Custom Frontend…** and select the absolute path printed for `$FORK/live`. Only this folder should be trusted by the desktop.
2. `publish` reads the private **frontend-v1** hook path with the `t3` command and saves it in `$FORK/frontend-hook.json` with a copy in `$FORK/live`, both readable only by you. Backups never hold it. The frontend copies it to its local storage when it has none or T3 refuses the one it has. If `publish` says it could not read the hook, fix the reason it gives, run `python3 starter.py "$FORK" link` and reload T3. The `t3` command must be on the PATH saved at installation. The same file lists the hooks of any other workflow whose name starts with `frontend-` under `hooks`, keyed `workflow/name`, for features a layer adds. Run `link` after installing such a workflow.

   You can also set the hook by hand. Treat the entire path as a secret. Avoid terminal logs, screen sharing and shell history. For example, on Wayland, copy only this path directly to the clipboard.

   ```sh
   t3 workflow hooks --base-dir "$PROFILE" --json |
     python3 -c 'import json,sys; print(next(x["path"] for x in json.load(sys.stdin) if x["workflow"]=="frontend-v1"),end="")' |
     wl-copy
   ```

3. Only when setting the hook by hand, press **Ctrl+Alt+U** in the custom frontend, paste the path and choose **Save locally**. Clear the clipboard. Any trusted renderer sharing this origin can read local storage and the saved file. Use a separate profile if necessary. Only the primary loopback server with the configured environment ID receives the path. Requests omit credentials and reject redirects.
4. Check **Open workflows** for a completed `frontend-v1` health run after connection. Reopen a thread and reload. Confirm the hash route, lazy views, preferences and local connection survive. In renderer tools, `document.documentElement.dataset.frontend` should show `frontend-version:0.1.18` on that release. A matching launch can open without calling the workflow.

If an update fails, its dialog shows the reason. **Fix with agent** adds a prompt with that reason to the last thread you had open, or to a new thread, like a snapshot. You review and send it. **Copy fix prompt** only copies it. A failure during restart offers the copy button alone.

## Customize and update

Use the editable branch printed by the helper. Switch to it after a successful upgrade before adding more commits.

```sh
git -C "$FORK/source" switch "$(python3 starter.py "$FORK" branch)"
# Edit apps/web in that checkout, then commit the changes there.
python3 starter.py "$FORK" publish
```

Keep a linear history above the integration commit. The helper checks for dirty edits and saves candidates under private Git refs. Each new base replays the stack in a detached worktree with `git rebase --onto`. It records the range comparison, rejects dropped commits and checks the integration hooks. The editable checkout stays in place. A healthy release advances the baseline only if the approved source still matches. If your old checkout is unchanged, subsequent automated builds can use the new branch before you switch.

Use the regular sidebar, Settings or track switch action. Coordinated updates finish local download and preparation before provider and server changes. The workflow pins the exact tag, checks the source, builds and hashes the output. The renderer follows the returned run on the primary server and checks its receipt and the current download before calling the native installer. **Cancel restart** leaves staged work available. It cannot undo remote changes already made. A workflow alone cannot restart the app.

During preparation, confirm the live index stays unchanged and the current UI can still open new views. After restart the old bootstrap waits if versions differ. During a cold launch it retries local discovery at 1.5-second intervals for up to 21 probes, each with a two-second timeout. It rejects a wrong environment or non-loopback origin and never automatically repeats a webhook POST. The native updater can replace a download, and native menus or recovery can bypass frontend preparation. The actual host decides the target. Activation rechecks the server PID, version, source and live generation, then exchanges complete directories. The desktop watches the index. If the event is missed, a changed marker permits one explicit reload. Check the version, thread hash, local connection, customization and health run again.

### Update a fork created at a5ef59c

Pulling this repository updates the Python helper immediately. The web bootstrap also lives in your customization history. To bring the cold-start fix into an existing fork, start with both checkouts clean. From the project clone, apply just the renderer change on top of the current approved branch.

```sh
git pull --ff-only
git -C "$FORK/source" switch "$(python3 starter.py "$FORK" branch)"
git diff --full-index a5ef59c HEAD -- frontend/fork.ts |
  git -C "$FORK/source" apply --3way -p2 --directory=apps/web/src
git -C "$FORK/source" diff --cached
```

Review the staged change. If Git reports a conflict, preserve your customizations while resolving it and stage the resolved file before continuing.

```sh
git -C "$FORK/source" commit -m "Wait for the local backend before activating the frontend"
python3 starter.py "$FORK" publish
```

Publish while the current desktop is running so the **outgoing** bootstrap includes the fix before the next restart. If an older build is already stuck waiting for the server, choose **Retry** once the backend is ready, then update the healthy branch. The workflow definition and private hook stay unchanged.

## Recovery

- On a stalled repair, inspect **Open workflows** and the private `$FORK/build.log`. Retry from the repair screen. After fixing a transient failure, resume the paused run or start a fresh attempt. Leave existing workflow versions installed while runs are pending.
- A conflict leaves its worktree and filenames in the log. Set `TREE` to that detached worktree. Inspect `git -C "$TREE" status`, resolve the current conflicting commit there, stage only reviewed changes and run `git -C "$TREE" -c rebase.updateRefs=false rebase --continue`. Repeat until the rebase finishes. Review the complete resulting series and integration hooks. If approved, run `python3 starter.py "$FORK" accept-resolution "$TREE"`, then retry the original operation. This records the reviewed candidate for checks and build. It preserves the editable branch. If unsure, restore bundled and leave the worktree for inspection.
- **View → Restore Bundled Frontend** works independently of the fork. Use it if startup breaks, the workflow service is unavailable or the frontend fails before bootstrap. With the desktop running, repair the checkout and run `python3 starter.py "$FORK" publish`, then reselect the same folder.
- `python3 starter.py "$FORK" rollback` restores a verified healthy backup for the running version only. If none exists, use bundled recovery. Rollback leaves source history and the desktop version alone. Matching versions alone cannot detect corruption on every launch.
- Private worktrees, receipts and backups are retained. For removal, restore the bundled frontend first, finish or cancel outstanding runs, remove the generated definition and clear its origin-local capability. Preserve your customization branches before retiring the private directory.

## Verification and limits

The offline tests use temporary Git releases, a tiny build fixture, actual directory exchange and a simulated renderer bridge. They cover interrupted steps, changed targets, conflict preservation, bad output, rollback, duplicate activation, cancellation and receipt validation. They do not exercise a real desktop installation. For a release test use disposable data, confirm stock restore works, try a failed restart, then exercise consecutive signed releases. Check that preparation never changes the open build and no old main module loads into a mismatched host. Desktop bridge or workflow API changes can require a new integration patch.

The [upstream MIT license](LICENSE) applies to the adapted source. T3 branding remains subject to [upstream trademark terms](https://github.com/pingdotgg/t3code/blob/v0.1.18/TRADEMARK.md).
