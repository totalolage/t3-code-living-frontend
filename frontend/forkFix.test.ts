import { scopeThreadRef } from "@t3tools/client-runtime/environment";
import { EnvironmentId, ThreadId } from "@t3tools/contracts";
import { expect, it } from "vite-plus/test";

import { DraftId, useComposerDraftStore } from "./composerDraftStore";
import { deliverFixPrompt } from "./forkFix";

function recordThreads(existing: DraftId | ReturnType<typeof scopeThreadRef> | null) {
  const calls: Array<string> = [];
  return {
    calls,
    threads: {
      existing,
      show: async () => void calls.push("show"),
      create: async () => {
        calls.push("create");
        return DraftId.make("fix-created");
      },
    },
  };
}

const promptOf = (target: Parameters<typeof deliverFixPrompt>[1]["existing"]) =>
  target && useComposerDraftStore.getState().getComposerDraft(target)?.prompt;

it("shows the existing thread and keeps what is written there", async () => {
  const thread = scopeThreadRef(EnvironmentId.make("fix-env"), ThreadId.make("fix-thread"));
  useComposerDraftStore.getState().setPrompt(thread, "My own text\n");
  const { calls, threads } = recordThreads(thread);

  expect(await deliverFixPrompt("Fix it", threads)).toBeTypeOf("function");
  expect(promptOf(thread)).toBe("My own text\n\nFix it");
  expect(calls).toEqual(["show"]);
});

it("opens a new thread when none exists", async () => {
  const { calls, threads } = recordThreads(null);

  expect(await deliverFixPrompt("Fix it", threads)).toBeTypeOf("function");
  expect(promptOf(DraftId.make("fix-created"))).toBe("Fix it");
  expect(calls).toEqual(["create"]);
});

it("reports when no thread can be opened", async () => {
  const { threads } = recordThreads(null);

  expect(await deliverFixPrompt("Fix it", { ...threads, create: async () => null })).toBeNull();
});
