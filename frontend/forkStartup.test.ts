import { expect, it } from "vite-plus/test";
import { startMain, watchStartup } from "./forkStartup";

it("reports a rejected entry import once and contains delivery errors", async () => {
  const calls: string[] = [];
  const startup = watchStartup(new EventTarget(), async () => {
    calls.push("failed");
    throw new Error("private diagnostic");
  });
  await startup.failed(new SyntaxError("Bad module"));
  await startup.failed(new Error("second error"));
  expect(calls).toEqual(["failed"]);
});

it("ignores transport errors and stops on mount", async () => {
  const calls: string[] = [];
  const startup = watchStartup(new EventTarget(), async () => calls.push("failed"));
  await startup.failed(new TypeError("Failed to fetch"));
  await startup.failed(new Error("Connection lost"));
  await startup.failed(new DOMException("Aborted", "AbortError"));
  startup.stop();
  await startup.failed(new Error("later"));
  expect(calls).toEqual([]);
});

it("distinguishes entry failure from a rejected request during route setup", async () => {
  const calls: unknown[] = [];
  const failed = (error: unknown) => calls.push(error);
  const request = new Error("Unavailable");
  await expect(startMain(async () => ({ startup: Promise.reject(request) }), failed)).rejects.toBe(
    request,
  );
  expect(calls).toEqual([]);
  const entry = new SyntaxError("Bad module");
  await expect(startMain(() => Promise.reject(entry), failed)).rejects.toBe(entry);
  expect(calls).toEqual([entry]);
});
