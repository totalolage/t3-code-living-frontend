"""Reviewed merge of the custom-frontend update gates with T3's versioned install callbacks."""

# Match every mode, path and blob (base, upstream, customization). A changed
# input or an extra conflict must still stop for manual resolution.
CONFLICTS = """\
100644 ad7a5432b4fd17c2c110a9b37e2cf271ba9d5fc7 1\tapps/web/src/components/desktopUpdate.logic.ts
100644 ca2ad3c579e62bcd4d7c1c27b4be7d760828ef7b 2\tapps/web/src/components/desktopUpdate.logic.ts
100644 4d841b769ec7e66136c373acb9d7780281097da6 3\tapps/web/src/components/desktopUpdate.logic.ts
100644 f6fa7382496c2198b297e319886bf4a08970eb92 1\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7f736e2696eec81130f54e94e91317e5f07057b3 2\tapps/web/src/components/settings/SettingsPanels.tsx
100644 c3e3d2d6a4d0e1bf3be5ba23e0eba31c41a28801 3\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7ed72cfa3f02cda245671fa36b815c3bbc416dcb 1\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 dd9df72d7ca09d20774bdb2cf6a6b97c1e2f11ef 2\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 3f5ed56f2c9d1dabbf568a0d869eaa21a0493123 3\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 bf95ddc2484ff00fb8da71ada3aa3ffa9a491888 1\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 992b8228ec48a923afcb7c13133717da62a124d5 2\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 d65ae4b9ed0c7974794ff592d7cb82120d3f1294 3\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 22f5629239cc72661debaf17746fabb108ea6018 1\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 1755985b713ad0bef92aef2e74b9a27f3f17b13f 2\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 25d25741d57eda734db17d436912d42cc4a19850 3\tapps/web/src/components/sidebar/useUpdateEverything.ts
""".strip()

LOGIC = "apps/web/src/components/desktopUpdate.logic.ts"
CONNECTIONS = "apps/web/src/components/settings/ConnectionsSettings.logic.ts"
SETTINGS = "apps/web/src/components/settings/SettingsPanels.tsx"
SWITCH = "apps/web/src/components/settings/UpdateTrackSwitchDialog.tsx"
PILL = "apps/web/src/components/sidebar/SidebarUpdatePill.tsx"
HOOK = "apps/web/src/components/sidebar/useUpdateEverything.ts"

EXPECTED_BLOBS = {
    LOGIC: "f127b57c8dd6d5e6b43a5dd7b47a2272f970805c",
    SETTINGS: "8d3bab0871332108f73ffcdba1a3aae47b9daf67",
    SWITCH: "9e598b1d89f93212e72a441ae7de290596a123b7",
    PILL: "a008b17c8650c200763011bdb03531af99fde3a5",
    HOOK: "89f2778432ae1bd7f48eaee1d9ea1a99acc9c664",
}


CONFLICTS_018 = """\
100644 ad7a5432b4fd17c2c110a9b37e2cf271ba9d5fc7 1\tapps/web/src/components/desktopUpdate.logic.ts
100644 b299f238b269963be0090982c414b745e3970e43 2\tapps/web/src/components/desktopUpdate.logic.ts
100644 4d841b769ec7e66136c373acb9d7780281097da6 3\tapps/web/src/components/desktopUpdate.logic.ts
100644 4bc44cbacc05461ff2f30fd7908158080ce23796 1\tapps/web/src/components/settings/ConnectionsSettings.logic.ts
100644 7610a2a7b822e418a2a2b72aa48d5dc1e43e9e6a 2\tapps/web/src/components/settings/ConnectionsSettings.logic.ts
100644 070294f98b80f31fbb91a6e6a4556f2d55b225b2 3\tapps/web/src/components/settings/ConnectionsSettings.logic.ts
100644 f6fa7382496c2198b297e319886bf4a08970eb92 1\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7cb7dc2b2e2abb8acacf48bc73791315e9331c24 2\tapps/web/src/components/settings/SettingsPanels.tsx
100644 c3e3d2d6a4d0e1bf3be5ba23e0eba31c41a28801 3\tapps/web/src/components/settings/SettingsPanels.tsx
100644 7ed72cfa3f02cda245671fa36b815c3bbc416dcb 1\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 09db3b555643001b523f9cae09f7f496fe0e9894 2\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 3f5ed56f2c9d1dabbf568a0d869eaa21a0493123 3\tapps/web/src/components/settings/UpdateTrackSwitchDialog.tsx
100644 bf95ddc2484ff00fb8da71ada3aa3ffa9a491888 1\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 1c2d737e31dbaa4b77359a0860cd948e1344f62e 2\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 d65ae4b9ed0c7974794ff592d7cb82120d3f1294 3\tapps/web/src/components/sidebar/SidebarUpdatePill.tsx
100644 22f5629239cc72661debaf17746fabb108ea6018 1\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 2ca896a6aeecb2f0a2feafa95bc52d2cb0573207 2\tapps/web/src/components/sidebar/useUpdateEverything.ts
100644 25d25741d57eda734db17d436912d42cc4a19850 3\tapps/web/src/components/sidebar/useUpdateEverything.ts
""".strip()

