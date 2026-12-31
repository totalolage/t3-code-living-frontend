import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import vm from "node:vm";

// Run the actual bootstrap and RPC gate with a per-window bridge and stock atom shapes.
function renderer({
  currentVersion = "1.0.0",
  downloaded = "1.0.1",
  initialDownloaded = "1.0.1",
  updateStatus = "downloaded",
  host = "here",
  metaHost = "here",
  generation = "old",
  hook = "/api/hooks/wf-frontend-v1.update/fixture",
  result = {},
  probeResult = null,
  status = "completed",
  steps = null,
  runDetail = null,
  cancel = false,
  customFrontend = true,
  online = true,
  files = {},
  acceptedHook = null,
  clipboardFails = false,
} = {}) {
  const values = new Map();
  if (hook !== null) values.set("frontend-v1" + metaHost, hook);
  const storage = {
    getItem: k => values.get(k) ?? null,
    setItem: (k, v) => values.set(k, v),
    removeItem: k => values.delete(k),
  };
  const posts = [];
  const hookCalls = [];
  const copied = [];
  const dialogs = [];
  const styles = [];
  const updateListeners = new Set();
  const windowListeners = new Map();
  const scheduledTimers = [];
  let timerId = 0;
  let reads = 0;
  let reloads = 0;
  let activeIdentity = { generation, host: metaHost };
  let currentDownloaded = initialDownloaded;
  let laterDownloaded = downloaded;
  let currentUpdateStatus = updateStatus;
  let installedCalls = [];
  let isOnline = online;

  function makeElement(tag) {
    const attrs = new Map();
    const listeners = new Map();
    const styleProps = new Map();
    const el = {
      tagName: tag.toUpperCase(),
      id: "",
      type: "",
      textContent: "",
      value: "",
      open: false,
      children: [],
      attributes: attrs,
      styleProps,
      style: {
        setProperty(name, val) { styleProps.set(name, val); },
        getPropertyValue(name) { return styleProps.get(name) ?? ""; },
      },
      setAttribute(name, val) { attrs.set(name, String(val)); },
      getAttribute(name) { return attrs.get(name) ?? null; },
      addEventListener(type, fn) {
        const list = listeners.get(type) ?? [];
        list.push(fn);
        listeners.set(type, list);
      },
      dispatchEvent(ev) {
        const list = listeners.get(ev.type) ?? [];
        for (const fn of list) fn(ev);
      },
      append(...children) { this.children.push(...children); },
      prepend(...children) { this.children.unshift(...children); },
      remove() { this.removed = true; },
      close() {
        if (!this.open) return;
        this.open = false;
        this.onclose?.();
      },
      showModal() { this.open = true; },
      focus() { el.focused = true; context.document.activeElement = el; },
      setCustomValidity(msg) { el.validityMessage = msg; },
      reportValidity() { el.validityReported = true; },
      querySelectorAll(selector) {
        const out = [];
        const walk = node => {
          if (!node || typeof node !== "object") return;
          if (node.tagName === "BUTTON" || node.tagName === "INPUT") out.push(node);
          for (const child of node.children ?? []) walk(child);
        };
        walk(el);
        return out;
      },
    };
    if (tag === "dialog") dialogs.push(el);
    return el;
  }

  const bridge = {
    isCustomFrontend: () => customFrontend,
    getUpdateState: async () => ({
      currentVersion,
      status: currentUpdateStatus,
      availableVersion: reads === 0 ? currentDownloaded : laterDownloaded,
      downloadedVersion: reads++ === 0 ? currentDownloaded : laterDownloaded,
      errorContext: null,
    }),
    onUpdateState: listener => {
      updateListeners.add(listener);
      return () => updateListeners.delete(listener);
    },
    installUpdate: async version => {
      installedCalls.push(version);
      return { accepted: true, completed: true, state: { currentVersion, downloadedVersion: version, status: "downloaded" } };
    },
    getLocalEnvironmentBootstraps: () => [
      { id: "remote", httpBaseUrl: "https://example.invalid" },
      { id: "primary", httpBaseUrl: "http://127.0.0.1:8080" },
    ],
  };

  let runCounter = 0;
  const runPayloads = new Map();

  const context = vm.createContext({
    crypto,
    URL,
    AbortSignal,
    DOMException,
    Response,
    localStorage: storage,
    sessionStorage: storage,
    navigator: {
      clipboard: { writeText: async text => { if (clipboardFails) throw new Error("denied"); copied.push(text); } },
      get onLine() { return isOnline; },
    },
    clearTimeout(id) {
      const entry = scheduledTimers.find(t => t.id === id);
      if (entry) entry.cleared = true;
    },
    window: {
      desktopBridge: bridge,
      addEventListener(type, fn) {
        const list = windowListeners.get(type) ?? [];
        list.push(fn);
        windowListeners.set(type, list);
      },
      removeEventListener(type, fn) {
        const list = windowListeners.get(type) ?? [];
        const idx = list.indexOf(fn);
        if (idx !== -1) list.splice(idx, 1);
      },
      clearTimeout(id) {
        const entry = scheduledTimers.find(t => t.id === id);
        if (entry) entry.cleared = true;
      },
      setTimeout(fn, ms = 0) {
        const id = ++timerId;
        const entry = { id, fn, ms, cleared: false };
        scheduledTimers.push(entry);
        // Long poll timers (e.g. 60s readiness polling) are fired explicitly via firePollTimers().
        if (ms < 10000) {
          setImmediate(() => { if (!entry.cleared) fn(); });
        }
        return id;
      },
    },
    document: {
      activeElement: null,
      documentElement: { dataset: {} },
      head: { append(el) { styles.push(el); } },
      body: { append() {} },
      querySelector: () =>
        activeIdentity ? { content: activeIdentity.generation, dataset: { host: activeIdentity.host } } : null,
      getElementById: id =>
        id === "frontend-v1-dialog-style"
          ? styles.find(s => s.id === id) ?? null
          : { replaceChildren() {} },
      createElement: makeElement,
    },
    location: { origin: "https://ui.invalid", href: "https://ui.invalid/", reload() { reloads++; } },
    fetch: async (url, options) => {
      assert.equal(options.credentials, "omit");
      assert.equal(options.redirect, "error");
      if (Object.hasOwn(files, url)) {
        const file = typeof files[url] === "function" ? files[url](posts) : files[url];
        return file === null ? new Response(null, { status: 404 }) : Response.json(file);
      }
      if (url.startsWith("/")) return Response.json({ target: currentVersion, generation: "new" });
      assert.equal(new URL(url).origin, "http://127.0.0.1:8080");
      if (!options.body) return Response.json({ environmentId: host });
      const body = JSON.parse(options.body);
      const hookPath = new URL(url).pathname;
      hookCalls.push(hookPath);
      if (acceptedHook && hookPath !== acceptedHook) return new Response(null, { status: 404 });
      posts.push(body);
      const runId = "local-run-" + ++runCounter;
      runPayloads.set(runId, body);
      if (cancel && body.action === "prepare") {
        const d = dialogs.at(-1);
        if (d) d.open = false;
      }
      return Response.json({ runId }, { status: 202 });
    },
    primaryEnvironmentIdAtom: "primary",
    environmentSummaries: { connectedEnvironmentIdsAtom: "connected" },
    serverEnvironment: { workflowRun: x => x },
    registry: {
      mount: () => () => {},
      refresh: () => {},
      subscribe: () => () => {},
      get(atom) {
        if (atom === "primary") return "here";
        if (atom === "connected") return ["here"];
        assert.equal(atom.environmentId, "here");
        const req = runPayloads.get(atom.input.runId) ?? posts.at(-1);
        if (req?.action === "probe") {
          const customProbe = typeof probeResult === "function" ? probeResult(req) : probeResult;
          const defaultProbe = {
            ...req,
            ok: true,
            status: "ready",
            code: "ready",
            step: null,
            mode: "distribution",
            distribution: "owner/example-ui",
            revision: "a".repeat(40),
            base: "b".repeat(40),
            digest: "d".repeat(64),
            recipe: 1,
            detail: null,
          };
          return {
            _tag: "Success",
            value: {
              run: {
                workflow: "frontend-v1",
                status: customProbe?.workflowStatus ?? "completed",
                runId: atom.input.runId,
                detail: customProbe?.runDetail ?? null,
                result: customProbe && "rawResult" in customProbe ? customProbe.rawResult : { ...defaultProbe, ...(customProbe ?? {}) },
              },
              steps: customProbe?.steps ?? [],
            },
          };
        }
        return {
          _tag: "Success",
          value: {
            run: {
              workflow: "frontend-v1",
              status,
              runId: atom.input.runId,
              detail: runDetail,
              result: {
                ...req,
                recipe: 1,
                tip: "a".repeat(40),
                base: "b".repeat(40),
                commit: "c".repeat(40),
                digest: "d".repeat(64),
                ...result,
              },
            },
            steps: steps ?? [],
          },
        };
      },
    },
  });

  const load = file =>
    stripTypeScriptTypes(
      readFileSync(
        process.env.FRONTEND_TEST_SRC
          ? process.env.FRONTEND_TEST_SRC + "/" + file + ".ts"
          : new URL("./frontend/" + file + ".ts", import.meta.url),
        "utf8",
      ),
    )
      .replace(/^import .*$/gm, "")
      .replaceAll("export ", "")
      .replaceAll("import.meta.env.APP_VERSION", '"1.0.0"')
      .replaceAll("import.meta.env.PROD", "true")
      .replaceAll('import("./forkRun")', "Promise.resolve(rpc)");

  vm.runInContext(
    'const rpc=(()=>{' +
      load("forkRun") +
      ';return {verifyRun,verifyProbeRun,connected,subscribeConnected}})();' +
      load("forkStartup") + load("fork"),
    context,
  );

  const api = {
    context,
    posts,
    hookCalls,
    copied,
    storage,
    dialogs,
    styles,
    installedCalls,
    dialog: () => dialogs.at(-1),
    reloads: () => reloads,
    cancelRestart: () => {
      const d = dialogs.at(-1);
      if (d) d.open = false;
    },
    setDownloaded: (v, st = "downloaded") => {
      currentDownloaded = v;
      laterDownloaded = v;
      currentUpdateStatus = st;
      reads = 0;
    },
    emitUpdateState: next => {
      currentDownloaded = next.downloadedVersion ?? null;
      laterDownloaded = next.downloadedVersion ?? null;
      currentUpdateStatus = next.status ?? "idle";
      reads = 0;
      for (const listener of updateListeners) listener(next);
    },
    setIdentity: next => { activeIdentity = next; },
    setOnline: val => {
      isOnline = val;
      for (const fn of windowListeners.get(val ? "online" : "offline") ?? []) fn({});
    },
    scheduledTimers,
    firePollTimers: () => {
      const pending = scheduledTimers.filter(t => !t.cleared && t.ms >= 10000);
      for (const t of pending) {
        t.cleared = true;
        t.fn();
      }
      return pending.length;
    },
  };

  return api;
}

