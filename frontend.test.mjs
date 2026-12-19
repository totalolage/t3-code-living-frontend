import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import vm from "node:vm";

// Run the actual bootstrap and RPC gate with a per-window bridge and stock atom shapes.
function renderer({ currentVersion = "1.0.0", downloaded = "1.0.1", host = "here", result = {}, status = "completed", cancel = false } = {}) {
  const values = new Map([["frontend-v1here", "/api/hooks/wf-frontend-v1.update/fixture"]]);
  const storage = {
    getItem: k => values.get(k), setItem: (k,v) => values.set(k,v), removeItem: k => values.delete(k),
  };
  const posts = [];
  let reads = 0, reloads = 0, dialog;
  const bridge = {
    getUpdateState: async () => ({currentVersion, downloadedVersion: reads++ ? downloaded : "1.0.1"}),
    getLocalEnvironmentBootstraps: () => [
      {id:"remote", httpBaseUrl:"https://example.invalid"},
      {id:"primary", httpBaseUrl:"http://127.0.0.1:8080"},
    ],
  };
  const context = vm.createContext({
    crypto, URL, AbortSignal, localStorage:storage, sessionStorage:storage,
    window:{desktopBridge:bridge, addEventListener(){}, setTimeout: f=>setImmediate(f)},
    document:{
      documentElement:{dataset:{}}, body:{append(){}},
      querySelector:()=>({content:"old",dataset:{host:"here"}}),
      getElementById:()=>({replaceChildren(){}}),
      createElement(tag){
        const el={append(...children){this.children=children},prepend(){},remove(){},close(){this.open=false;this.onclose?.()},showModal(){this.open=true}};
        if(tag==="dialog")dialog=el;
        return el;
      },
    },
    location:{reload(){reloads++}},
    fetch: async (url,options)=>{
      assert.equal(options.credentials,"omit");
      assert.equal(options.redirect,"error");
      if(url.startsWith("/"))return Response.json({target:currentVersion,generation:"new"});
      assert.equal(new URL(url).origin,"http://127.0.0.1:8080");
      if(!options.body)return Response.json({environmentId:host});
      posts.push(JSON.parse(options.body));
      if(cancel)dialog.open=false;
      return Response.json({runId:"local-run"},{status:202});
    },
    primaryEnvironmentIdAtom:"primary",serverEnvironment:{workflowRun: x=>x},
    registry:{
      mount:()=>()=>{},
      get(atom){
        if(atom==="primary")return "here";
        assert.equal(atom.environmentId,"here");
        assert.equal(atom.input.runId,"local-run");
        return {_tag:"Success",value:{run:{workflow:"frontend-v1",status,runId:"local-run",result:{
          ...posts.at(-1),recipe:1,tip:"a".repeat(40),base:"b".repeat(40),commit:"c".repeat(40),digest:"d".repeat(64),...result
        }}}};
      }
    },
  });
  const load = file => stripTypeScriptTypes(readFileSync(process.env.FRONTEND_TEST_SRC ? process.env.FRONTEND_TEST_SRC+"/"+file+".ts" : new URL("./frontend/"+file+".ts",import.meta.url),"utf8"))
    .replace(/^import .*$/gm,"").replaceAll("export ","")
    .replaceAll("import.meta.env.APP_VERSION",'"1.0.0"').replaceAll("import.meta.env.PROD","true")
    .replaceAll('import("./forkRun")',"Promise.resolve(rpc)");
  vm.runInContext('const rpc=(()=>{'+load("forkRun")+';return {verifyRun,connected}})();'+load("fork"),context);
  return {context,posts,dialog:()=>dialog,reloads:()=>reloads,cancelRestart:()=>{dialog.open=false;}};
}

test("matching bootstrap stays local",async()=>{
  const {context,posts}=renderer();
  await context.beforeMain();
  assert.equal(posts.length,0);
});
test("wait for a matching verified receipt and recheck the download",async()=>{
  const {context,posts}=renderer();
  assert.equal(await context.prepare("1.0.1"),"1.0.1");
  assert.equal(posts[0].action,"prepare");
  for(const settings of [{downloaded:"1.0.2"},{result:{id:"stale"}},{status:"cancelled"},{cancel:true},{host:"other"}]){
    await assert.rejects(renderer(settings).context.prepare("1.0.1"));
  }
  await assert.rejects(context.prepare("1.0.2"));
});
test("activation holds main and reloads at most once per new generation",async()=>{
  const {context,posts,reloads}=renderer({currentVersion:"1.0.2"});
  let entered=false;
  for(let i=0;i<2;i++){
    void context.beforeMain().then(()=>{entered=true;});
    for(let j=0;j<4;j++)await new Promise(resolve=>setImmediate(resolve));
  }
  assert.equal(entered,false);
  assert.equal(reloads(),1);
  assert.equal(posts[0].action,"activate");
  assert.equal(posts[0].id,posts[1].id);
});

