import { expect, it } from "vite-plus/test";
import { watchStartup } from "./forkStartup";

it("recognizes a fatal exception in this frontend before mount", () => {
  const events = new EventTarget();
  const calls: string[] = [];
  const startup = watchStartup(events, async () => calls.push("failed"));
  const fire = (filename: string, error: Error) =>
    events.dispatchEvent(new ErrorEvent("error", { filename, error }));
  fire("https://external.invalid/assets/main.js", new Error("another app"));
  fire("/assets/main.js", new TypeError("Failed to fetch"));
  events.dispatchEvent(new Event("offline"));
  expect(calls).toEqual([]);
  fire("/assets/main.js", new Error("initialization failed"));
  expect(calls).toEqual(["failed"]);
  startup.stop();
});

it("requests only verification for local script and style load failures before mount", () => {
  const root = document.createElement("div");
  const calls: string[] = [];
  const fail = (tag: string, url: string) => {
    const node = document.createElement(tag);
    node.setAttribute("rel", "stylesheet");
    node.setAttribute(tag === "link" ? "href" : "src", url);
    root.append(node);
    node.dispatchEvent(new Event("error"));
  };
  const startup = watchStartup(root, async (verifyOnly) =>
    calls.push(verifyOnly ? "verify" : "failed"),
  );
  fail("script", "https://external.invalid/assets/main.js");
  fail("img", "/assets/image.png");
  fail("script", "/api/data");
  expect(calls).toEqual([]);
  fail("script", "/assets/main.js");
  expect(calls).toEqual(["verify"]);
  startup.stop();
  const next = watchStartup(root, async (verifyOnly) =>
    calls.push(verifyOnly ? "verify" : "failed"),
  );
  next.stop();
  fail("link", "/assets/styles.css");
  expect(calls).toEqual(["verify"]);
  watchStartup(root, async (verifyOnly) => calls.push(verifyOnly ? "verify" : "failed"));
  fail("link", "/assets/styles.css");
  expect(calls).toEqual(["verify", "verify"]);
});

it("verifies an ambiguous local import without treating it as a startup exception", async () => {
  const calls: string[] = [];
  const startup = watchStartup(new EventTarget(), async (verifyOnly) =>
    calls.push(verifyOnly ? "verify" : "failed"),
  );
  await startup.failed(new Response(null, { status: 503 }));
  const prefix = "Failed to fetch dynamically imported module: ";
  await startup.failed(new TypeError(prefix + "https://external.invalid/assets/main.js"));
  expect(calls).toEqual([]);
  await startup.failed(new TypeError(prefix + "/assets/main.js"));
  expect(calls).toEqual(["verify"]);
  await startup.failed(new Error("entry threw"));
  expect(calls).toEqual(["verify", "failed"]);
});