test("a local import failure only requests a guarded digest comparison", async () => {
  const ui = renderer();
  await ui.context.beforeMain();
  await vm.runInContext(
    'startupFailed(new TypeError("Failed to fetch dynamically imported module: /assets/main.js"))',
    ui.context,
  );
  assert.equal(ui.posts.length, 1);
  assert.equal(ui.posts[0].action, "failed");
  assert.equal(ui.posts[0].verifyOnly, true);
});

test("the bootstrap can report an exception while evaluating the main module", async () => {
  const ui = renderer({ hook: null, files: {
    "/frontend-hook.json": { host: "here", path: "/api/hooks/wf-frontend-v1.update/fixture" },
  } });
  await ui.context.beforeMain();
  await ui.context.startupFailed(new Error("entry failed"));
  assert.equal(ui.posts.length, 1);
  const { id, ...body } = ui.posts[0];
  assert.ok(id);
  assert.deepEqual(body, { action: "failed", generation: "old", target: "1.0.0", host: "here" });
  assert.doesNotMatch(JSON.stringify(ui.dialogs), /hooks/);
  assert.equal(ui.storage.getItem("frontend-v1here"), null);
  const wrong = renderer({ host: "other" });
  await wrong.context.beforeMain();
  await wrong.context.startupFailed(new Error("entry failed"));
  assert.deepEqual(wrong.hookCalls, []);
});