EXPECTED_BLOBS_018 = {
    LOGIC: "d5e68c411663f1176f456e5d5ce5dd70046b1b89",
    CONNECTIONS: "b85ae351ae57ca61f144fa387b3e3df1c08a092b",
    SETTINGS: "cf09b2d8a5de846c23f06c7e8e0a86538c775172",
    SWITCH: "0a3deffb3f3dae1d3a8c5b9444f6fe4a185eb0be",
    PILL: "7b3a6a935a0ef41a46d870d1b87d55bce80290c1",
    HOOK: "b607cfed9dcdc253ec28e4c97e48feb1c2060153",
}


def _rewrite_logic(source):
    return (
        source.replace(
            'import { desktopTrackMismatchText } from "@t3tools/client-runtime/state/server";',
            """import {
  describeReadinessGate,
  installed,
  isDownloadedInstallState,
  isInstallReady,
  isStableVersion,
  prepare,
  type FrontendReadiness,
} from "../fork";
import { desktopTrackMismatchText } from "@t3tools/client-runtime/state/server";""",
            1,
        )
        .replace(
            """export function resolveDesktopUpdateButtonAction(
  state: DesktopUpdateState,
): DesktopUpdateButtonAction {
  if (
    state.downloadedVersion &&
    (state.status === "downloaded" ||
      (state.status === "error" &&
        (state.errorContext === null || state.errorContext === "install")))
  ) {
    return "install";
  }
  if (state.status === "available") {
    return "download";
  }
  if (state.status === "error") {
    if (state.errorContext === "download" && state.availableVersion) {
      return "download";
    }
  }
  return "none";
}""",
            """export function resolveDesktopUpdateButtonAction(
  state: DesktopUpdateState,
  readiness?: FrontendReadiness,
): DesktopUpdateButtonAction {
  if (isDownloadedInstallState(state)) {
    if (installed() && !isInstallReady(state, readiness)) {
      return "none";
    }
    return "install";
  }
  if (state.status === "available") {
    if (installed() && state.availableVersion && !isStableVersion(state.availableVersion)) {
      return "none";
    }
    return "download";
  }
  if (state.status === "error") {
    if (state.errorContext === "download" && state.availableVersion) {
      if (installed() && !isStableVersion(state.availableVersion)) {
        return "none";
      }
      return "download";
    }
  }
  return "none";
}""",
            1,
        )
        .replace(
            """export function getDesktopUpdateButtonTooltip(
  state: DesktopUpdateState,
  resolve: MessageResolver = mSource,
): string {""",
            """export function getDesktopUpdateButtonTooltip(
  state: DesktopUpdateState,
  resolve: MessageResolver = mSource,
  readiness?: FrontendReadiness,
): string {
  if (installed() && isDownloadedInstallState(state) && !isInstallReady(state, readiness)) {
    return describeReadinessGate(state.downloadedVersion, readiness);
  }
  if (
    installed() &&
    state.availableVersion &&
    (state.status === "available" ||
      (state.status === "error" && state.errorContext === "download")) &&
    !isStableVersion(state.availableVersion)
  ) {
    return describeReadinessGate(state.availableVersion, readiness);
  }""",
            1,
        )
        .replace(
            """export function getDesktopUpdateCardTitle(
  state: DesktopUpdateState,
  resolve: MessageResolver = mSource,
): string {
  if (
    state.errorContext === null &&
    state.notAppliedVersion !== getDesktopUpdateDownloadedVersion(state)
  ) {
    if (state.status === "available") return resolve(msg("Update ready to download"));
    if (state.status === "downloaded") return resolve(msg("Update ready to install"));
  }
  return getDesktopUpdateButtonTooltip(state, resolve);
}""",
            """export function getDesktopUpdateCardTitle(
  state: DesktopUpdateState,
  resolve: MessageResolver = mSource,
  readiness?: FrontendReadiness,
): string {
  if (installed() && state.downloadedVersion && !isInstallReady(state, readiness)) {
    return getDesktopUpdateButtonTooltip(state, resolve, readiness);
  }
  if (
    state.errorContext === null &&
    state.notAppliedVersion !== getDesktopUpdateDownloadedVersion(state)
  ) {
    if (state.status === "available") return resolve(msg("Update ready to download"));
    if (state.status === "downloaded") return resolve(msg("Update ready to install"));
  }
  return getDesktopUpdateButtonTooltip(state, resolve, readiness);
}""",
            1,
        )
        .replace(
            "    const result = await bridge.installUpdate(expectedVersion);",
            "    const result = await bridge.installUpdate(await prepare(expectedVersion));",
            1,
        )
    )


