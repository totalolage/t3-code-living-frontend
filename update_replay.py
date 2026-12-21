"""Reviewed merge of the legacy update hooks with T3's versioned install callbacks."""

# Match every mode, path and blob (base, upstream, customization). A changed
# input or an extra conflict must still stop for manual resolution.
CONFLICTS = """\
100644 f6fa7382496c2198b297e319886bf4a08970eb92 1\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7f736e2696eec81130f54e94e91317e5f07057b3 2\tapps/web/src/components/settings/SettingsPanels.tsx
100644 809c8f6246a285a1d229f831b752180c67cdbca2 3\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7ed72cfa3f02cda245671fa36b815c3bbc416dcb 1\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 dd9df72d7ca09d20774bdb2cf6a6b97c1e2f11ef 2\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 f7558db36d6884404f66b5d56a927550677b23d4 3\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 bf95ddc2484ff00fb8da71ada3aa3ffa9a491888 1\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 992b8228ec48a923afcb7c13133717da62a124d5 2\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 a26a325788ed6af33e0f45888402cc752ad7b5b2 3\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 22f5629239cc72661debaf17746fabb108ea6018 1\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 1755985b713ad0bef92aef2e74b9a27f3f17b13f 2\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 c1e703bafcddcec1d6e75d0ef3e2daf0b33e2051 3\tapps/web/src/components/sidebar/useUpdateEverything.ts
""".strip()

# Settings and sidebar now pass the confirmed version through installDesktopUpdate.
# Track switches re-read the installer after remote work. Keep the upstream
# callers and guard both ends of that interval in useUpdateEverything.
HOOK = "apps/web/src/components/sidebar/useUpdateEverything.ts"
EXPECTED_HOOK_BLOB = "8abef9f4fc12719250031568d722b85e2ac4771d"


def resolve_reviewed_conflicts(install, tree):
    def git(*args):
        return install.git(*args, cwd=tree)

    if git("ls-files", "--unmerged") != CONFLICTS:
        return False

    paths = sorted({row.split("\t")[1] for row in CONFLICTS.splitlines()})
    git("checkout", "--ours", "--", *paths)
    hook = tree / HOOK
    source = hook.read_text()
    source = (
        source.replace(
            'import { getMessages, useMessages } from "gt-react";',
            'import { getMessages, msg, useMessages } from "gt-react";',
            1,
        )
        .replace(
            "import { cliReleaseChannelOf, desktopUpdateChannelOf }",
            """import {
  acceptsTrackSwitchRelease,
  cliReleaseChannelOf,
  desktopUpdateChannelOf,
}""",
            1,
        )
        .replace(
            "import { APP_VERSION }",
            'import { installed, prepare } from "../../fork";\nimport { APP_VERSION }',
            1,
        )
        .replace(
            """        const outcome = await runUpdateEverything({
          prepareLocal: () =>
            downloadLocal ? downloadLocal(reportLocalError) : Promise.resolve(localVersion),""",
            """        let pinned: string | undefined;
        if (installLocal && installed()) {
          const downloaded = downloadLocal ? await downloadLocal(reportLocalError) : undefined;
          if (downloadLocal && !downloaded)
            throw new Error(localFailures.join(" ") || "Could not download update.");

          const expected = downloaded ?? (channelSwitch ? undefined : (localVersion ?? undefined));
          if (
            channelSwitch &&
            expected &&
            !acceptsTrackSwitchRelease(expected, channelSwitch.channel, channelSwitch.version)
          )
            throw new Error("Desktop download changed. Retry.");

          pinned = await prepare(expected);
          if (
            !pinned ||
            (channelSwitch &&
              !acceptsTrackSwitchRelease(pinned, channelSwitch.channel, channelSwitch.version))
          )
            throw new Error("Desktop download changed. Retry.");
        }
        const outcome = await runUpdateEverything({
          prepareLocal: () =>
            pinned || !downloadLocal
              ? Promise.resolve(pinned ?? localVersion)
              : downloadLocal(reportLocalError),""",
            1,
        )
        .replace(
            "          if (version !== null) {",
            """          if (version !== null && pinned && version !== pinned) {
            reportLocalError(
              resolve(msg("Could not install update")),
              resolve(msg("Desktop download changed. Retry.")),
            );
          } else if (version !== null) {""",
            1,
        )
    )
    hook.write_text(source)
    # Reject even a partial substitution before staging and restore conflict markers.
    if git("hash-object", HOOK) != EXPECTED_HOOK_BLOB:
        git("checkout", "-m", "--", *paths)
        return False
    git("add", "--", *paths)
    git(
        "-c",
        "core.editor=true",
        "-c",
        "rebase.updateRefs=false",
        "rebase",
        "--continue",
    )
    return True