test("mount disarms failure reporting before connection or health delivery", async () => {
  const ui = renderer();
  await ui.context.beforeMain();
  const health = ui.context.mounted();
  await ui.context.startupFailed(new Error("too late"));
  await health;
  assert.ok(ui.posts.some(({ action }) => action === "healthy"));
  assert.ok(!ui.posts.some(({ action }) => action === "failed"));
});

test("matching bootstrap stays local", async () => {
  const { context, posts } = renderer();
  await context.beforeMain();
  assert.equal(posts.length, 0);
});

test("wait for a matching verified receipt and recheck the download", async () => {
  const { context, posts } = renderer();
  assert.equal(await context.prepare("1.0.1"), "1.0.1");
  assert.equal(posts.some(p => p.action === "probe"), true);
  assert.equal(posts.at(-1).action, "prepare");
  for (const settings of [
    { downloaded: "1.0.2" },
    { result: { id: "stale" } },
    { status: "cancelled" },
    { cancel: true },
    { host: "other" },
  ]) {
    await assert.rejects(renderer(settings).context.prepare("1.0.1"));
  }
  await assert.rejects(context.prepare("1.0.2"));
});

test("activation holds main and reloads at most once per new generation", async () => {
  const { context, posts, reloads } = renderer({ currentVersion: "1.0.2" });
  let entered = false;
  for (let i = 0; i < 2; i++) {
    void context.beforeMain().then(() => { entered = true; });
    for (let j = 0; j < 4; j++) await new Promise(resolve => setImmediate(resolve));
  }
  assert.equal(entered, false);
  assert.equal(reloads(), 1);
  assert.equal(posts[0].action, "activate");
  assert.equal(posts[0].id, posts[1].id);
});

test("a lost response never reuses a completed preparation after retry", async () => {
  const { context, posts } = renderer();
  await context.checkAvailability("1.0.1", { force: true });
  const fetch = context.fetch;
  context.fetch = async (url, options) => {
    const response = await fetch(url, options);
    if (options.body && JSON.parse(options.body).action === "prepare") {
      throw new Error("response lost");
    }
    return response;
  };
  await assert.rejects(context.prepare("1.0.1"));
  context.fetch = fetch;
  await context.checkAvailability("1.0.1", { force: true });
  await context.prepare("1.0.1");
  const prepares = posts.filter(p => p.action === "prepare");
  assert.equal(prepares.length, 2);
  assert.notEqual(prepares[0].id, prepares[1].id);
});

test("production boot failure leaves the native installer disconnected", () => {
  const block = process.env.FRONTEND_TEST_SRC
    ? readFileSync(process.env.FRONTEND_TEST_SRC + "/lib/bootError.ts", "utf8").match(
        /if \(bridge && import\.meta\.env\.PROD\) \{[\s\S]*?\} else if \(bridge\) mountUpdateButton[^;]+;/,
      )[0]
    : readFileSync(new URL("./integration.patch", import.meta.url), "utf8")
        .split("+++ b/apps/web/src/lib/bootError.ts")[1]
        .split("diff --git")[0]
        .split("\n")
        .filter(line => line.startsWith("+"))
        .map(line => line.slice(1))
        .join("\n");
  const updateNote = { hidden: true };
  vm.runInNewContext(block.replace("import.meta.env.PROD", "true"), { bridge: {}, updateNote });
  assert.equal(updateNote.hidden, false);
  assert.match(updateNote.textContent, /Restore Bundled Frontend/);
});

test("cancelling an outstanding POST cannot authorize the next restart", async () => {
  const { context, posts, cancelRestart } = renderer();
  await context.checkAvailability("1.0.1", { force: true });
  const fetch = context.fetch;
  const sent = Promise.withResolvers();
  const resume = Promise.withResolvers();
  let installs = 0;
  let prepareCount = 0;
  context.fetch = async (url, options) => {
    const response = await fetch(url, options);
    if (!options.body) return response;
    const body = JSON.parse(options.body);
    if (body.action !== "prepare") return response;
    prepareCount++;
    if (prepareCount === 1) {
      sent.resolve();
      await resume.promise;
    } else {
      return new Response(null, { status: 409 });
    }
    return response;
  };
  const install = async () => {
    await context.prepare("1.0.1");
    installs++;
  };
  const first = install();
  await sent.promise;
  cancelRestart();
  await assert.rejects(install());
  resume.resolve();
  await assert.rejects(first, /cancelled/i);
  const prepares = posts.filter(p => p.action === "prepare");
  assert.notEqual(prepares[0].id, prepares[1].id);
  assert.equal(installs, 0);
});

test("cold launch waits through missing bootstrap, refused connection and startup 503", async () => {
  const { context, posts, reloads } = renderer({ currentVersion: "1.0.2" });
  const bridge = context.window.desktopBridge;
  const bootstraps = bridge.getLocalEnvironmentBootstraps;
  let reads = 0;
  let probes = 0;
  bridge.getLocalEnvironmentBootstraps = () => (++reads === 1 ? [] : bootstraps());
  const fetch = context.fetch;
  context.fetch = async (url, options) => {
    if (url.endsWith("/.well-known/t3/environment")) {
      assert.equal(options.credentials, "omit");
      assert.equal(options.redirect, "error");
      if (++probes === 1) throw new TypeError("Failed to fetch");
      if (probes === 2) return new Response(null, { status: 503 });
    }
    return fetch(url, options);
  };
  let entered = false;
  void context.beforeMain().then(() => { entered = true; });
  for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(entered, false);
  assert.equal(probes, 3);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].action, "activate");
  assert.equal(reloads(), 1);
});

test("readiness is bounded and fails closed on identity and loopback violations", async () => {
  const { context, posts } = renderer({ host: "other" });
  const bridge = context.window.desktopBridge;
  const fetch = context.fetch;
  let probes = 0;
  context.fetch = (...args) => {
    probes++;
    return fetch(...args);
  };
  await assert.rejects(context.request("activate", "1.0.2"), /Wrong local server/);
  assert.equal(probes, 1);
  bridge.getLocalEnvironmentBootstraps = () => [
    { id: "primary", httpBaseUrl: "https://example.invalid" },
  ];
  await assert.rejects(context.request("activate", "1.0.2"), /Expected local server/);
  let reads = 0;
  bridge.getLocalEnvironmentBootstraps = () => {
    reads++;
    return [];
  };
  await assert.rejects(context.request("activate", "1.0.2"), /Local server unavailable/);
  assert.equal(reads, 21);
  assert.equal(probes, 1);
  assert.equal(posts.length, 0);
});