def _rewrite_connections(source):
    return source.replace(
        'import {\n  getDesktopUpdateDownloadedVersion,',
        'import { installed, isDownloadedInstallState, isInstallReady } from "../../fork";\n'
        'import {\n  getDesktopUpdateDownloadedVersion,',
        1,
    ).replace(
        "  const action = resolveDesktopUpdateButtonAction(state);",
        """  const action = resolveDesktopUpdateButtonAction(state);
  if (installed() && isDownloadedInstallState(state) && !isInstallReady(state)) {
    return resolve(
      msg`Update ${{ version: state.downloadedVersion ?? "" }} waiting for custom frontend`,
    );
  }""",
        1,
    )


def _rewrite_settings(source):
    return (
        source.replace(
            'import { useRef, useState } from "react";',
            """import {
  describeReadinessGate,
  getReadiness,
  installed,
  openConfigureDialog,
  refreshReadiness,
  subscribeReadiness,
} from "../../fork";
import { useRef, useState, useSyncExternalStore } from "react";""",
            1,
        )
        .replace(
            """  const updateState = useDesktopUpdateState();
  const [switchChannel, setSwitchChannel] = useState<DesktopUpdateChannel | null>(null);""",
            """  const updateState = useDesktopUpdateState();
  const readiness = useSyncExternalStore(subscribeReadiness, getReadiness);
  const customFrontend = Boolean(installed());
  const [switchChannel, setSwitchChannel] = useState<DesktopUpdateChannel | null>(null);""",
            1,
        )
        .replace(
            '    const action = updateState ? resolveDesktopUpdateButtonAction(updateState) : "none";',
            '    const action = updateState ? resolveDesktopUpdateButtonAction(updateState, readiness) : "none";',
            1,
        )
        .replace(
            """    if (typeof bridge.checkForUpdate !== "function") return;
    void checkProviderUpdates();""",
            """    if (typeof bridge.checkForUpdate !== "function") return;
    if (customFrontend) void refreshReadiness({ force: true });
    void checkProviderUpdates();""",
            1,
        )
        .replace(
            """  const action = updateState ? resolveDesktopUpdateButtonAction(updateState) : "none";
  const disabledReason = getDesktopUpdateDisabledReason(updateState, updatesDenial, messages);
  const buttonTooltip =
    action === "none" && disabledReason !== null
      ? null
      : updateState
        ? getDesktopUpdateButtonTooltip(updateState, messages)
        : null;""",
            """  const action = updateState ? resolveDesktopUpdateButtonAction(updateState, readiness) : "none";
  const disabledReason = getDesktopUpdateDisabledReason(updateState, updatesDenial, messages);
  const buttonTooltip =
    action === "none" && disabledReason !== null
      ? null
      : updateState
        ? getDesktopUpdateButtonTooltip(updateState, messages, readiness)
        : null;""",
            1,
        )
        .replace(
            """    ) : (
      (disabledReason ?? gt`Current version of the application.`)
    );

  return (""",
            """    ) : (
      (disabledReason ?? gt`Current version of the application.`)
    );

  const customFrontendDescription = (() => {
    if (readiness.status === "checking") {
      return readiness.target
        ? gt`Checking published custom frontend availability for ${{ version: readiness.target }}…`
        : gt`Checking custom frontend availability…`;
    }
    if (readiness.status === "ready" && readiness.target) {
      return readiness.distribution
        ? gt`Verified stable build for ${{ version: readiness.target }} in ${{ distribution: readiness.distribution }}.`
        : gt`Verified custom frontend build ready for ${{ version: readiness.target }}.`;
    }
    if (readiness.status === "verification-error") {
      const reason = readiness.reason ?? describeReadinessGate(readiness.target, readiness);
      return readiness.step
        ? gt`Verification failed (${{ step: readiness.step }}): ${{ reason }}`
        : reason;
    }
    if (
      readiness.status === "pending" ||
      readiness.status === "offline" ||
      readiness.status === "missing-config" ||
      readiness.status === "unsupported"
    ) {
      return readiness.reason ?? describeReadinessGate(readiness.target, readiness);
    }
    return gt`Desktop updates wait until a compatible stable custom frontend build is verified.`;
  })();

  const handleRestoreBundledFrontend = async () => {
    const bridge = window.desktopBridge;
    if (!bridge?.restoreBundledFrontend) return;
    const confirmed = await ensureLocalApi()
      .dialogs.confirm(
        gt`Switch to the bundled frontend and reload this window?\n\nYour desktop version will not change until you install an update from the bundled frontend.`,
        { initialFocus: "cancel" },
      )
      .catch(() => false);
    if (!confirmed) return;
    void bridge.restoreBundledFrontend();
  };

  return (""",
            1,
        )
        .replace(
            """                <SelectItem
                  hideIndicator
                  value="nightly"
                  disabled={nightlyDeniedBy !== undefined && selectedUpdateChannel !== "nightly"}
                >""",
            """                <SelectItem
                  hideIndicator
                  value="nightly"
                  disabled={
                    (nightlyDeniedBy !== undefined || customFrontend) &&
                    selectedUpdateChannel !== "nightly"
                  }
                >""",
            1,
        )
        .replace(
            "      {hasDesktopBridge ? <CliCommandSettingsRow /> : null}",
            """      {customFrontend ? (
        <>
          <SettingsRow
            title={gt`Custom frontend updates`}
            description={customFrontendDescription}
            control={
              <div className="flex items-center gap-2">
                {readiness.status === "missing-config" ? (
                  <Button size="sm" variant="outline" onClick={() => openConfigureDialog()}>
                    <T>Configure hook…</T>
                  </Button>
                ) : null}
                <Button
                  size="sm"
                  variant="outline"
                  disabled={readiness.status === "checking"}
                  onClick={() => void refreshReadiness({ force: true })}
                >
                  {readiness.status === "checking" ? <T>Checking…</T> : <T>Retry</T>}
                </Button>
              </div>
            }
          />
          {typeof window !== "undefined" &&
          typeof window.desktopBridge?.restoreBundledFrontend === "function" ? (
            <SettingsRow
              title={gt`Custom frontend recovery`}
              description={gt`Switch back to the bundled T3 Code frontend. Reloads this window without installing desktop updates.`}
              control={
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => void handleRestoreBundledFrontend()}
                >
                  <T>Switch to bundled frontend</T>
                </Button>
              }
            />
          ) : null}
        </>
      ) : null}
      {hasDesktopBridge ? <CliCommandSettingsRow /> : null}""",
            1,
        )
    )


