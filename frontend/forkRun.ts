/* oxlint-disable t3code/no-untranslated-copy -- Custom frontend workflow verification runs outside i18n catalogs. */
import { appAtomRegistry as registry } from "./rpc/atomRegistry";
import { primaryEnvironmentIdAtom } from "./state/primaryEnvironment";
import { environmentSummaries } from "./state/presentation";
import { serverEnvironment } from "./state/server";

export interface FrontendWorkflowRequest {
  readonly runId: string;
  readonly id: string;
  readonly host: string;
  readonly generation: string;
  readonly target: string;
}

export interface FrontendProbeOutcome {
  readonly status: "ready" | "pending" | "offline" | "verification-error" | "unsupported";
  readonly code: string;
  readonly step: string | null;
  readonly mode: "distribution" | "source" | null;
  readonly distribution: string | null;
  readonly revision: string | null;
  readonly detail: string | null;
  readonly retryAfterMs?: number | null;
}

const HEX40 = /^[a-f0-9]{40}$/;
const HEX64 = /^[a-f0-9]{64}$/;
const STABLE_VERSION = /^[0-9]{1,8}(?:\.[0-9]{1,8}){2}$/;

const PHASE_LABELS: Record<string, string> = {
  probe: "availability check",
  resolve: "release resolution",
  rebase: "patch replay",
  check: "source checks",
  build: "frontend build",
  verify: "bundle verification",
  activate: "frontend activation",
  healthy: "health check",
};