test("a lost activation response never repeats the POST automatically", async () => {
  const { context, posts } = renderer();
  const fetch = context.fetch;
  context.fetch = async (url, options) => {
    const response = await fetch(url, options);
    if (options.body) throw new TypeError("Failed to fetch");
    return response;
  };
  await assert.rejects(context.request("activate", "1.0.2"), /Workflows/);
  assert.equal(posts.length, 1);
});

test("activation retries a reset after headers without entering old main", async () => {
  const { context, posts, reloads } = renderer({ currentVersion: "1.0.2" });
  const fetch = context.fetch;
  let probes = 0;
  let entered = false;
  context.fetch = async (url, options) => {
    if (url.endsWith("/.well-known/t3/environment") && ++probes === 1) {
      return new Response(
        new ReadableStream({
          start(controller) { controller.error(new TypeError("connection reset")); },
        }),
      );
    }
    return fetch(url, options);
  };
  void context.beforeMain().then(() => { entered = true; });
  for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(entered, false);
  assert.equal(probes, 2);
  assert.equal(posts.length, 1);
  assert.equal(reloads(), 1);
});

test("a changed primary origin must pass its own identity check before delivery", async () => {
  const { context, posts } = renderer();
  let primary = "http://127.0.0.1:8080";
  context.window.desktopBridge.getLocalEnvironmentBootstraps = () => [
    { id: "primary", httpBaseUrl: primary },
  ];
  const fetch = context.fetch;
  const probes = [];
  context.fetch = async (url, options) => {
    if (options.body) return fetch(url, options);
    probes.push(new URL(url).port);
    primary = "http://127.0.0.1:8081";
    return Response.json({ environmentId: probes.length === 1 ? "here" : "other" });
  };
  await assert.rejects(context.request("activate", "1.0.2"), /Wrong local server/);
  assert.deepEqual(probes, ["8080", "8081"]);
  assert.equal(posts.length, 0);
});

test("failed preparation shows styled accessible failure dialog with step and never auto-switches", async () => {
  const view = renderer({
    status: "paused",
    steps: [{ name: "verify", status: "failed", detail: "Bundle digest mismatch" }],
  });
  let restored = 0;
  view.context.window.desktopBridge.restoreBundledFrontend = async () => { restored++; };
  await view.context.checkAvailability("1.0.1", { force: true });
  await assert.rejects(view.context.prepare("1.0.1"), /bundle verification/i);
  assert.equal(restored, 0);

  const failureDialog = view.dialog();
  assert.equal(failureDialog.getAttribute("data-frontend-dialog"), "failure");
  assert.equal(failureDialog.getAttribute("role"), "alertdialog");
  assert.equal(failureDialog.getAttribute("aria-modal"), "true");
  assert.equal(failureDialog.styleProps.get("-webkit-app-region"), "no-drag");
  assert.equal(view.styles.some(s => s.id === "frontend-v1-dialog-style"), true);

  const text = JSON.stringify(failureDialog.children);
  assert.match(text, /bundle verification/i);
  assert.doesNotMatch(text, /\/api\/hooks\//);
  // Clicking Close leaves current UI intact and never switches to bundled UI.
  const buttons = failureDialog.querySelectorAll("button");
  assert.deepEqual(buttons.map(b => b.textContent), ["Close", "Copy fix prompt", "Fix with agent"]);
  buttons[0].onclick();
  assert.equal(failureDialog.open, false);
  assert.equal(restored, 0);
});

test("a failure can be handed to an agent or copied, with nothing private in it", async () => {
  const failed = {
    status: "failed",
    steps: [{ name: "verify", status: "failed", detail: "Digest mismatch in /Users/someone/x via /api/hooks/wf-frontend-v1.update/fixture" }],
  };
  const tick = () => new Promise(resolve => setImmediate(resolve));
  const open = async settings => {
    const view = renderer({ ...failed, ...settings });
    await assert.rejects(view.context.prepare("1.0.1"));
    const [, copy, fix] = view.dialog().querySelectorAll("button");
    return { view, dialog: view.dialog(), copy, fix };
  };

  const { view, dialog, copy, fix } = await open();
  copy.onclick();
  await tick();
  const [prompt] = view.copied;
  assert.equal(copy.textContent, "Copied");
  assert.equal(dialog.open, true);
  assert.match(prompt, /Version: 1\.0\.0 to 1\.0\.1/);
  assert.match(prompt, /Failed step: bundle verification/);
  assert.match(prompt, /Reason: .*Digest mismatch/);
  assert.match(prompt, /Workflow run: local-run-\d+/);
  assert.doesNotMatch(prompt, /someone|api\/hooks/);

  // Without a thread the dialog stays, so the prompt can still be copied.
  fix.onclick();
  await tick();
  assert.equal(dialog.open, true);
  assert.equal(fix.textContent, "No thread available");

  const handed = await open();
  const events = [];
  handed.view.context.setFixHandler(async text => {
    events.push(text);
    return () => events.push(handed.dialog.open ? "focused under dialog" : "focused");
  });
  handed.fix.onclick();
  handed.fix.onclick();
  await tick();
  assert.equal(handed.dialog.open, false);
  assert.equal(events[0].split("\n")[0], prompt.split("\n")[0]);
  assert.equal(events.at(-1), "focused");

  const denied = await open({ clipboardFails: true });
  denied.copy.onclick();
  await tick();
  assert.equal(denied.copy.textContent, "Could not copy");
});

test("cancelled preparation via Cancel or Escape never opens another dialog or installs", async () => {
  for (const mode of ["cancel-button", "escape"]) {
    const view = renderer();
    await view.context.checkAvailability("1.0.1", { force: true });
    const fetch = view.context.fetch;
    const sent = Promise.withResolvers();
    const resume = Promise.withResolvers();
    view.context.fetch = async (url, options) => {
      const response = await fetch(url, options);
      if (options.body && JSON.parse(options.body).action === "prepare") {
        sent.resolve();
        await resume.promise;
      }
      return response;
    };
    const pending = view.context.prepare("1.0.1");
    await sent.promise;
    const progressDialog = view.dialog();
    assert.equal(progressDialog.getAttribute("data-frontend-dialog"), "progress");
    if (mode === "cancel-button") {
      progressDialog.querySelectorAll("button")[0].onclick();
    } else {
      progressDialog.dispatchEvent({ type: "cancel", preventDefault() {} });
    }
    resume.resolve();
    const err = await pending.catch(e => e);
    assert.equal(view.context.isPreparationCancelled(err), true);
    // Must NOT open a failure dialog after cancellation.
    assert.equal(view.dialogs.length, 1);
    assert.equal(view.installedCalls.length, 0);
  }
});

test("readiness lifecycle: no child release -> parent-only -> matching child release without restart", async () => {
  let stage = "no-child";
  const view = renderer({
    currentVersion: "0.1.16",
    initialDownloaded: "0.1.17",
    downloaded: "0.1.17",
    manualTimers: true,
    probeResult: req => {
      if (stage === "no-child") {
        return {
          ...req,
          ok: false,
          status: "pending",
          code: "release_not_published",
          step: "release lookup",
          mode: "distribution",
          distribution: "owner/example-ui",
          detail: "No published stable frontend build for 0.1.17 in owner/example-ui yet.",
        };
      }
      if (stage === "parent-only") {
        return {
          ...req,
          ok: false,
          status: "error",
          code: "manifest_repo_mismatch",
          step: "manifest repository",
          mode: "distribution",
          distribution: "owner/example-ui",
          detail: "Incompatible manifest repository for owner/example-ui",
        };
      }
      return {
        ...req,
        ok: true,
        status: "ready",
        code: "ready",
        step: null,
        mode: "distribution",
        distribution: "owner/example-ui",
        revision: "e".repeat(40),
        base: "b".repeat(40),
        digest: "d".repeat(64),
        recipe: 1,
        detail: null,
      };
    },
  });

  const stop = view.context.startReadinessMonitor();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.context.getReadiness().status, "pending");
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.17", status: "downloaded" }), false);
  // Attempting prepare while pending must never start a prepare workflow or open a dialog.
  await assert.rejects(view.context.prepare("0.1.17"), /owner\/example-ui/);
  assert.equal(view.posts.filter(p => p.action === "prepare").length, 0);
  assert.equal(view.dialogs.length, 0);
  assert.equal(view.installedCalls.length, 0);

  // Stage 2: Parent-only release -> verification-error, still gated.
  stage = "parent-only";
  assert.equal(view.firePollTimers(), 1);
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.context.getReadiness().status, "verification-error");
  assert.equal(view.context.getReadiness().step, "manifest repository");
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.17", status: "downloaded" }), false);
  await assert.rejects(view.context.prepare("0.1.17"), /repository/i);
  assert.equal(view.posts.filter(p => p.action === "prepare").length, 0);

  // Stage 3: Matching verified child release appears on periodic poll without app restart.
  stage = "child-ready";
  assert.equal(view.firePollTimers(), 1);
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(view.context.getReadiness().status, "ready");
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.17", status: "downloaded" }), true);

  // Now prepare runs fresh verification + downloaded-version recheck and succeeds.
  assert.equal(await view.context.prepare("0.1.17"), "0.1.17");
  assert.equal(view.posts.filter(p => p.action === "prepare").length, 1);
  stop();
});