def _rewrite_switch(source):
    return (
        source.replace(
            'import { thrownErrorMessage } from "@t3tools/client-runtime/errors";',
            'import { installed, isStableVersion } from "../../fork";\nimport { thrownErrorMessage } from "@t3tools/client-runtime/errors";',
            1,
        )
        .replace(
            """  const label = channelSwitchLabel(release.channel, m);
  const idle = nothingToMove(""",
            """  const label = channelSwitchLabel(release.channel, m);
  const customFrontendNightlyBlocked =
    installed() && release.channel === "nightly"
      ? gt`Nightly desktop builds are not supported on a custom frontend.`
      : null;
  const idle = nothingToMove(""",
            1,
        )
        .replace(
            """                if (
                  downloadedVersion === null ||
                  !acceptsTrackSwitchRelease(downloadedVersion, release.channel, release.version)
                ) {""",
            """                if (
                  downloadedVersion === null ||
                  (installed() && !isStableVersion(downloadedVersion)) ||
                  !acceptsTrackSwitchRelease(downloadedVersion, release.channel, release.version)
                ) {""",
            1,
        )
        .replace(
            "      disabledReason={switchesLocal && localBlocked !== null ? localBlocked : idle.disabledReason}",
            """      disabledReason={
        customFrontendNightlyBlocked ??
        (switchesLocal && localBlocked !== null ? localBlocked : idle.disabledReason)
      }""",
            1,
        )
    )