function sanitizeWorkflowText(value: string): string {
  return value
    .replace(/\/api\/hooks\/[^\s"'<>]+/g, "[redacted hook]")
    .replace(/https?:\/\/[^\s"'<>]+/g, "[redacted url]")
    .replace(/\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b/g, "[redacted token]")
    .replace(/\bBearer\s+\S+/gi, "Bearer [redacted]")
    .replace(/(?:\/(?:Users|home|var|tmp|private|etc)\/[^\s"'<>:,;)]+)/g, "[redacted path]")
    .replace(/[A-Za-z]:\\[^\s"'<>:,;)]+/g, "[redacted path]")
    .replace(/\s+/g, " ")
    .trim();
}

function extractFailureDetail(
  value: {
    readonly run: {
      readonly status: string;
      readonly detail?: string | null | undefined;
      readonly progress?:
        | {
            readonly step?: { readonly name: string; readonly status: string } | null | undefined;
          }
        | null
        | undefined;
    };
    readonly steps?:
      | ReadonlyArray<{
          readonly name: string;
          readonly status: string;
          readonly detail?: string | null | undefined;
        }>
      | undefined;
  },
  runId: string,
): { readonly step: string; readonly message: string } {
  const failedStep =
    value.steps?.findLast((step) => step.status === "failed") ??
    (value.run.progress?.step?.status === "failed"
      ? { name: value.run.progress.step.name, detail: null }
      : undefined);
  const rawStep = failedStep?.name ?? null;
  const stepLabel = rawStep ? (PHASE_LABELS[rawStep] ?? rawStep) : "workflow verification";
  if (value.run.status === "cancelled") {
    return { step: stepLabel, message: `Frontend workflow ${runId} was cancelled.` };
  }
  const rawDetail =
    (typeof failedStep?.detail === "string" && failedStep.detail.trim()) ||
    (typeof value.run.detail === "string" && value.run.detail.trim()) ||
    "";
  const safeDetail = rawDetail ? sanitizeWorkflowText(rawDetail) : "";
  if (safeDetail) {
    return {
      step: stepLabel,
      message: `Failed during ${stepLabel}: ${safeDetail}`,
    };
  }
  return {
    step: stepLabel,
    message: `Failed during ${stepLabel}. Check frontend workflow ${runId} and retry.`,
  };
}

function makeStepError(message: string, step: string, code: string): Error {
  const error = new Error(message) as Error & { step?: string; code?: string };
  error.step = step;
  error.code = code;
  return error;
}

export function connected(host: string) {
  const primary = registry.get(primaryEnvironmentIdAtom);
  return (
    primary === host &&
    registry.get(environmentSummaries.connectedEnvironmentIdsAtom).includes(primary)
  );
}

export function subscribeConnected(host: string, onConnected: () => void): () => void {
  if (typeof registry.subscribe !== "function") return () => {};
  let wasConnected = connected(host);
  return registry.subscribe(environmentSummaries.connectedEnvironmentIdsAtom, () => {
    const isNowConnected = connected(host);
    if (isNowConnected && !wasConnected) onConnected();
    wasConnected = isNowConnected;
  });
}

export async function verifyRun(
  request: FrontendWorkflowRequest,
  active: () => boolean,
  health = false,
) {
  const environmentId = registry.get(primaryEnvironmentIdAtom);
  if (!environmentId || environmentId !== request.host)
    throw makeStepError("Local environment unavailable", "local environment", "local_unavailable");
  const atom = serverEnvironment.workflowRun({ environmentId, input: { runId: request.runId } });
  const release = registry.mount(atom);
  try {
    for (let i = 0; i < 900; i++) {
      if (!active()) {
        const cancelled = makeStepError("Restart cancelled", "cancelled", "cancelled") as Error & {
          cancelled?: boolean;
        };
        cancelled.cancelled = true;
        throw cancelled;
      }
      const state = registry.get(atom);
      if (state._tag === "Success") {
        const { run } = state.value;
        if (run.status === "completed") {
          const r = run.result;
          if (
            health &&
            run.workflow === "frontend-v1" &&
            run.runId === request.runId &&
            r &&
            typeof r === "object" &&
            "generation" in r &&
            r.generation === request.generation &&
            "target" in r &&
            r.target === request.target
          )
            return;
          if (
            run.workflow === "frontend-v1" &&
            run.runId === request.runId &&
            r &&
            typeof r === "object" &&
            "id" in r &&
            r.id === request.id &&
            "target" in r &&
            r.target === request.target &&
            "generation" in r &&
            r.generation === request.generation &&
            "action" in r &&
            r.action === "prepare" &&
            "recipe" in r &&
            r.recipe === 1 &&
            "digest" in r &&
            typeof r.digest === "string" &&
            HEX64.test(r.digest) &&
            "host" in r &&
            r.host === request.host &&
            "tip" in r &&
            "commit" in r &&
            "base" in r &&
            [r.tip, r.commit, r.base].every(
              (value) => typeof value === "string" && HEX40.test(value),
            )
          )
            return;
          throw makeStepError("Invalid frontend receipt", "workflow receipt", "invalid_receipt");
        }
        if (run.status !== "running" && run.status !== "waiting") {
          const failure = extractFailureDetail(state.value, request.runId);
          throw makeStepError(failure.message, failure.step, "workflow_failed");
        }
      }
      await new Promise<void>((resolve) => window.setTimeout(resolve, 2000));
      registry.refresh(atom);
    }
    throw makeStepError(
      "Timed out waiting for frontend verification workflow " + request.runId + ".",
      "workflow verification",
      "workflow_timeout",
    );
  } finally {
    release();
  }
}

export async function verifyProbeRun(
  request: FrontendWorkflowRequest,
  active: () => boolean,
): Promise<FrontendProbeOutcome | null> {
  const environmentId = registry.get(primaryEnvironmentIdAtom);
  if (!environmentId || environmentId !== request.host) {
    return {
      status: "offline",
      code: "local_unavailable",
      step: "local environment",
      mode: null,
      distribution: null,
      revision: null,
      detail: "Local T3 server is not connected yet.",
    };
  }
  const atom = serverEnvironment.workflowRun({ environmentId, input: { runId: request.runId } });
  const release = registry.mount(atom);
  try {
    for (let i = 0; i < 60; i++) {
      if (!active()) return null;
      const state = registry.get(atom);
      if (state._tag === "Success") {
        const { run } = state.value;
        if (run.status === "completed") {
          const r = run.result;
          if (
            run.workflow !== "frontend-v1" ||
            run.runId !== request.runId ||
            !r ||
            typeof r !== "object" ||
            Array.isArray(r)
          ) {
            return {
              status: "verification-error",
              code: "invalid_probe_receipt",
              step: "workflow receipt",
              mode: null,
              distribution: null,
              revision: null,
              detail: "Readiness check returned an invalid workflow receipt.",
            };
          }
          const rec = r as Record<string, unknown>;
          if (
            rec.id !== request.id ||
            rec.action !== "probe" ||
            rec.host !== request.host ||
            rec.generation !== request.generation ||
            rec.target !== request.target ||
            typeof rec.status !== "string"
          ) {
            return {
              status: "verification-error",
              code: "incompatible_probe_receipt",
              step: "workflow receipt",
              mode: null,
              distribution: null,
              revision: null,
              detail:
                "Readiness check returned an incompatible response. Update the local frontend helper and retry.",
            };
          }
          const mode = rec.mode === "distribution" || rec.mode === "source" ? rec.mode : null;
          const distribution =
            typeof rec.distribution === "string" && rec.distribution.length > 0
              ? rec.distribution
              : null;
          const code = typeof rec.code === "string" && rec.code ? rec.code : rec.status;
          const step = typeof rec.step === "string" && rec.step ? rec.step : null;
          const detail =
            typeof rec.detail === "string" && rec.detail.trim()
              ? sanitizeWorkflowText(rec.detail)
              : null;

          if (rec.status === "ready") {
            const validDistribution =
              mode === "distribution" &&
              distribution !== null &&
              typeof rec.revision === "string" &&
              HEX40.test(rec.revision) &&
              typeof rec.digest === "string" &&
              HEX64.test(rec.digest);
            const validSource =
              mode === "source" && typeof rec.tip === "string" && HEX40.test(rec.tip);
            const validCommon =
              rec.ok === true &&
              rec.recipe === 1 &&
              typeof rec.target === "string" &&
              STABLE_VERSION.test(rec.target) &&
              typeof rec.base === "string" &&
              HEX40.test(rec.base);
            if (!validCommon || (!validDistribution && !validSource)) {
              return {
                status: "verification-error",
                code: "invalid_ready_receipt",
                step: "workflow receipt",
                mode,
                distribution,
                revision: null,
                detail: "Readiness check did not include a verified build receipt.",
              };
            }
            return {
              status: "ready",
              code: "ready",
              step: null,
              mode,
              distribution,
              revision: typeof rec.revision === "string" ? rec.revision : null,
              detail: null,
            };
          }
          if (rec.status === "pending") {
            return {
              status: "pending",
              code,
              step: step ?? "release lookup",
              mode,
              distribution,
              revision: null,
              detail:
                detail ??
                (distribution
                  ? `Waiting for ${distribution} to publish a stable build for ${request.target}.`
                  : `Waiting for a published stable build for ${request.target}.`),
            };
          }
          if (rec.status === "offline") {
            const retryAfterMs =
              typeof rec.retryAfterMs === "number" &&
              Number.isFinite(rec.retryAfterMs) &&
              rec.retryAfterMs > 0
                ? Math.min(Math.max(Math.round(rec.retryAfterMs), 60_000), 3_600_000)
                : null;
            return {
              status: "offline",
              code,
              step: step ?? "network",
              mode,
              distribution,
              revision: null,
              detail: detail ?? "Offline or unable to reach the configured frontend distribution.",
              retryAfterMs,
            };
          }
          if (rec.status === "unsupported") {
            return {
              status: "unsupported",
              code,
              step: step ?? "release channel",
              mode,
              distribution,
              revision: null,
              detail:
                detail ??
                `Desktop release ${request.target} is not supported on a custom frontend.`,
            };
          }
          return {
            status: "verification-error",
            code,
            step: step ?? "verification",
            mode,
            distribution,
            revision: null,
            detail: detail ?? "Custom frontend verification failed.",
          };
        }
        if (run.status !== "running" && run.status !== "waiting") {
          const failure = extractFailureDetail(state.value, request.runId);
          return {
            status: "verification-error",
            code: "workflow_failed",
            step: failure.step,
            mode: null,
            distribution: null,
            revision: null,
            detail: failure.message,
          };
        }
      }
      await new Promise<void>((resolve) => window.setTimeout(resolve, 500));
      if (typeof registry.refresh === "function") registry.refresh(atom);
    }
    return {
      status: "offline",
      code: "probe_timeout",
      step: "availability check",
      mode: null,
      distribution: null,
      revision: null,
      detail: "Timed out waiting for custom frontend availability check.",
    };
  } finally {
    release();
  }
}