test("distinct states: missing hook never prompts, offline recovers on online, nightly never selected", async () => {
  // Missing hook -> missing-config, NEVER opens configure dialog.
  const noHook = renderer({ hook: null, initialDownloaded: "0.1.17", downloaded: "0.1.17" });
  const missing = await noHook.context.checkAvailability("0.1.17");
  assert.equal(missing.status, "missing-config");
  assert.equal(missing.code, "missing_hook");
  assert.equal(noHook.dialogs.length, 0);
  assert.equal(noHook.posts.length, 0);
  await assert.rejects(noHook.context.prepare("0.1.17"), /not configured/i);
  assert.equal(noHook.dialogs.length, 0);

  // Offline -> distinct offline state, recovers when browser comes online.
  const offlineView = renderer({
    online: false,
    initialDownloaded: "0.1.17",
    downloaded: "0.1.17",
    manualTimers: true,
  });
  const stop = offlineView.context.startReadinessMonitor();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(offlineView.context.getReadiness().status, "offline");
  assert.equal(offlineView.posts.length, 0);
  offlineView.setOnline(true);
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(offlineView.context.getReadiness().status, "ready");
  stop();

  // Nightly target -> unsupported, never probed, never prepared.
  const nightly = renderer({
    initialDownloaded: "0.1.17-nightly.20261216.6339",
    downloaded: "0.1.17-nightly.20261216.6339",
  });
  const nightRes = await nightly.context.checkAvailability("0.1.17-nightly.20261216.6339");
  assert.equal(nightRes.status, "unsupported");
  assert.equal(nightly.posts.length, 0);
  await assert.rejects(nightly.context.prepare("0.1.17-nightly.20261216.6339"), /Nightly/i);
  assert.equal(nightly.posts.length, 0);

  // Legacy bare { ok: true } probe receipt fails closed as verification-error.
  const legacy = renderer({ probeResult: { rawResult: { ok: true } } });
  const legacyRes = await legacy.context.checkAvailability("0.1.17");
  assert.equal(legacyRes.status, "verification-error");
  assert.equal(legacy.context.isInstallReady({ downloadedVersion: "0.1.17" }), false);
});

const installerHook = "/api/hooks/wf-frontend-v1.update/from-installer";
const hookFile = { "/frontend-hook.json": { host: "here", path: installerHook } };

test("a missing hook is taken from the installer without asking", async () => {
  const view = renderer({ hook: null, files: hookFile });
  assert.equal(await view.context.prepare("1.0.1"), "1.0.1");
  assert.equal(view.storage.getItem("frontend-v1here"), installerHook);
  assert.deepEqual([...new Set(view.hookCalls)], [installerHook]);

  const opened = renderer({ hook: null, files: hookFile });
  await opened.context.mounted();
  assert.equal(opened.storage.getItem("frontend-v1here"), installerHook);

  const restarted = renderer({ hook: null, files: hookFile, currentVersion: "1.0.2" });
  void restarted.context.beforeMain();
  for (let i = 0; i < 6; i++) await new Promise(resolve => setImmediate(resolve));
  assert.equal(restarted.posts[0].action, "activate");
});

