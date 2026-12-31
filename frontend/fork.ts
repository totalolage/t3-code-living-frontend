/* oxlint-disable t3code/no-untranslated-copy -- Custom frontend bootstrap and readiness diagnostics run before and outside i18n catalogs. */
import { watchStartup } from "./forkStartup";

const version = import.meta.env.APP_VERSION;
const key = "frontend-v1";
const recovery = "Retry or use View → Restore Bundled Frontend.";
const HOOK_PATH_RE = /^\/api\/hooks\/wf-frontend-v1\.update\/[\w-]+$/;
const STABLE_VERSION_RE = /^[0-9]{1,8}(?:\.[0-9]{1,8}){2}$/;
// Back off across waiting polls so unauthenticated public GitHub API checks stay well under 60 req/hr.
const POLL_BACKOFF_MS = [5 * 60_000, 10 * 60_000, 15 * 60_000, 30 * 60_000] as const;
const DIALOG_STYLE_ID = "frontend-v1-dialog-style";

const delay = () => new Promise<void>((resolve) => window.setTimeout(resolve, 1500));
const network = {
  credentials: "omit",
  redirect: "error",
  cache: "no-store",
  referrerPolicy: "no-referrer",
} as const;

export type FrontendReadinessStatus =
  | "idle"
  | "checking"
  | "ready"
  | "pending"
  | "offline"
  | "missing-config"
  | "verification-error"
  | "unsupported";

export interface FrontendReadiness {
  readonly status: FrontendReadinessStatus;
  readonly target: string | null;
  readonly host: string | null;
  readonly generation: string | null;
  readonly mode: "distribution" | "source" | null;
  readonly distribution: string | null;
  readonly revision: string | null;
  readonly code: string | null;
  readonly step: string | null;
  readonly reason: string | null;
  readonly checkedAt: number | null;
}

export interface DesktopUpdateTargetLike {
  readonly status?: string | null;
  readonly availableVersion?: string | null;
  readonly downloadedVersion?: string | null;
  readonly errorContext?: string | null;
}

export function isStableVersion(value: string | null | undefined): value is string {
  return typeof value === "string" && STABLE_VERSION_RE.test(value);
}