def _rewrite_pill(source):
    return (
        source.replace(
            'import { type ComponentProps, type ReactNode, useId, useRef, useState } from "react";',
            """import {
  getReadiness,
  installed,
  isInstallReady,
  isPreparationCancelled,
  isTargetReady,
  refreshReadiness,
  safePreparationError,
  subscribeReadiness,
} from "../../fork";
import {
  type ComponentProps,
  type ReactNode,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";""",
            1,
        )
        .replace(
            "    if (result.completed && notifyDownloaded) {",
            "    if (result.completed && notifyDownloaded && (!installed() || isInstallReady(result.state))) {",
            1,
        )
        .replace(
            """  } catch (error) {
    const m = await getMessages();
    reportError(
      m(msg("Could not install update")),
      thrownErrorMessage(error, m) ?? m(msg("Install failed.")),
    );
    return false;
  }""",
            """  } catch (error) {
    if (isPreparationCancelled(error)) return false;
    const m = await getMessages();
    reportError(
      m(msg("Could not install update")),
      safePreparationError(thrownErrorMessage(error, m) ?? error, m(msg("Install failed."))),
    );
    return false;
  }""",
            1,
        )
        .replace(
            """  const action = state ? resolveDesktopUpdateButtonAction(state) : "none";
  const isDownloading = state?.status === "downloading";
  const localUpdateVersion =
    state && action !== "none" ? getDesktopUpdateDownloadedVersion(state) : null;""",
            """  const readiness = useSyncExternalStore(subscribeReadiness, getReadiness);
  const action = state ? resolveDesktopUpdateButtonAction(state, readiness) : "none";
  const isDownloading = state?.status === "downloading";
  const rawLocalUpdateVersion =
    state && action === "download"
      ? state.availableVersion
      : state && action !== "none"
        ? getDesktopUpdateDownloadedVersion(state)
        : null;
  const desktopReadyForEverything =
    rawLocalUpdateVersion !== null &&
    (!installed() ||
      (action === "install"
        ? isInstallReady(state, readiness)
        : isTargetReady(rawLocalUpdateVersion, readiness)));
  const localUpdateVersion = desktopReadyForEverything ? rawLocalUpdateVersion : null;""",
            1,
        )
        .replace(
            "        ? getDesktopUpdateButtonTooltip(state, messages)",
            "        ? getDesktopUpdateButtonTooltip(state, messages, readiness)",
            1,
        )
        .replace(
            """    setProviderCheck("button");
    const providersChecked = checkProviderUpdates().finally(() => setProviderCheck(null));""",
            """    setProviderCheck("button");
    if (installed()) void refreshReadiness({ force: true });
    const providersChecked = checkProviderUpdates().finally(() => setProviderCheck(null));""",
            1,
        )
        .replace(
            """      everything.run({
        ...(bridge && action === "download"
          ? {
              downloadLocal: (reportError) =>
                downloadLocalUpdate(bridge, { notifyDownloaded: false, reportError }),
            }
          : {}),
        ...(bridge && action !== "none"
          ? {
              installLocal: (reportError, version) =>
                installLocalUpdate(bridge, version, reportError),
            }
          : {}),
      }),""",
            """      everything.run({
        ...(bridge && desktopReadyForEverything && action === "download"
          ? {
              downloadLocal: (reportError) =>
                downloadLocalUpdate(bridge, { notifyDownloaded: false, reportError }),
            }
          : {}),
        ...(bridge && desktopReadyForEverything && action !== "none"
          ? {
              installLocal: (reportError, version) =>
                installLocalUpdate(bridge, version, reportError),
            }
          : {}),
      }),""",
            1,
        )
        .replace(
            """    if (result._tag === "Failure") {
      const error = squashAtomCommandFailure(result);
      toastManager.add(
        stackedThreadToast({
          type: "error",
          title: gt`Could not update everything`,
          description: thrownErrorMessage(error, messages) ?? gt`An unexpected error occurred.`,
        }),
      );
    }""",
            """    if (result._tag === "Failure") {
      const error = squashAtomCommandFailure(result);
      if (!isPreparationCancelled(error)) {
        toastManager.add(
          stackedThreadToast({
            type: "error",
            title: gt`Could not update everything`,
            description: safePreparationError(
              thrownErrorMessage(error, messages) ?? error,
              gt`An unexpected error occurred.`,
            ),
          }),
        );
      }
    }""",
            1,
        )
        .replace(
            """            {...(run.localVersion === null &&
            action === "install" &&
            localUpdateVersion !== null &&
            window.desktopBridge""",
            """            {...(run.localVersion === null &&
            action === "install" &&
            localUpdateVersion !== null &&
            window.desktopBridge &&
            (!installed() || isInstallReady(state, readiness))""",
            1,
        )
    )