test("installer hooks for another host or with another shape are ignored", async () => {
  for (const file of [
    { host: "other", path: installerHook },
    { host: "here", path: "/api/hooks/wf-other.update/token" },
    { host: "here", path: "https://example.invalid/api/hooks/wf-frontend-v1.update/token" },
    { host: "here" },
    null,
  ]) {
    const view = renderer({ hook: null, files: { "/frontend-hook.json": file } });
    assert.equal((await view.context.checkAvailability("1.0.1")).code, "missing_hook");
    assert.equal(view.storage.getItem("frontend-v1here"), null);
    assert.equal(view.hookCalls.length, 0);
  }
});

test("a refused hook is replaced by the installer's once", async () => {
  const saved = "/api/hooks/wf-frontend-v1.update/fixture";
  const view = renderer({ files: hookFile, acceptedHook: installerHook });
  assert.equal((await view.context.checkAvailability("1.0.1")).status, "ready");
  assert.deepEqual(view.hookCalls, [saved, installerHook]);

  // The same or no newer hook is never delivered twice.
  for (const file of [null, { host: "here", path: saved }]) {
    const refused = renderer({ files: { "/frontend-hook.json": file }, acceptedHook: installerHook });
    assert.equal((await refused.context.checkAvailability("1.0.1")).code, "webhook_rejected");
    assert.deepEqual(refused.hookCalls, [saved]);
  }
});

test("a failed step shows the installer's reason for this request only", async () => {
  const failed = {
    status: "failed",
    steps: [{ name: "resolve", status: "failed", detail: "Frontend resolve failed. Inspect the private build log." }],
  };
  const progress = own => ({
    "/frontend-progress.json": posts => ({
      phase: "failed",
      step: "resolve",
      id: own ? posts.at(-1).id : "another-request",
      reason: "Archive checksum mismatch at /Users/someone/secret",
    }),
  });
  const view = renderer({ ...failed, files: progress(true) });
  await assert.rejects(view.context.prepare("1.0.1"), /Archive checksum mismatch/);
  const reason = view.context.getReadiness().reason;
  assert.match(reason, /^Failed during release resolution: Archive checksum mismatch/);
  assert.doesNotMatch(reason, /someone/);

  const other = renderer({ ...failed, files: progress(false) });
  await assert.rejects(other.context.prepare("1.0.1"), /Inspect the private build log/);
});

test("stale probe replies are rejected when target or active identity changes", async () => {
  const view = renderer({ initialDownloaded: "0.1.17", downloaded: "0.1.17" });
  const origFetch = view.context.fetch;
  const firstHold = Promise.withResolvers();
  let probePosts = 0;
  view.context.fetch = async (url, options) => {
    if (options.body && JSON.parse(options.body).action === "probe") {
      probePosts++;
      if (probePosts === 1) {
        const res = await origFetch(url, options);
        await firstHold.promise;
        return res;
      }
    }
    return origFetch(url, options);
  };

  // Start slow probe for 0.1.17, then target changes to 0.1.18 before first probe settles.
  const slow = view.context.checkAvailability("0.1.17", { force: true });
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  const newer = await view.context.checkAvailability("0.1.18", { force: true });
  assert.equal(newer.status, "ready");
  assert.equal(newer.target, "0.1.18");

  // Release the stale 0.1.17 reply; state must remain on 0.1.18.
  firstHold.resolve();
  await slow;
  assert.equal(view.context.getReadiness().target, "0.1.18");
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.17" }), false);
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.18" }), true);

  // Identity change immediately invalidates previous readiness.
  view.setIdentity({ host: "here", generation: "newer-gen" });
  assert.equal(view.context.isInstallReady({ downloadedVersion: "0.1.18" }), false);
});

test("safe error sanitization never leaks hook paths, tokens, or local file paths", () => {
  const { context } = renderer();
  const leaked =
    "POST http://127.0.0.1:8080/api/hooks/wf-frontend-v1.update/supersecret123 failed with ghp_abc1234567890 and Bearer mysecret at /Users/someone/.t3/secret";
  const safe = context.safePreparationError(new Error(leaked));
  assert.doesNotMatch(safe, /supersecret123/);
  assert.doesNotMatch(safe, /\/api\/hooks\//);
  assert.doesNotMatch(safe, /ghp_/);
  assert.doesNotMatch(safe, /mysecret/);
  assert.doesNotMatch(safe, /\/Users\/someone/);
});

test("stock desktop installs bypass custom frontend gating completely", async () => {
  const stock = renderer({ customFrontend: false, hook: null });
  assert.equal(stock.context.installed(), undefined);
  assert.equal(stock.context.isInstallReady({ downloadedVersion: "0.1.17", status: "downloaded" }), true);
  assert.equal(await stock.context.prepare("0.1.17"), "0.1.17");
  assert.equal(stock.posts.length, 0);
  assert.equal(stock.dialogs.length, 0);
});

test("desktopUpdate.logic integration gates install offers and never invokes installUpdate before readiness", async () => {
  const desktopLogicSrc = process.env.FRONTEND_TEST_SRC
    ? readFileSync(process.env.FRONTEND_TEST_SRC + "/components/desktopUpdate.logic.ts", "utf8")
    : null;
  if (!desktopLogicSrc) return;
  const view = renderer({
    currentVersion: "0.1.16",
    initialDownloaded: "0.1.17",
    downloaded: "0.1.17",
    probeResult: req => ({
      ...req,
      ok: false,
      status: "pending",
      code: "release_not_published",
      step: "release lookup",
      mode: "distribution",
      distribution: "owner/example-ui",
      detail: "No published stable frontend build for 0.1.17 in owner/example-ui yet.",
    }),
  });
  const logicCode = stripTypeScriptTypes(desktopLogicSrc)
    .replace(/^import[\s\S]*?from\s+["'][^"']+["'];?\s*$/gm, "")
    .replaceAll("export ", "")
    .replaceAll("import.meta.env.T3CODE_DESKTOP_UPDATE_REPOSITORY", "undefined");
  view.context.msg = (s, ...vals) => (Array.isArray(s) ? String.raw(s, ...vals) : s);
  view.context.m = x => String(x);
  view.context.mSource = x => String(x);
  view.context.desktopUpdateChannelOf = v => (v.includes("nightly") ? "nightly" : "latest");
  view.context.desktopTrackMismatchText = () => "track mismatch";
  view.context.channelSwitchLabel = c => c;
  vm.runInContext(logicCode, view.context);

  const state = {
    enabled: true,
    status: "downloaded",
    channel: "latest",
    currentVersion: "0.1.16",
    availableVersion: "0.1.17",
    downloadedVersion: "0.1.17",
    errorContext: null,
    message: null,
    notAppliedVersion: undefined,
    trackMismatch: undefined,
  };
  await view.context.checkAvailability("0.1.17", { force: true });
  assert.equal(view.context.resolveDesktopUpdateButtonAction(state), "none");
  assert.match(view.context.getDesktopUpdateButtonTooltip(state), /owner\/example-ui/);
  assert.doesNotMatch(view.context.getDesktopUpdateButtonTooltip(state), /restart and install/i);
  await assert.rejects(
    view.context.installDesktopUpdate(view.context.window.desktopBridge, "0.1.17"),
    /owner\/example-ui/,
  );
  assert.equal(view.installedCalls.length, 0);

  // Nightly available build is never offered.
  assert.equal(
    view.context.resolveDesktopUpdateButtonAction({
      ...state,
      status: "available",
      downloadedVersion: null,
      availableVersion: "0.1.17-nightly.20261216.6339",
    }),
    "none",
  );

  // ConnectionsSettings passive label shows waiting when downloaded desktop is gated.
  const connSrc = readFileSync(
    process.env.FRONTEND_TEST_SRC + "/components/settings/ConnectionsSettings.logic.ts",
    "utf8",
  );
  const labelFnMatch = connSrc.match(
    /export function resolveLocalVersionStatusLabel[\s\S]*?\n\}/,
  );
  assert.ok(labelFnMatch, "Expected resolveLocalVersionStatusLabel in ConnectionsSettings.logic.ts");
  vm.runInContext(
    stripTypeScriptTypes(labelFnMatch[0]).replaceAll("export ", ""),
    view.context,
  );
  assert.match(view.context.resolveLocalVersionStatusLabel(state), /waiting for custom frontend/i);

  // Update Everything excludes the desktop when custom frontend is pending, leaving unrelated updates usable.
  const action = view.context.resolveDesktopUpdateButtonAction(state);
  const desktopReadyForEverything =
    action !== "none" &&
    (!view.context.installed() || view.context.isInstallReady(state));
  assert.equal(action, "none");
  assert.equal(desktopReadyForEverything, false);
});