test("a lost response never reuses a completed preparation after retry",async()=>{
  const {context,posts}=renderer();
  const fetch=context.fetch;
  context.fetch=async (url,options)=>{
    const response=await fetch(url,options);
    if(options.body)throw new Error("response lost");
    return response;
  };
  await assert.rejects(context.prepare("1.0.1"));
  context.fetch=fetch;
  await context.prepare("1.0.1");
  assert.notEqual(posts[0].id,posts[1].id);
});

test("production boot failure leaves the native installer disconnected",()=>{
  const block=process.env.FRONTEND_TEST_SRC
    ? readFileSync(process.env.FRONTEND_TEST_SRC+"/lib/bootError.ts","utf8")
        .match(/if \(bridge && import\.meta\.env\.PROD\) \{[\s\S]*?\} else if \(bridge\) mountUpdateButton[^;]+;/)[0]
    : readFileSync(new URL("./integration.patch",import.meta.url),"utf8").split("+++ b/apps/web/src/lib/bootError.ts")[1].split("diff --git")[0]
    .split("\n").filter(line=>line.startsWith("+")).map(line=>line.slice(1)).join("\n");
  const updateNote={hidden:true};
  vm.runInNewContext(block.replace("import.meta.env.PROD","true"),{bridge:{},updateNote});
  assert.equal(updateNote.hidden,false);
  assert.match(updateNote.textContent,/Restore Bundled Frontend/);
});

test("cancelling an outstanding POST cannot authorize the next restart",async()=>{
  const {context,posts,cancelRestart}=renderer();
  const fetch=context.fetch;
  const sent=Promise.withResolvers();
  const resume=Promise.withResolvers();
  let installs=0;
  context.fetch=async (url,options)=>{
    const response=await fetch(url,options);
    if(!options.body)return response;
    if(posts.length===1){
      sent.resolve();
      await resume.promise;
    }else if(posts[0].id!==posts[1].id){
      return new Response(null,{status:409});
    }
    return response;
  };
  const install=async()=>{await context.prepare("1.0.1");installs++;};
  const first=install();
  await sent.promise;
  cancelRestart();
  await assert.rejects(install());
  resume.resolve();
  await assert.rejects(first,/cancelled/);
  assert.notEqual(posts[0].id,posts[1].id);
  assert.equal(installs,0);
});

test("cold launch waits through missing bootstrap, refused connection and startup 503", async () => {
  const { context, posts, reloads } = renderer({ currentVersion: "1.0.2" });
  const bridge = context.window.desktopBridge;
  const bootstraps = bridge.getLocalEnvironmentBootstraps;
  let reads = 0, probes = 0;
  bridge.getLocalEnvironmentBootstraps = () => ++reads === 1 ? [] : bootstraps();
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
  context.fetch = (...args) => { probes++; return fetch(...args); };
  await assert.rejects(context.request("activate", "1.0.2"), /Wrong local server/);
  assert.equal(probes, 1);
  bridge.getLocalEnvironmentBootstraps = () => [{ id: "primary", httpBaseUrl: "https://example.invalid" }];
  await assert.rejects(context.request("activate", "1.0.2"), /Expected local server/);
  let reads = 0;
  bridge.getLocalEnvironmentBootstraps = () => { reads++; return []; };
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
  let probes = 0, entered = false;
  context.fetch = async (url, options) => {
    if (url.endsWith("/.well-known/t3/environment") && ++probes === 1) {
      return new Response(new ReadableStream({
        start(controller) { controller.error(new TypeError("connection reset")); },
      }));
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

test("failed preparation offers explicit bundled recovery without installing", async () => {
  const view = renderer({status:"failed"});
  let restored = 0;
  view.context.window.desktopBridge.restoreBundledFrontend = async () => { restored++; };
  await assert.rejects(view.context.prepare("1.0.1"));
  assert.equal(restored, 0);
  view.dialog().children[1].onclick();
  assert.equal(restored, 0);
  await assert.rejects(view.context.prepare("1.0.1"));
  view.dialog().children[2].onclick();
  assert.equal(restored, 1);
});

// Exercise the replayed hook with the version-returning desktop API. The
// editable 0.1.16 base still has the older boolean download callback.
if (process.env.FRONTEND_TEST_SRC) {
  const hook = readFileSync(process.env.FRONTEND_TEST_SRC + "/components/sidebar/useUpdateEverything.ts", "utf8");
  if (hook.includes("resolveInstallVersion")) {
    function makeRun({ channelSwitch, localUpdateVersion = "1.0.1", prepare }) {
      const events = [];
      const summaries = [];
      const failedServer = { label: "remote", outcome: { status: "failed" } };
      const start = hook.indexOf("run: async (");
      const end = hook.lastIndexOf("  };");
      assert.ok(start >= 0 && end > start);
      const run = vm.runInNewContext(stripTypeScriptTypes("({" + hook.slice(start, end) + "}).run"), {
        providers: { machines: [] }, servers: [], localUpdateVersion, channelSwitch,
        installed: () => true,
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
  }
}
