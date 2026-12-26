import type { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { useRouter } from "@tanstack/react-router";
import { createElement, useEffect, useState } from "react";

import {
  isSameCaptureTarget,
  resolveExistingSnapShotTarget,
} from "./components/desktop/SnapShotCoordinator";
import { type DraftId, useComposerDraftStore } from "./composerDraftStore";
import { installed, setFixHandler } from "./fork";
import { useHandleNewThread } from "./hooks/useHandleNewThread";
import { useStableCallback } from "./hooks/useStableCallback";
import { useThreadRouteTarget } from "./hooks/useThreadRouteTarget";
import { resolveThreadActionProjectRef } from "./lib/chatThreadActions";
import { dispatchSnapShotComposerFocus } from "./lib/desktopSnapShot";
import { buildThreadRouteParams } from "./threadRoutes";

type FixTarget = DraftId | ReturnType<typeof scopeThreadRef>;

/** Adds the prompt below anything already written. Resolves to null when no thread can take it. */
export async function deliverFixPrompt(
  prompt: string,
  threads: {
    readonly existing: FixTarget | null;
    readonly show: (target: FixTarget) => Promise<void>;
    readonly create: () => Promise<DraftId | null>;
  },
): Promise<(() => void) | null> {
  const target = threads.existing ?? (await threads.create());
  if (!target) return null;
  if (threads.existing) await threads.show(threads.existing);
  const store = useComposerDraftStore.getState();
  const written = store.getComposerDraft(target)?.prompt.trimEnd();
  store.setPrompt(target, written ? `${written}\n\n${prompt}` : prompt);
  return dispatchSnapShotComposerFocus;
}

function Active() {
  const route = useThreadRouteTarget();
  const router = useRouter();
  const { activeDraftThread, activeThread, defaultProjectRef, handleNewThread, routeThreadRef } =
    useHandleNewThread();
  // Same choice as a snapshot: the last thread or draft on screen, even from other routes.
  const current = route ? (route.kind === "server" ? route.threadRef : route.draftId) : null;
  const [last, setLast] = useState<FixTarget | null>(current);
  if (current && (last === null || !isSameCaptureTarget(current, last))) setLast(current);

  const deliver = useStableCallback((prompt: string) =>
    deliverFixPrompt(prompt, {
      existing: last && resolveExistingSnapShotTarget(last, routeThreadRef),
      show: (target) =>
        typeof target === "string"
          ? router.navigate({ to: "/draft/$draftId", params: { draftId: target } })
          : router.navigate({
              to: "/$environmentId/$threadId",
              params: buildThreadRouteParams(target),
            }),
      create: async () => {
        const projectRef = resolveThreadActionProjectRef({
          activeDraftThread,
          activeThread: activeThread ?? undefined,
          defaultProjectRef,
          handleNewThread,
        });
        return projectRef ? ((await handleNewThread(projectRef))?.draftId ?? null) : null;
      },
    }),
  );
  // oxlint-disable-next-line t3code/no-unreasoned-state-sync -- registers this window's composer with the updater, which runs outside React
  useEffect(() => setFixHandler(deliver), [deliver]);
  return null;
}

/** Lets a failed update hand its fix prompt to a thread. Nothing is sent until the user does. */
export function FrontendFixCoordinator() {
  return installed() ? createElement(Active) : null;
}