test("waiting polls back off well below GitHub unauthenticated quota and honor rate-limit retryAfterMs", async () => {
  let mode = "pending";
  const view = renderer({
    currentVersion: "0.1.16",
    initialDownloaded: "0.1.17",
    downloaded: "0.1.17",
    probeResult: req =>
      mode === "rate-limited"
        ? {
            ...req,
            ok: false,
            status: "offline",
            code: "rate_limited",
            step: "release lookup",
            mode: "distribution",
            distribution: "owner/example-ui",
            retryAfterMs: 1_500_000,
            detail: "GitHub API rate limit reached while checking owner/example-ui. Waiting before retrying.",
          }
        : {
            ...req,
            ok: false,
            status: "pending",
            code: "release_not_published",
            step: "release lookup",
            mode: "distribution",
            distribution: "owner/example-ui",
            detail: "No published stable frontend build for 0.1.17 in owner/example-ui yet.",
          },
  });

  await view.context.checkAvailability("0.1.17", { force: true });
  const delays = [];
  const lastLongDelay = () =>
    view.scheduledTimers.filter(t => t.ms >= 10000).at(-1)?.ms;
  delays.push(lastLongDelay());
  for (let i = 0; i < 4; i++) {
    assert.equal(view.firePollTimers(), 1);
    await new Promise(resolve => setImmediate(resolve));
    await new Promise(resolve => setImmediate(resolve));
    delays.push(lastLongDelay());
  }
  // Backoff progresses 5m -> 10m -> 15m -> 30m -> 30m (well under 60 req/hr even with multi-page repos).
  assert.deepEqual(delays, [300_000, 600_000, 900_000, 1_800_000, 1_800_000]);

  // Manual retry resets backoff, and a rate-limited 403/429 waits at least retryAfterMs in offline state.
  mode = "rate-limited";
  const limited = await view.context.checkAvailability("0.1.17", { force: true });
  assert.equal(limited.status, "offline");
  assert.equal(limited.code, "rate_limited");
  assert.equal(lastLongDelay(), 1_500_000);
});

test("installed() caches synchronous isCustomFrontend IPC per bridge instance", () => {
  let ipcCalls = 0;
  const view = renderer();
  view.context.window.desktopBridge.isCustomFrontend = () => {
    ipcCalls++;
    return true;
  };
  for (let i = 0; i < 10; i++) {
    assert.ok(view.context.installed());
  }
  assert.equal(ipcCalls, 1);
});

