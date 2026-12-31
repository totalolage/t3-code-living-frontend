import { execFile } from "node:child_process";
import { promisify } from "node:util";

const execute = promisify(execFile);
const runner = __RUNNER__;
const phases = {
  probe: ["probe"],
  prepare: ["resolve", "rebase", "check", "build", "verify"],
  activate: ["resolve", "rebase", "check", "build", "verify", "activate"],
  healthy: ["healthy"],
  failed: ["failed"],
};

export default T3.workflow(
  "frontend-v1",
  {
    version: 1,
    payload: T3.WebhookRequest,
    triggers: [T3.webhook("update", { key: ({ body }) => JSON.parse(body).id })],
  },
  Effect.fn(function* ({ body }) {
    const { action } = JSON.parse(body);
    if (!Object.hasOwn(phases, action) || body.length > 1024) return yield* T3.stop("Invalid request");
    let result = "";
    for (const phase of phases[action]) {
      result = yield* T3.step(
        phase,
        { returns: Schema.String },
        Effect.tryPromise({
          try: async (signal) => {
            const { stdout } = await execute(runner[0], [...runner.slice(1), phase, body, String(process.pid)], { signal });
            return stdout.trim();
          },
          catch: () => new Error(`Frontend ${phase} failed. Inspect the private build log.`),
        }),
      );
    }
    return JSON.parse(result);
  }),
);
