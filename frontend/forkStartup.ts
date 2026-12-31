function ownAsset(url: string) {
  const asset = URL.parse(url, location.href);
  return asset?.origin === location.origin && asset.pathname.startsWith("/assets/");
}

function failedAsset(error: unknown) {
  if (!(error instanceof Error)) return undefined;
  const asset =
    /^(?:Failed to fetch dynamically imported module: |error loading dynamically imported module: |Unable to preload CSS for )(.+)/.exec(
      error.message,
    );
  if (asset?.[1]) return ownAsset(asset[1]);
  if (
    /^(?:Importing a module script failed|error loading dynamically imported module|Failed to load module script|Unable to preload CSS|Loading (?:CSS )?chunk .+ failed)/i.test(
      error.message,
    )
  )
    return true;
  return undefined;
}

function transportError(error: unknown) {
  if (error instanceof Response || error instanceof DOMException) return true;
  if (!(error instanceof Error)) return false;
  return /failed to fetch|network|connection|disconnected|websocket|request failed|http [45]\d\d|load failed|aborted|timed? ?out/i.test(
    error.message,
  );
}

export async function startMain(
  load: () => Promise<{ startup: Promise<unknown> }>,
  failed: (error: unknown) => void,
) {
  let main;
  try {
    main = await load();
  } catch (error) {
    failed(error);
    throw error;
  }
  // Route setup can reject for any server response. Only ask about local assets.
  try {
    await main.startup;
  } catch (error) {
    if (failedAsset(error)) failed(error);
    throw error;
  }
}

export function watchStartup(
  events: EventTarget,
  report: (verifyOnly: boolean) => Promise<unknown>,
) {
  let watching = true;
  function stop() {
    watching = false;
    events.removeEventListener("error", onError, true);
  }
  function verify() {
    if (watching) return report(true).catch(() => undefined);
  }
  function failed(error: unknown) {
    if (!watching) return;
    const local = failedAsset(error);
    if (local || error == null) return verify();
    if (local === false || transportError(error)) return;
    stop();
    return report(false).catch(() => undefined);
  }
  function onError(event: Event) {
    if (event instanceof ErrorEvent) {
      if (ownAsset(event.filename)) void failed(event.error);
      return;
    }
    const element = event.target;
    if (
      (element instanceof HTMLScriptElement && ownAsset(element.src)) ||
      (element instanceof HTMLLinkElement && element.rel === "stylesheet" && ownAsset(element.href))
    ) {
      void verify();
    }
  }
  events.addEventListener("error", onError, true);
  return { stop, failed };
}