test("refreshReadiness records verification-error safely when getUpdateState fails", async () => {
  const view = renderer();
  view.context.window.desktopBridge.getUpdateState = async () => {
    throw new Error("Failed reading /api/hooks/wf-frontend-v1.update/secret123");
  };
  const res = await view.context.refreshReadiness({ force: true });
  assert.equal(res.status, "verification-error");
  assert.equal(res.code, "update_state_error");
  assert.doesNotMatch(res.reason, /secret123/);
  assert.doesNotMatch(res.reason, /\/api\/hooks\//);
});

// Exercise the version-returning desktop API when present.
if (process.env.FRONTEND_TEST_SRC) {
  const hook = readFileSync(process.env.FRONTEND_TEST_SRC + "/components/sidebar/useUpdateEverything.ts", "utf8");
  if (hook.includes("resolveInstallVersion")) {
    function makeRun({ channelSwitch, localUpdateVersion = "1.0.1", prepare }) {
      const events = [];
      const summaries = [];
      const failedServer = { label: "remote", outcome: { status: "failed" } };
      const forkHelpers = renderer().context;
      const start = hook.indexOf("run: async (");
      const end = hook.lastIndexOf("  };");
      assert.ok(start >= 0 && end > start);
      const run = vm.runInNewContext(stripTypeScriptTypes("({" + hook.slice(start, end) + "}).run"), {
        providers: { machines: [] }, servers: [], localUpdateVersion, channelSwitch,
        installed: () => true,
        isStableVersion: forkHelpers.isStableVersion,
        isPreparationCancelled: forkHelpers.isPreparationCancelled,
        safePreparationError: forkHelpers.safePreparationError,
        prepare: async expected => {
          events.push(["prepare", expected]);
          return prepare ? prepare(expected) : (expected ?? "1.0.2");
        },
        acceptsTrackSwitchRelease: version => version === "1.0.2",
        setUpdateEverythingRun() {}, UPDATE_RESTART_DELAY_MS: 0,
        waitForUpdateRestart: async () => true,
        runUpdateEverything: async steps => {
          events.push(["remote"]);
          return { localVersion: await steps.prepareLocal(), servers: [failedServer] };
        },
        collectUpdateEverythingResult: result => result, resolve: value => value, msg: value => value,
        getMessages: async () => {},
        showUpdateEverythingResult: result => summaries.push(result),
        saveUpdateEverythingResult() {},
        clearSavedUpdateEverythingResult() {},
        closeFinishedUpdateRun: value => value,
      });
      return { run, events, summaries, failedServer };
    }

    test("fleet work waits for preparation and cannot replace a prepared track installer", async () => {
      const { run, events, summaries, failedServer } = makeRun({
        channelSwitch: { channel: "stable", version: "1.0.1" },
      });
      const callbacks = {
        downloadLocal: async () => { events.push(["download"]); return "1.0.2"; },
        resolveInstallVersion: async () => "1.0.3",
        installLocal: async (_, version) => { events.push(["install", version]); return true; },
      };
      await run(callbacks);
      assert.deepEqual(events, [["download"], ["prepare", "1.0.2"], ["remote"]]);
      assert.match(summaries[0].localFailures[0], /download changed/);
      assert.equal(summaries[0].servers[0], failedServer);

      events.length = 0;
      await run({
        ...callbacks,
        resolveInstallVersion: async report => {
          report("Could not install update", "Missing installer");
          return null;
        },
      });
      assert.deepEqual(events, [["download"], ["prepare", "1.0.2"], ["remote"]]);
      assert.deepEqual([...summaries[1].localFailures], ["Could not install update: Missing installer"]);
      assert.equal(summaries[1].servers[0], failedServer);

      events.length = 0;
      await run({ ...callbacks, resolveInstallVersion: async () => "1.0.2" });
      assert.deepEqual(events, [["download"], ["prepare", "1.0.2"], ["remote"], ["install", "1.0.2"]]);

      events.length = 0;
      await assert.rejects(
        run({
          ...callbacks,
          downloadLocal: async () => { events.push(["download"]); return "1.0.0"; },
        }),
        /download changed/,
      );
      assert.deepEqual(events, [["download"]]);
    });

    test("coordinated download prepares the downloaded version before remote work", async () => {
      const { run, events } = makeRun({ localUpdateVersion: "1.0.1" });
      await run({
        downloadLocal: async () => { events.push(["download"]); return "1.0.2"; },
        installLocal: async (_, version) => { events.push(["install", version]); return true; },
      });
      assert.deepEqual(events, [["download"], ["prepare", "1.0.2"], ["remote"], ["install", "1.0.2"]]);

      events.length = 0;
      await run({
        installLocal: async (_, version) => { events.push(["install", version]); return true; },
      });
      assert.deepEqual(events, [["prepare", "1.0.1"], ["remote"], ["install", "1.0.1"]]);

      events.length = 0;
      await assert.rejects(
        run({
          downloadLocal: async () => { events.push(["download"]); return null; },
          installLocal: async (_, version) => { events.push(["install", version]); return true; },
        }),
        /Could not download update/,
      );
      assert.deepEqual(events, [["download"]]);
    });

    test("replayed v0.1.17 hook rejects nightly switches, stays quiet on cancel, and sanitizes preparation errors", async () => {
      const nightly = makeRun({
        channelSwitch: { channel: "nightly", version: "0.1.17-nightly.20261216.6339" },
      });
      await assert.rejects(
        nightly.run({
          installLocal: async () => true,
        }),
        /Nightly desktop updates are not supported/,
      );
      assert.deepEqual(nightly.events, []);

      const forkHelpers = renderer().context;
      const cancelled = makeRun({
        localUpdateVersion: "1.0.1",
        prepare: async () => {
          throw forkHelpers.makeFrontendError("Cancelled", "cancelled", null, true);
        },
      });
      await cancelled.run({
        installLocal: async () => true,
      });
      assert.deepEqual(cancelled.events, [["prepare", "1.0.1"]]);

      const leaked = makeRun({
        localUpdateVersion: "1.0.1",
        prepare: async () => {
          throw new Error("POST /api/hooks/wf-frontend-v1.update/supersecret failed with ghp_secret123456");
        },
      });
      await assert.rejects(
        leaked.run({
          installLocal: async () => true,
        }),
        err => {
          assert.doesNotMatch(err.message, /supersecret/);
          assert.doesNotMatch(err.message, /\/api\/hooks\//);
          assert.doesNotMatch(err.message, /ghp_/);
          return true;
        },
      );
    });
  }
}

test("ipd.ts.in formats RepositoryInfo using repo.full_name in worker.brief", () => {
  const template = readFileSync(new URL("./ipd.ts.in", import.meta.url), "utf8")
    .replace(/^import .*$/gm, "")
    .replaceAll("__REPO_ID__", "1")
    .replaceAll("__OWNER_ID__", "2");
  let registered;
  vm.runInNewContext(stripTypeScriptTypes(template), {
    T3: {},
    Effect: {},
    Schema: {},
    Option: {},
    Duration: {},
    Schedule: {},
    registerPoolWorkflows(_globals, config) {
      registered = config;
    },
  });
  const text = registered.worker.brief({
    repo: { id: 1, full_name: "owner/parent-ui", owner: { id: 2 } },
    issue: 8,
    branch: "issue-pool/issue-8",
  });
  assert.match(text, /^\$full-send\n\nInvestigate owner\/parent-ui issue #8 on issue-pool\/issue-8\./);
  assert.match(text, /gh pr merge --auto/);
  assert.match(text, /no --admin/);
  assert.doesNotMatch(text, /\[object Object\]/);
});