def _rewrite_hook(source):
    return (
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
            """import {
  installed,
  isPreparationCancelled,
  isStableVersion,
  prepare,
  safePreparationError,
} from "../../fork";
import { APP_VERSION }""",
            1,
        )
        .replace(
            """        const outcome = await runUpdateEverything({
          prepareLocal: () =>
            downloadLocal ? downloadLocal(reportLocalError) : Promise.resolve(localVersion),""",
            """        let pinned: string | undefined;
        if (installLocal && installed()) {
          try {
            if (channelSwitch && channelSwitch.channel === "nightly") {
              throw new Error(
                resolve(msg("Nightly desktop updates are not supported on a custom frontend.")),
              );
            }
            const downloaded = downloadLocal ? await downloadLocal(reportLocalError) : undefined;
            if (downloadLocal && !downloaded) {
              throw new Error(
                safePreparationError(
                  localFailures.join(" "),
                  resolve(msg("Could not download update.")),
                ),
              );
            }

            const expected =
              downloaded ?? (channelSwitch ? undefined : (localVersion ?? undefined));
            if (
              channelSwitch &&
              expected &&
              (!isStableVersion(expected) ||
                !acceptsTrackSwitchRelease(expected, channelSwitch.channel, channelSwitch.version))
            ) {
              throw new Error(resolve(msg("Desktop download changed. Retry.")));
            }

            pinned = await prepare(expected);
            if (
              !pinned ||
              !isStableVersion(pinned) ||
              (channelSwitch &&
                !acceptsTrackSwitchRelease(pinned, channelSwitch.channel, channelSwitch.version))
            ) {
              throw new Error(resolve(msg("Desktop download changed. Retry.")));
            }
          } catch (prepError) {
            if (isPreparationCancelled(prepError)) {
              setUpdateEverythingRun(() => null);
              return;
            }
            throw new Error(
              safePreparationError(
                prepError,
                resolve(msg("Could not prepare the custom frontend update.")),
              ),
              { cause: prepError },
            );
          }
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
        .replace(
            """      } catch (error) {
        setUpdateEverythingRun(() => null);
        throw error;
      }""",
            """      } catch (error) {
        setUpdateEverythingRun(() => null);
        if (isPreparationCancelled(error)) return;
        throw error;
      }""",
            1,
        )
    )


REWRITERS = {
    LOGIC: _rewrite_logic,
    SETTINGS: _rewrite_settings,
    SWITCH: _rewrite_switch,
    PILL: _rewrite_pill,
    HOOK: _rewrite_hook,
}


def resolve_reviewed_conflicts(install, tree):
    def git(*args):
        return install.git(*args, cwd=tree)

    conflicts = git("ls-files", "--unmerged")
    if conflicts == CONFLICTS:
        expected = EXPECTED_BLOBS
        rewriters = REWRITERS
    elif conflicts == CONFLICTS_018:
        expected = EXPECTED_BLOBS_018
        rewriters = {**REWRITERS, CONNECTIONS: _rewrite_connections}
    else:
        return False

    paths = sorted({row.split("\t")[1] for row in conflicts.splitlines()})
    git("checkout", "--ours", "--", *paths)
    for path, rewrite in rewriters.items():
        target = tree / path
        target.write_text(rewrite(target.read_text()))

    # Reject even a partial substitution before staging and restore conflict markers.
    for path, expected_blob in expected.items():
        if git("hash-object", path) != expected_blob:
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