export function sanitizeErrorText(input: unknown): string {
  const raw =
    input instanceof Error
      ? input.message
      : typeof input === "string"
        ? input
        : input == null
          ? ""
          : String(input);
  return raw
    .replace(/\/api\/hooks\/[^\s"'<>]+/g, "[redacted hook]")
    .replace(/https?:\/\/[^\s"'<>]+/g, "[redacted url]")
    .replace(/\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b/g, "[redacted token]")
    .replace(/\bBearer\s+\S+/gi, "Bearer [redacted]")
    .replace(/(?:\/(?:Users|home|var|tmp|private|etc)\/[^\s"'<>:,;)]+)/g, "[redacted path]")
    .replace(/[A-Za-z]:\\[^\s"'<>:,;)]+/g, "[redacted path]")
    .replace(/\s+/g, " ")
    .trim();
}

export interface FrontendError extends Error {
  readonly code: string;
  readonly step: string | null;
  readonly cancelled: boolean;
}

function makeFrontendError(
  message: string,
  code: string,
  step: string | null = null,
  cancelled = false,
  cause?: unknown,
): FrontendError {
  const safe = sanitizeErrorText(message) || "Custom frontend check failed.";
  const error = (cause === undefined ? new Error(safe) : new Error(safe, { cause })) as Error & {
    code: string;
    step: string | null;
    cancelled: boolean;
  };
  error.name = "FrontendError";
  error.code = code;
  error.step = step;
  error.cancelled = cancelled;
  return error;
}

function isFrontendError(error: unknown): error is FrontendError {
  return (
    error instanceof Error &&
    "code" in error &&
    typeof error.code === "string" &&
    "cancelled" in error &&
    typeof error.cancelled === "boolean"
  );
}

export function isPreparationCancelled(error: unknown): boolean {
  if (isFrontendError(error) && error.cancelled) return true;
  if (error && typeof error === "object" && "cancelled" in error && error.cancelled === true) {
    return true;
  }
  return error instanceof Error && /restart cancelled/i.test(error.message);
}

export function safePreparationError(
  error: unknown,
  fallback = "Custom frontend update check failed.",
): string {
  const sanitized = sanitizeErrorText(error);
  return sanitized || fallback;
}

const customFrontendCache = new WeakMap<object, boolean>();

export function installed() {
  if (!import.meta.env.PROD || typeof window === "undefined") return undefined;
  const bridge = window.desktopBridge;
  if (!bridge) return undefined;
  if (typeof bridge.isCustomFrontend === "function") {
    let cached = customFrontendCache.get(bridge);
    if (cached === undefined) {
      cached = bridge.isCustomFrontend();
      customFrontendCache.set(bridge, cached);
    }
    if (!cached) return undefined;
  }
  return bridge;
}

export function isDownloadedInstallState(
  state: DesktopUpdateTargetLike | null | undefined,
): boolean {
  return Boolean(
    state?.downloadedVersion &&
    (state.status === "downloaded" ||
      (state.status === "error" &&
        (state.errorContext === null || state.errorContext === "install"))),
  );
}

function readIdentity(): { readonly generation: string; readonly host: string } | null {
  if (typeof document === "undefined") return null;
  const marker = document.querySelector<HTMLMetaElement>('meta[name="frontend-v1"]');
  if (!marker?.content || !marker.dataset?.host) return null;
  return { generation: marker.content, host: marker.dataset.host };
}

function identity() {
  const current = readIdentity();
  if (!current) {
    throw makeFrontendError("Missing frontend identity", "missing_identity", "frontend identity");
  }
  return current;
}

function readHookPath(host: string): string | null {
  const path = localStorage.getItem(key + host);
  if (!path || !HOOK_PATH_RE.test(path)) return null;
  return path;
}

// The installer leaves the hook beside this page. The desktop serves it only to its own origin.
async function adoptHookPath(host: string, remember = true): Promise<string | null> {
  const saved = (await fetch("/frontend-hook.json", {
    ...network,
    signal: AbortSignal.timeout(5000),
  })
    .then((response) => (response.ok ? response.json() : null))
    .catch(() => null)) as { host?: unknown; path?: unknown } | null;
  if (saved?.host !== host || typeof saved.path !== "string" || !HOOK_PATH_RE.test(saved.path)) {
    return null;
  }
  if (remember) localStorage.setItem(key + host, saved.path);
  return saved.path;
}

async function resolveHookPath(host: string, remember = true): Promise<string | null> {
  return readHookPath(host) ?? (await adoptHookPath(host, remember));
}

async function readFailureReason(id: string): Promise<string | null> {
  const progress = (await fetch("/frontend-progress.json", {
    ...network,
    signal: AbortSignal.timeout(5000),
  })
    .then((response) => (response.ok ? response.json() : null))
    .catch(() => null)) as { id?: unknown; phase?: unknown; reason?: unknown } | null;
  if (progress?.id !== id || progress.phase !== "failed" || typeof progress.reason !== "string") {
    return null;
  }
  return sanitizeErrorText(progress.reason) || null;
}

function ensureDialogStyles() {
  if (typeof document === "undefined" || !document.head) return;
  if (typeof document.getElementById === "function" && document.getElementById(DIALOG_STYLE_ID)) {
    return;
  }
  const style = document.createElement("style");
  if (!style) return;
  style.id = DIALOG_STYLE_ID;
  style.textContent = `
dialog[data-frontend-dialog] {
  position: fixed;
  inset: 0;
  margin: auto;
  width: min(28rem, calc(100vw - 2rem));
  max-width: calc(100vw - 2rem);
  max-height: calc(100vh - max(5.5rem, env(titlebar-area-height, 0px) + 3rem));
  overflow: auto;
  padding: 1.5rem;
  border-radius: 1rem;
  border: 1px solid var(--border, rgba(161, 161, 170, 0.25));
  background: var(--popover, var(--background, #18181b));
  color: var(--popover-foreground, var(--foreground, #f4f4f5));
  box-shadow: 0 24px 64px -20px rgba(0, 0, 0, 0.55);
  font-family: inherit;
  font-size: 0.875rem;
  line-height: 1.5;
  text-align: left;
  box-sizing: border-box;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
dialog[data-frontend-dialog]::backdrop {
  background: color-mix(in srgb, var(--background, #09090b) 62%, transparent);
  -webkit-backdrop-filter: blur(4px);
  backdrop-filter: blur(4px);
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
dialog[data-frontend-dialog] * {
  box-sizing: border-box;
  -webkit-app-region: no-drag;
  app-region: no-drag;
}
dialog[data-frontend-dialog] [data-frontend-dialog-title] {
  margin: 0 0 0.5rem;
  font-size: 1rem;
  font-weight: 600;
  line-height: 1.35;
  color: var(--foreground, #fafafa);
}
dialog[data-frontend-dialog] [data-frontend-dialog-body] {
  margin: 0;
  color: var(--muted-foreground, #a1a1aa);
}
dialog[data-frontend-dialog] [data-frontend-dialog-step] {
  margin: 0.75rem 0 0;
  padding: 0.625rem 0.75rem;
  border-radius: 0.5rem;
  border: 1px solid var(--border, rgba(161, 161, 170, 0.22));
  background: color-mix(in srgb, var(--muted, #27272a) 55%, transparent);
  color: var(--foreground, #f4f4f5);
  font-size: 0.8125rem;
}
dialog[data-frontend-dialog] [data-frontend-dialog-note] {
  margin: 0.75rem 0 0;
  color: var(--muted-foreground, #a1a1aa);
  font-size: 0.8125rem;
}
dialog[data-frontend-dialog] [data-frontend-dialog-input] {
  display: block;
  width: 100%;
  margin-top: 0.875rem;
  padding: 0.5rem 0.75rem;
  border-radius: 0.5rem;
  border: 1px solid var(--border, rgba(161, 161, 170, 0.3));
  background: var(--background, #09090b);
  color: var(--foreground, #fafafa);
  font: inherit;
}
dialog[data-frontend-dialog] [data-frontend-dialog-input]:focus-visible {
  outline: 2px solid var(--ring, #60a5fa);
  outline-offset: 2px;
}
dialog[data-frontend-dialog] [data-frontend-dialog-actions] {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 0.625rem;
  margin-top: 1.25rem;
}
dialog[data-frontend-dialog] button[data-frontend-dialog-btn] {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 2rem;
  padding: 0.375rem 0.875rem;
  border-radius: 0.5rem;
  border: 1px solid var(--border, rgba(161, 161, 170, 0.3));
  background: var(--secondary, #27272a);
  color: var(--secondary-foreground, #fafafa);
  font: inherit;
  font-size: 0.8125rem;
  font-weight: 500;
  cursor: pointer;
}
dialog[data-frontend-dialog] button[data-frontend-dialog-btn="primary"] {
  border-color: transparent;
  background: var(--primary, #fafafa);
  color: var(--primary-foreground, #18181b);
}
dialog[data-frontend-dialog] button[data-frontend-dialog-btn]:hover {
  filter: brightness(1.06);
}
dialog[data-frontend-dialog] button[data-frontend-dialog-btn]:focus-visible {
  outline: 2px solid var(--ring, #60a5fa);
  outline-offset: 2px;
}
`;
  document.head.append(style);
}

/** Puts a prompt in a composer. Resolves to a focus callback, or null when no thread can take it. */
type FixHandler = (prompt: string) => Promise<(() => void) | null>;
let fixHandler: FixHandler | null = null;

export function setFixHandler(handler: FixHandler): () => void {
  fixHandler = handler;
  return () => {
    if (fixHandler === handler) fixHandler = null;
  };
}

function buildFixPrompt(failure: {
  readonly target: string;
  readonly step?: string | null;
  readonly reason: string;
  readonly runId?: string | null;
}): string {
  return [
    "Updating my T3 Code custom frontend failed. Find the cause and fix it.",
    "",
    `- Version: ${version} to ${failure.target}`,
    ...(failure.step ? [`- Failed step: ${failure.step}`] : []),
    `- Reason: ${sanitizeErrorText(failure.reason)}`,
    ...(failure.runId ? [`- Workflow run: ${failure.runId} (frontend-v1)`] : []),
    "",
    "Start with that failure and the end of build.log. The log is in the custom frontend's installation folder, next to the live folder T3 loads. Keep its contents and the update hook private.",
    "",
    "Keep the current version working. Ask me before you publish anything, install an update or restart T3.",
  ].join("\n");
}

async function copyFixPrompt(button: HTMLButtonElement, prompt: string) {
  try {
    await navigator.clipboard.writeText(prompt);
    button.textContent = "Copied";
  } catch {
    button.textContent = "Could not copy";
  }
}

let dialogIdCounter = 0;

function setAttr(el: Element | Record<string, unknown>, name: string, value: string) {
  if ("setAttribute" in el && typeof el.setAttribute === "function") {
    el.setAttribute(name, value);
  }
}

function addListener(
  el: EventTarget | Record<string, unknown>,
  event: string,
  handler: (event: Event) => void,
) {
  if ("addEventListener" in el && typeof el.addEventListener === "function") {
    el.addEventListener(event, handler);
  }
}

function focusablesIn(dialog: HTMLDialogElement): HTMLElement[] {
  if (typeof dialog.querySelectorAll !== "function") return [];
  return Array.from(
    dialog.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  );
}

function createStyledDialog(options: {
  readonly kind: "progress" | "failure" | "configure";
  readonly role?: "dialog" | "alertdialog";
  readonly title: string;
  readonly body: string;
  readonly step?: string | null;
  readonly note?: string | null;
  readonly onCancel?: () => void;
}) {
  ensureDialogStyles();
  const id = ++dialogIdCounter;
  const titleId = `frontend-v1-dialog-title-${id}`;
  const bodyId = `frontend-v1-dialog-body-${id}`;
  const previousFocus =
    typeof document !== "undefined" &&
    document.activeElement &&
    typeof (document.activeElement as HTMLElement).focus === "function"
      ? (document.activeElement as HTMLElement)
      : null;

  const dialog = document.createElement("dialog");
  setAttr(dialog, "data-frontend-dialog", options.kind);
  setAttr(dialog, "role", options.role ?? "dialog");
  setAttr(dialog, "aria-modal", "true");
  setAttr(dialog, "aria-labelledby", titleId);
  setAttr(dialog, "aria-describedby", bodyId);
  if (dialog.style) {
    dialog.style.setProperty("-webkit-app-region", "no-drag");
    dialog.style.setProperty("app-region", "no-drag");
  }

  const heading = document.createElement("h2");
  heading.id = titleId;
  setAttr(heading, "data-frontend-dialog-title", "");
  heading.textContent = options.title;

  const body = document.createElement("p");
  body.id = bodyId;
  setAttr(body, "data-frontend-dialog-body", "");
  body.textContent = options.body;

  const content: Array<Node | string> = [heading, body];

  let stepBox: HTMLParagraphElement | null = null;
  if (options.step) {
    stepBox = document.createElement("p");
    setAttr(stepBox, "data-frontend-dialog-step", "");
    stepBox.textContent = options.step;
    content.push(stepBox);
  }

  let noteBox: HTMLParagraphElement | null = null;
  if (options.note) {
    noteBox = document.createElement("p");
    setAttr(noteBox, "data-frontend-dialog-note", "");
    noteBox.textContent = options.note;
    content.push(noteBox);
  }

  const actions = document.createElement("div");
  setAttr(actions, "data-frontend-dialog-actions", "");

  const restoreFocus = () => {
    if (previousFocus && (previousFocus.isConnected === undefined || previousFocus.isConnected)) {
      try {
        previousFocus.focus();
      } catch {
        // Ignore focus restore errors if the prior element is no longer focusable.
      }
    }
  };

  dialog.onclose = () => {
    dialog.remove();
    restoreFocus();
  };

  addListener(dialog, "cancel", (event) => {
    event.preventDefault();
    options.onCancel?.();
    if (dialog.open) dialog.close();
  });

  addListener(dialog, "keydown", (rawEvent) => {
    const event = rawEvent as KeyboardEvent;
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      options.onCancel?.();
      if (dialog.open) dialog.close();
      return;
    }
    if (event.key === "Tab") {
      const items = focusablesIn(dialog);
      if (items.length === 0) return;
      const first = items[0]!;
      const last = items[items.length - 1]!;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  const makeButton = (label: string, variant: "primary" | "secondary", onClick: () => void) => {
    const button = document.createElement("button");
    button.type = "button";
    setAttr(button, "data-frontend-dialog-btn", variant);
    button.textContent = label;
    button.onclick = onClick;
    actions.append(button);
    return button;
  };

  const open = (initialFocus?: HTMLElement | null, extraContent: Array<Node | string> = []) => {
    dialog.append(...content, ...extraContent, actions);
    document.body.append(dialog);
    dialog.showModal();
    const targetFocus = initialFocus ?? focusablesIn(dialog)[0] ?? null;
    if (targetFocus && typeof targetFocus.focus === "function") {
      targetFocus.focus();
    }
  };

  return { dialog, heading, body, stepBox, noteBox, actions, makeButton, open };
}

export function openConfigureDialog() {
  const modal = createStyledDialog({
    kind: "configure",
    role: "dialog",
    title: "Configure frontend workflow hook",
    body: "Paste the private frontend-v1 webhook path for this environment. It is stored locally in this window only.",
  });
  const input = document.createElement("input");
  input.type = "password";
  input.autocomplete = "off";
  input.placeholder = "/api/hooks/…";
  setAttr(input, "data-frontend-dialog-input", "");
  setAttr(input, "aria-label", "Private frontend-v1 hook path");

  const saveAction = () => {
    const path = input.value.trim();
    if (!HOOK_PATH_RE.test(path)) {
      input.setCustomValidity?.("Paste the frontend-v1 hook path only.");
      input.reportValidity?.();
      return;
    }
    input.setCustomValidity?.("");
    localStorage.setItem(key + identity().host, path);
    modal.dialog.close();
    if (didMount) void mounted().catch(() => undefined);
    void refreshReadiness({ force: true }).catch(() => undefined);
  };

  addListener(input, "keydown", (rawEvent) => {
    const event = rawEvent as KeyboardEvent;
    if (event.key === "Enter") {
      event.preventDefault();
      saveAction();
    }
  });

  modal.makeButton("Cancel", "secondary", () => modal.dialog.close());
  modal.makeButton("Save locally", "primary", saveAction);
  modal.open(input, [input]);
  return modal.dialog;
}

function configure() {
  return openConfigureDialog();
}

function primaryOrigin() {
  let base: string | null | undefined;
  try {
    base = window.desktopBridge
      ?.getLocalEnvironmentBootstraps()
      .find((entry) => entry.id === "primary")?.httpBaseUrl;
  } catch {
    return null;
  }
  if (!base) return null;
  const url = new URL(base);
  if (url.protocol !== "http:" || !["127.0.0.1", "[::1]", "localhost"].includes(url.hostname))
    throw makeFrontendError(
      "Expected local server",
      "non_loopback_origin",
      "local server verification",
    );
  return url.origin;
}

// The desktop can open the old index before its primary backend starts listening.
// Retry only discovery. A rejected or lost POST must never trigger another delivery here.
async function verifiedOrigin(host: string, coldStart: boolean) {
  const attempts = coldStart ? 21 : 1;
  for (let i = 0; i < attempts; i++) {
    if (i > 0) await delay();
    const origin = primaryOrigin();
    if (!origin) continue;
    const descriptor = await fetch(origin + "/.well-known/t3/environment", {
      ...network,
      signal: AbortSignal.timeout(coldStart ? 2000 : 10000),
    }).catch(() => null);
    if (!descriptor || [408, 502, 503, 504].includes(descriptor.status)) continue;
    if (!descriptor.ok)
      throw makeFrontendError(
        "Wrong local server",
        "wrong_local_server",
        "local server verification",
      );
    // A cold server can disconnect after headers. Only transport failures are retryable.
    const body = await descriptor.text().catch(() => null);
    if (body === null) continue;
    let parsed: { environmentId?: unknown } | null = null;
    try {
      parsed = JSON.parse(body) as { environmentId?: unknown };
    } catch {
      throw makeFrontendError(
        "Wrong local server",
        "wrong_local_server",
        "local server verification",
      );
    }
    if (parsed?.environmentId !== host)
      throw makeFrontendError(
        "Wrong local server",
        "wrong_local_server",
        "local server verification",
      );
    if (primaryOrigin() === origin) return origin;
  }
  throw makeFrontendError(
    "Local server unavailable",
    "local_server_unavailable",
    "local server discovery",
  );
}

async function request(
  action: "probe" | "prepare" | "activate" | "healthy" | "failed",
  target: string,
  verifyOnly = false,
) {
  const { generation, host } = identity();
  const path = await resolveHookPath(host, action !== "failed");
  if (!path)
    throw makeFrontendError(
      "Frontend workflow hook is not configured. Open Settings → App (or press Ctrl+Alt+U) to configure it.",
      "missing_hook",
      "hook configuration",
    );
  const origin = await verifiedOrigin(host, action === "activate");
  const attempt = [key, generation, action, target].join("/");
  const resumable = action === "activate" || action === "healthy";
  const previous = resumable ? localStorage.getItem(attempt) : null;
  // oxlint-disable-next-line effecttsgo/crypto-random-uuid -- Bootstrap runs before the app runtime exists.
  const id = previous ?? crypto.randomUUID();
  if (resumable) localStorage.setItem(attempt, id);
  const deliver = (hookPath: string) =>
    fetch(origin + hookPath, {
      ...network,
      method: "POST",
      body: JSON.stringify({
        id,
        action,
        target,
        generation,
        host,
        ...(verifyOnly && { verifyOnly }),
      }),
      signal: AbortSignal.timeout(15000),
    }).catch(() => null);
  let response = await deliver(path);
  if (response && [401, 403, 404].includes(response.status)) {
    // A refused hook started nothing, so a newer one from the installer is safe to try once.
    const newer = await adoptHookPath(host, action !== "failed");
    if (newer && newer !== path) response = await deliver(newer);
  }
  if (!response || [408, 502, 503, 504].includes(response.status)) {
    throw makeFrontendError(
      "Check Labs → Workflows and the local hook.",
      "webhook_unreachable",
      "workflow request",
    );
  }
  if (response.status === 404 || response.status === 401 || response.status === 403) {
    throw makeFrontendError(
      "Frontend workflow hook was not accepted. Check Labs → Workflows and reconfigure the hook in Settings → App.",
      "webhook_rejected",
      "hook configuration",
    );
  }
  if (response.status !== 202) {
    throw makeFrontendError(
      "Check Labs → Workflows and the local hook.",
      "webhook_error",
      "workflow request",
    );
  }
  const payload = (await response.json().catch(() => null)) as { runId?: unknown } | null;
  const runId = payload?.runId;
  if (typeof runId !== "string" || !runId)
    throw makeFrontendError("Missing workflow run", "missing_workflow_run", "workflow request");
  return { runId, id, attempt, host, generation, target };
}

function idleReadiness(
  identityNow: { readonly host: string; readonly generation: string } | null = null,
): FrontendReadiness {
  return {
    status: "idle",
    target: null,
    host: identityNow?.host ?? null,
    generation: identityNow?.generation ?? null,
    mode: null,
    distribution: null,
    revision: null,
    code: null,
    step: null,
    reason: null,
    checkedAt: null,
  };
}

let readinessState: FrontendReadiness = idleReadiness();
const readinessListeners = new Set<() => void>();
let checkSeq = 0;
let activeTarget: string | null = null;
let pollTimer: number | null = null;
let pollAttempts = 0;
let monitorStop: (() => void) | null = null;

function notifyReadiness() {
  for (const listener of readinessListeners) {
    try {
      listener();
    } catch {
      // Keep store notifications isolated.
    }
  }
}

function setReadiness(next: FrontendReadiness) {
  readinessState = next;
  notifyReadiness();
}

function clearPollTimer() {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function nextPollDelayMs(retryAfterMs?: number | null): number {
  const index = Math.min(pollAttempts, POLL_BACKOFF_MS.length - 1);
  const backoff = POLL_BACKOFF_MS[index] ?? POLL_BACKOFF_MS[POLL_BACKOFF_MS.length - 1]!;
  pollAttempts = Math.min(pollAttempts + 1, POLL_BACKOFF_MS.length - 1);
  if (typeof retryAfterMs === "number" && Number.isFinite(retryAfterMs) && retryAfterMs > 0) {
    return Math.max(backoff, Math.min(Math.round(retryAfterMs), 3_600_000));
  }
  return backoff;
}

function schedulePoll(
  target: string,
  host: string,
  generation: string,
  retryAfterMs?: number | null,
) {
  clearPollTimer();
  if (!installed()) return;
  const delayMs = nextPollDelayMs(retryAfterMs);
  pollTimer = window.setTimeout(() => {
    pollTimer = null;
    const current = readIdentity();
    if (
      activeTarget !== target ||
      !current ||
      current.host !== host ||
      current.generation !== generation
    ) {
      return;
    }
    void checkAvailability(target, { force: true, fromPoll: true }).catch(() => undefined);
  }, delayMs);
}

export function getReadiness(): FrontendReadiness {
  return readinessState;
}

export function subscribeReadiness(listener: () => void): () => void {
  readinessListeners.add(listener);
  return () => {
    readinessListeners.delete(listener);
  };
}

export function resolveDesktopUpdateTarget(
  state: DesktopUpdateTargetLike | null | undefined,
): string | null {
  if (!state) return null;
  if (isDownloadedInstallState(state)) {
    return state.downloadedVersion ?? null;
  }
  if (state.status === "available" && state.availableVersion) {
    return state.availableVersion;
  }
  if (state.status === "error" && state.errorContext === "download" && state.availableVersion) {
    return state.availableVersion;
  }
  return null;
}

export function isTargetReady(
  target: string | null | undefined,
  readiness: FrontendReadiness = readinessState,
): boolean {
  if (!installed()) return true;
  if (!target || !isStableVersion(target)) return false;
  const current = readIdentity();
  if (!current) return false;
  return (
    readiness.status === "ready" &&
    readiness.target === target &&
    readiness.host === current.host &&
    readiness.generation === current.generation
  );
}

export function isInstallReady(
  state: DesktopUpdateTargetLike | null | undefined,
  readiness: FrontendReadiness = readinessState,
): boolean {
  if (!installed()) return true;
  const target = state?.downloadedVersion ?? null;
  return isTargetReady(target, readiness);
}

export function describeReadinessGate(
  target: string | null,
  readiness: FrontendReadiness = readinessState,
): string {
  if (!target) return "No desktop update is downloaded.";
  if (!isStableVersion(target)) {
    return `Nightly desktop build ${target} is not supported on a custom frontend.`;
  }
  const current = readIdentity();
  if (!current) return "Custom frontend identity metadata is missing.";
  const sameContext =
    readiness.target === target &&
    readiness.host === current.host &&
    readiness.generation === current.generation;
  if (sameContext && readiness.reason) {
    return safePreparationError(readiness.reason);
  }
  if (sameContext) {
    switch (readiness.status) {
      case "pending":
        return readiness.distribution
          ? `Waiting for ${readiness.distribution} to publish a stable custom frontend for ${target}.`
          : `Waiting for a published stable custom frontend build for ${target}.`;
      case "offline":
        return `Offline. Cannot verify whether a custom frontend build for ${target} is available.`;
      case "missing-config":
        return "Frontend workflow hook is not configured. Open Settings → App to configure it.";
      case "verification-error":
        return `Custom frontend verification failed for ${target}.`;
      case "checking":
        return `Checking custom frontend availability for ${target}…`;
      case "unsupported":
        return `Desktop release ${target} is not supported on a custom frontend.`;
      case "ready":
        return `Custom frontend is ready for ${target}.`;
      case "idle":
        break;
    }
  }
  return `Custom frontend for ${target} has not been verified yet.`;
}

function classifyPreProbeError(
  error: unknown,
  target: string,
): Pick<FrontendReadiness, "status" | "code" | "step" | "reason"> {
  if (isFrontendError(error)) {
    if (
      error.code === "missing_identity" ||
      error.code === "missing_hook" ||
      error.code === "webhook_rejected"
    ) {
      return {
        status: "missing-config",
        code: error.code,
        step: error.step,
        reason: safePreparationError(error),
      };
    }
    if (error.code === "local_server_unavailable" || error.code === "webhook_unreachable") {
      return {
        status: "offline",
        code: error.code,
        step: error.step,
        reason: safePreparationError(error),
      };
    }
    return {
      status: "verification-error",
      code: error.code,
      step: error.step,
      reason: safePreparationError(error),
    };
  }
  return {
    status: "verification-error",
    code: "probe_failed",
    step: "availability check",
    reason: safePreparationError(
      error,
      `Could not check custom frontend availability for ${target}.`,
    ),
  };
}

export async function checkAvailability(
  target: string | null,
  options: { readonly force?: boolean; readonly fromPoll?: boolean } = {},
): Promise<FrontendReadiness> {
  if (!installed()) {
    clearPollTimer();
    pollAttempts = 0;
    activeTarget = null;
    const next = idleReadiness();
    setReadiness(next);
    return next;
  }

  const currentIdentity = readIdentity();
  if (!target) {
    clearPollTimer();
    pollAttempts = 0;
    checkSeq++;
    activeTarget = null;
    const next = idleReadiness(currentIdentity);
    setReadiness(next);
    return next;
  }

  if (
    !options.force &&
    currentIdentity &&
    readinessState.target === target &&
    readinessState.host === currentIdentity.host &&
    readinessState.generation === currentIdentity.generation &&
    (readinessState.status === "checking" || readinessState.status === "ready")
  ) {
    return readinessState;
  }

  clearPollTimer();
  const sameContextBefore =
    currentIdentity !== null &&
    readinessState.target === target &&
    readinessState.host === currentIdentity.host &&
    readinessState.generation === currentIdentity.generation;
  if (!options.fromPoll || !sameContextBefore) {
    pollAttempts = 0;
  }
  const seq = ++checkSeq;
  activeTarget = target;

  if (!isStableVersion(target)) {
    const next: FrontendReadiness = {
      status: "unsupported",
      target,
      host: currentIdentity?.host ?? null,
      generation: currentIdentity?.generation ?? null,
      mode: readinessState.mode,
      distribution: readinessState.distribution,
      revision: null,
      code: "nightly_not_supported",
      step: "release channel",
      reason: `Nightly desktop build ${target} is not supported on a custom frontend. Only stable releases can be installed.`,
      checkedAt: Date.now(),
    };
    setReadiness(next);
    return next;
  }

  if (!currentIdentity) {
    const next: FrontendReadiness = {
      status: "missing-config",
      target,
      host: null,
      generation: null,
      mode: null,
      distribution: null,
      revision: null,
      code: "missing_identity",
      step: "frontend identity",
      reason: "Custom frontend identity metadata is missing.",
      checkedAt: Date.now(),
    };
    setReadiness(next);
    return next;
  }

  const { host, generation } = currentIdentity;
  const isStillCurrent = () => {
    const latest = readIdentity();
    return (
      seq === checkSeq &&
      activeTarget === target &&
      latest !== null &&
      latest.host === host &&
      latest.generation === generation
    );
  };
  const hookPath = readHookPath(host) ?? (await adoptHookPath(host));
  if (!isStillCurrent()) return readinessState;
  if (!hookPath) {
    const next: FrontendReadiness = {
      status: "missing-config",
      target,
      host,
      generation,
      mode: null,
      distribution: null,
      revision: null,
      code: "missing_hook",
      step: "hook configuration",
      reason:
        "Frontend workflow hook is not configured. Open Settings → App (or press Ctrl+Alt+U) to configure it.",
      checkedAt: Date.now(),
    };
    setReadiness(next);
    return next;
  }

  if (typeof navigator !== "undefined" && navigator.onLine === false) {
    const next: FrontendReadiness = {
      status: "offline",
      target,
      host,
      generation,
      mode: readinessState.mode,
      distribution: readinessState.distribution,
      revision: null,
      code: "browser_offline",
      step: "network",
      reason: `Offline. Cannot check custom frontend availability for ${target}.`,
      checkedAt: Date.now(),
    };
    setReadiness(next);
    schedulePoll(target, host, generation);
    return next;
  }

  const sameIdentity = readinessState.host === host && readinessState.generation === generation;
  setReadiness({
    status: "checking",
    target,
    host,
    generation,
    mode: sameIdentity ? readinessState.mode : null,
    distribution: sameIdentity ? readinessState.distribution : null,
    revision: null,
    code: null,
    step: null,
    reason: null,
    checkedAt: sameIdentity && readinessState.target === target ? readinessState.checkedAt : null,
  });

  try {
    const receipt = await request("probe", target);
    if (!isStillCurrent()) return readinessState;
    const { verifyProbeRun } = await import("./forkRun");
    const outcome = await verifyProbeRun(receipt, isStillCurrent);
    if (!outcome || !isStillCurrent()) return readinessState;

    const next: FrontendReadiness = {
      status: outcome.status,
      target,
      host,
      generation,
      mode: outcome.mode,
      distribution: outcome.distribution,
      revision: outcome.revision,
      code: outcome.code,
      step: outcome.step,
      reason: outcome.detail ? safePreparationError(outcome.detail) : null,
      checkedAt: Date.now(),
    };
    setReadiness(next);
    if (next.status === "ready") {
      pollAttempts = 0;
    } else if (
      next.status === "pending" ||
      next.status === "offline" ||
      next.status === "verification-error"
    ) {
      schedulePoll(target, host, generation, outcome.retryAfterMs);
    }
    return next;
  } catch (error) {
    if (!isStillCurrent()) return readinessState;
    const classified = classifyPreProbeError(error, target);
    const next: FrontendReadiness = {
      status: classified.status,
      target,
      host,
      generation,
      mode: sameIdentity ? readinessState.mode : null,
      distribution: sameIdentity ? readinessState.distribution : null,
      revision: null,
      code: classified.code,
      step: classified.step,
      reason: classified.reason,
      checkedAt: Date.now(),
    };
    setReadiness(next);
    if (
      next.status === "offline" ||
      next.status === "verification-error" ||
      next.code === "webhook_rejected"
    ) {
      schedulePoll(target, host, generation);
    }
    return next;
  }
}

export async function refreshReadiness(
  options: { readonly force?: boolean } = {},
): Promise<FrontendReadiness> {
  const bridge = installed();
  if (!bridge) {
    return checkAvailability(null);
  }
  try {
    const state = await bridge.getUpdateState();
    return await checkAvailability(resolveDesktopUpdateTarget(state), options);
  } catch (error) {
    const currentIdentity = readIdentity();
    const next: FrontendReadiness = {
      status: "verification-error",
      target: activeTarget,
      host: currentIdentity?.host ?? null,
      generation: currentIdentity?.generation ?? null,
      mode: readinessState.mode,
      distribution: readinessState.distribution,
      revision: null,
      code: "update_state_error",
      step: "desktop update state",
      reason: safePreparationError(error, "Could not read desktop update state."),
      checkedAt: Date.now(),
    };
    setReadiness(next);
    return next;
  }
}

export function startReadinessMonitor(): () => void {
  if (monitorStop) return monitorStop;
  const bridge = installed();
  if (!bridge) return () => {};

  let lastObservedTarget: string | null | undefined;
  let lastObservedIdentity: string | null | undefined;
  let disposed = false;

  const handleState = (state: DesktopUpdateTargetLike | null | undefined) => {
    if (disposed) return;
    const target = resolveDesktopUpdateTarget(state);
    const current = readIdentity();
    const idKey = current ? `${current.host}:${current.generation}` : null;
    if (target === lastObservedTarget && idKey === lastObservedIdentity) return;
    lastObservedTarget = target;
    lastObservedIdentity = idKey;
    void checkAvailability(target, { force: true }).catch(() => undefined);
  };

  const unsubscribeUpdate =
    typeof bridge.onUpdateState === "function" ? bridge.onUpdateState(handleState) : () => {};

  const onOnline = () => {
    if (disposed || !activeTarget) return;
    if (readinessState.status === "offline" || readinessState.status === "pending") {
      void checkAvailability(activeTarget, { force: true }).catch(() => undefined);
    }
  };
  const onOffline = () => {
    if (disposed || !activeTarget || readinessState.status === "ready") return;
    const current = readIdentity();
    setReadiness({
      ...readinessState,
      status: "offline",
      target: activeTarget,
      host: current?.host ?? readinessState.host,
      generation: current?.generation ?? readinessState.generation,
      code: "browser_offline",
      step: "network",
      reason: `Offline. Cannot check custom frontend availability for ${activeTarget}.`,
      checkedAt: Date.now(),
    });
  };
  const onStorage = (event: StorageEvent) => {
    if (disposed) return;
    const current = readIdentity();
    if (current && event.key === key + current.host && activeTarget) {
      void checkAvailability(activeTarget, { force: true }).catch(() => undefined);
    }
  };
  window.addEventListener("online", onOnline);
  window.addEventListener("offline", onOffline);
  window.addEventListener("storage", onStorage);

  let unsubscribeConnected = () => {};
  const initialIdentity = readIdentity();
  if (initialIdentity) {
    void import("./forkRun")
      .then((mod) => {
        if (disposed || typeof mod.subscribeConnected !== "function") return;
        unsubscribeConnected = mod.subscribeConnected(initialIdentity.host, () => {
          if (disposed || !activeTarget) return;
          if (readinessState.status === "offline" || readinessState.status === "idle") {
            void checkAvailability(activeTarget, { force: true }).catch(() => undefined);
          }
        });
      })
      .catch(() => undefined);
  }

  void bridge
    .getUpdateState()
    .then((state) => handleState(state))
    .catch(() => undefined);

  monitorStop = () => {
    disposed = true;
    clearPollTimer();
    unsubscribeUpdate();
    unsubscribeConnected();
    window.removeEventListener("online", onOnline);
    window.removeEventListener("offline", onOffline);
    window.removeEventListener("storage", onStorage);
    monitorStop = null;
  };
  return monitorStop;
}

let startup: ReturnType<typeof watchStartup> | undefined;

export function startupFailed(error: unknown) {
  return startup?.failed(error);
}

export async function beforeMain() {
  const bridge = installed();
  if (!bridge) return;
  document.documentElement.dataset.frontend = `frontend-version:${import.meta.env.APP_VERSION}`;
  window.addEventListener("keydown", (event) => {
    if (event.ctrlKey && event.altKey && event.code === "KeyU") configure();
  });
  const panel = document.createElement("div");
  const message = document.createElement("p");
  const retry = document.createElement("button");
  retry.textContent = "Retry";
  const copy = document.createElement("button");
  copy.textContent = "Copy fix prompt";
  panel.append(message, retry);
  let attempt = "";
  let failedTarget = "";
  let failedRun: string | null = null;
  retry.onclick = () => {
    if (attempt) localStorage.removeItem(attempt);
    location.reload();
  };
  try {
    const { currentVersion } = await bridge.getUpdateState();
    if (currentVersion === version) {
      startup = watchStartup(window, (verifyOnly) => request("failed", version, verifyOnly));
      return;
    }
    failedTarget = currentVersion;
    document.getElementById("boot-shell")?.replaceChildren(panel);
    message.textContent = "Waiting for the local server… " + recovery;
    const run = await request("activate", currentVersion);
    attempt = run.attempt;
    failedRun = run.runId;
    message.textContent =
      "Preparing frontend for " + currentVersion + "… Workflow " + run.runId + " · " + recovery;
    for (let i = 0; i < 1200; i++) {
      await delay();
      const progress = await fetch("/frontend-progress.json", {
        ...network,
        signal: AbortSignal.timeout(5000),
      })
        .then((r) => r.json())
        .catch(() => null);
      if (progress?.id === run.id) {
        message.textContent =
          "Frontend " +
          currentVersion +
          " · " +
          progress.phase +
          " · " +
          run.runId +
          " · " +
          recovery;
        if (progress.phase === "failed") {
          const reason = sanitizeErrorText(progress.reason);
          throw new Error((reason ? reason + " " : "") + "Inspect frontend workflow " + run.runId);
        }
      }
      const marker = await fetch("/frontend.json", {
        ...network,
        signal: AbortSignal.timeout(10000),
      })
        .then((r) => r.json())
        .catch(() => null);
      if (
        marker?.target !== currentVersion ||
        marker.generation === run.generation ||
        !marker.generation
      )
        continue;
      const reloadKey = key + "/reload";
      if (sessionStorage.getItem(reloadKey) === marker.generation) break;
      sessionStorage.setItem(reloadKey, marker.generation);
      location.reload();
      return await new Promise<never>(() => {});
    }
    throw new Error("Activation timed out");
  } catch (error) {
    document.getElementById("boot-shell")?.replaceChildren(panel);
    const reason = safePreparationError(error);
    message.textContent = reason + " " + recovery;
    // No thread is open yet, so the prompt can only be copied.
    copy.onclick = () =>
      void copyFixPrompt(
        copy,
        buildFixPrompt({ target: failedTarget || "unknown", reason, runId: failedRun }),
      );
    panel.append(copy);
    return await new Promise<never>(() => {});
  }
}

let didMount = false;
export async function mounted() {
  startup?.stop();
  didMount = true;
  if (!installed()) return;
  startReadinessMonitor();
  const current = readIdentity();
  if (!current || !(await resolveHookPath(current.host))) return;
  const acknowledged = key + "/healthy/" + current.generation;
  if (localStorage.getItem(acknowledged)) return;
  const { connected } = await import("./forkRun");
  for (let i = 0; i < 80; i++) {
    if (connected(current.host)) {
      const receipt = await request("healthy", version);
      const { verifyRun } = await import("./forkRun");
      try {
        await verifyRun(receipt, () => true, true);
        localStorage.setItem(acknowledged, "yes");
      } finally {
        localStorage.removeItem(receipt.attempt);
      }
      return;
    }
    await delay();
  }
}

function showVerificationFailureDialog(
  target: string,
  step: string | null,
  reason: string,
  runId: string | null,
) {
  const modal = createStyledDialog({
    kind: "failure",
    role: "alertdialog",
    title: `Could not verify custom frontend for ${target}`,
    body: reason,
    step: step && !reason.includes(step) ? `Failed verification step: ${step}` : null,
    note: "Your current desktop and custom frontend were left unchanged. Retry from Settings → App, or switch to the bundled frontend in recovery settings (Settings → App or View → Restore Bundled Frontend).",
  });
  const prompt = buildFixPrompt({ target, step, reason, runId });
  const close = modal.makeButton("Close", "secondary", () => modal.dialog.close());
  const copy = modal.makeButton(
    "Copy fix prompt",
    "secondary",
    () => void copyFixPrompt(copy, prompt),
  );
  const fix = modal.makeButton("Fix with agent", "primary", () => {
    fix.disabled = true;
    void Promise.resolve(fixHandler?.(prompt) ?? null)
      .catch(() => null)
      .then((focus) => {
        if (!focus) {
          fix.textContent = "No thread available";
          return;
        }
        modal.dialog.close();
        focus();
      });
  });
  modal.open(close);
  return modal.dialog;
}

export async function prepare(expected?: string) {
  const bridge = installed();
  if (!bridge) return expected;
  const state = await bridge.getUpdateState();
  const target = state.downloadedVersion;
  if (!target || (expected && expected !== target)) {
    throw makeFrontendError("Desktop download changed. Retry.", "target_changed", "target check");
  }
  if (!isStableVersion(target)) {
    throw makeFrontendError(
      `Nightly desktop build ${target} is not supported on a custom frontend.`,
      "nightly_not_supported",
      "release channel",
    );
  }
  const current = readIdentity();
  if (!current) {
    throw makeFrontendError(
      "Custom frontend identity metadata is missing.",
      "missing_identity",
      "frontend identity",
    );
  }
  if (!(await resolveHookPath(current.host))) {
    throw makeFrontendError(
      "Frontend workflow hook is not configured. Open Settings → App (or press Ctrl+Alt+U) to configure it.",
      "missing_hook",
      "hook configuration",
    );
  }

  // Enforce verified readiness for this exact target and active identity before preparing.
  if (!isInstallReady(state, readinessState)) {
    const sameContext =
      readinessState.target === target &&
      readinessState.host === current.host &&
      readinessState.generation === current.generation;
    const checked =
      sameContext && readinessState.status !== "idle" && readinessState.status !== "checking"
        ? readinessState
        : await checkAvailability(target, { force: true });
    if (!isInstallReady(state, checked)) {
      throw makeFrontendError(
        describeReadinessGate(target, checked),
        checked.code ?? "not_ready",
        checked.step ?? "readiness gate",
      );
    }
  }

  let cancelled = false;
  const modal = createStyledDialog({
    kind: "progress",
    role: "dialog",
    title: `Preparing custom frontend for ${target}`,
    body: "Verifying the published build before restarting…",
    onCancel: () => {
      cancelled = true;
    },
  });
  const cancelBtn = modal.makeButton("Cancel restart", "secondary", () => {
    cancelled = true;
    modal.dialog.close();
  });
  modal.open(cancelBtn);

  let requestId: string | null = null;
  let runId: string | null = null;
  try {
    const run = await request("prepare", target);
    requestId = run.id;
    runId = run.runId;
    if (cancelled || !modal.dialog.open) {
      throw makeFrontendError("Restart cancelled", "cancelled", "cancelled", true);
    }
    modal.body.textContent = `Verifying build for ${target} (Workflow ${run.runId})…`;
    const { verifyRun } = await import("./forkRun");
    await verifyRun(run, () => !cancelled && modal.dialog.open);
    if (cancelled || !modal.dialog.open) {
      throw makeFrontendError("Restart cancelled", "cancelled", "cancelled", true);
    }
    const latestState = await bridge.getUpdateState();
    if (cancelled || !modal.dialog.open) {
      throw makeFrontendError("Restart cancelled", "cancelled", "cancelled", true);
    }
    if (latestState.downloadedVersion !== target) {
      throw makeFrontendError(
        "Desktop download changed. Retry.",
        "target_changed",
        "target recheck",
      );
    }
    return target;
  } catch (error) {
    const wasCancelled = cancelled || !modal.dialog.open || isPreparationCancelled(error);
    if (modal.dialog.open) modal.dialog.close();
    if (wasCancelled) {
      throw makeFrontendError("Restart cancelled", "cancelled", "cancelled", true, error);
    }
    const step = isFrontendError(error)
      ? error.step
      : error && typeof error === "object" && "step" in error && typeof error.step === "string"
        ? error.step
        : "frontend verification";
    const code = isFrontendError(error)
      ? error.code
      : error && typeof error === "object" && "code" in error && typeof error.code === "string"
        ? error.code
        : "verification_failed";
    const detail = requestId ? await readFailureReason(requestId) : null;
    const reason = detail
      ? `Failed during ${step}: ${detail}`
      : safePreparationError(error, `Could not verify custom frontend for ${target}.`);
    setReadiness({
      status: "verification-error",
      target,
      host: current.host,
      generation: current.generation,
      mode: readinessState.mode,
      distribution: readinessState.distribution,
      revision: null,
      code,
      step,
      reason,
      checkedAt: Date.now(),
    });
    showVerificationFailureDialog(target, step, reason, runId);
    throw makeFrontendError(reason, code, step, false, error);
  } finally {
    if (modal.dialog.open) modal.dialog.close();
    modal.dialog.remove();
  }
}

// For features that a layer adds.
export { network, readIdentity, verifiedOrigin };
