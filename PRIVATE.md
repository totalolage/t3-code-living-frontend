# Private GitHub releases

Install GitHub CLI and sign in with `gh auth login --hostname github.com` as the desktop user. The active account needs read access to the trusted publisher’s repository. Follow the README subscription steps with the private flag.

```sh
python3 starter.py "$FORK" subscribe "$PROFILE" OWNER/REPO --private
# For an existing installation instead
python3 starter.py "$FORK" releases OWNER/REPO --private
```

Configuration records the path to `gh`. The CLI uses its saved login for release metadata and assets. The desktop workflow ignores token environment overrides. The explicit `./t3-frontend install --wait` command accepts `GH_TOKEN` for that installation only. Preparation needs access to the login, including an unlocked keyring if used. A prepared build can activate offline. Checksums cannot protect against a malicious publisher.

For a specific published tag, follow [Install a specific release](LAYERS.md#install-a-specific-release).
The named command accepts the same private credentials. Repeat the
[workflow setup step](LAYERS.md#update-the-installed-workflow) after updating
the helper so startup failures can reach it.

Run `releases OWNER/REPO` without the flag to resume anonymous downloads, or `releases off` on a source installation to resume local builds.

For a new subscription on Linux or macOS, enable Labs workflows and webhooks, keep
the helper clone installed and run these commands while T3 is running.

```sh
export PROFILE="$HOME/.t3"
export FORK="$HOME/.local/share/example-frontend"
python3 starter.py "$FORK" subscribe "$PROFILE" OWNER/REPO --private
python3 starter.py "$FORK" workflow "$PROFILE/workflows"
python3 starter.py "$FORK" publish
```

Choose the printed live directory in T3. Use a separate profile if another
frontend already owns the frontend-v1 workflow. Restore the bundled frontend
from the View menu for recovery.
