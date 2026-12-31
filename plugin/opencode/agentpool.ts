/**
 * AgentPool — the OpenCode plugin.
 *
 * It does two things: it makes sure the pool is running, and it tells
 * the pool what OpenCode is doing. It decides nothing. Every event it
 * sees is forwarded to the backend, and the backend — which knows what a
 * session, a tool call and a token count are — turns it into what the
 * pool draws.
 *
 * The rules are the same as for the Claude Code plugin:
 *
 * - a plugin that fails must never break the session, so every call is
 *   wrapped and nothing is thrown;
 * - a plugin that cannot reach the backend simply delivers nothing;
 * - the backend is started the way the Claude Code plugin starts it: the
 *   same script, with the same rules;
 * - what happened first arrives first. A turn can be over in a tenth of a
 *   second, and an end that overtakes its beginning leaves an agent in the
 *   pool that works for ever.
 *
 * The shape of a plugin is the one of OpenCode v2: an object with an id
 * and a setup that registers what it wants to hear. The package
 * ``@opencode/plugin`` is provided by OpenCode itself; the definition
 * object is written out here, because ``Plugin.define`` only adds types.
 * The names and the shapes below are the ones of ``@opencode/schema`` 2.7.0.
 *
 * OpenCode loads the plugins of ``~/.config/opencode/plugins/`` when its
 * server starts. ``make plugin-opencode`` puts this file there.
 */

import { spawn } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const PORT = process.env.AGENTPOOL_PORT || "38000";
const ENDPOINT = `http://127.0.0.1:${PORT}/ingest/opencode`;
const HEALTH = `http://127.0.0.1:${PORT}/api/health`;

/** Where ``make plugin`` writes the folder of the project. */
const ROOT_FILE = join(process.env.HOME || "", ".config", "agentpool", "root");

/**
 * The events of the bus that the pool cares about.
 *
 * Every name here is one the server knows: a name it does not know is
 * ignored with a warning, and a warning on every start is noise. A name it
 * knows is not a name it sends, though — ``session.idle`` is still on its
 * list and never comes. The end of a turn is the end of its *execution*.
 */
const EVENTS = [
  "session.created",
  "session.renamed",
  "session.agent.selected",
  "session.model.selected",
  "session.execution.started",
  "session.execution.succeeded",
  "session.execution.failed",
  "session.execution.interrupted",
  "session.step.started",
  "session.step.ended",
  "session.usage.updated",
  "session.archived",
  "session.deleted",
  "permission.asked",
  "permission.replied",
  "form.created",
  "form.replied",
  "form.cancelled",
  "experimental.job.updated",
];

/**
 * How often the pool is told that a background job still runs.
 *
 * A build of ten minutes says nothing between its beginning and its end, and
 * the pool takes an agent that is silent for a minute and a half for stalled.
 * The plugin lives in the server that runs the job, so its silence means
 * something: when the server is killed, nobody speaks for the job any more.
 */
const JOB_BEAT_MS = 30000;

/** What the pool is told about a session, learned from its events. */
type SessionFacts = {
  id?: string;
  directory?: string;
  title?: string;
  agent?: string;
  model?: any;
  parentID?: string;
  /** The parent of the parent: it says whether the parent is a session
   *  or another subagent, and the pool needs to know to name it right. */
  parentParentID?: string;
};

/** The sessions we know about, by the id OpenCode gives them. */
const sessions = new Map<string, SessionFacts>();

/** The sessions OpenCode was asked about, so each is asked about once. */
const asked = new Set<string>();

/** How long OpenCode may take to answer a question about a session. */
const ASK_TIMEOUT_MS = 2000;

/**
 * How many deliveries may wait for the backend. A backend that hangs must
 * not fill the memory of OpenCode; what is dropped here is read from the
 * database by the backend later.
 */
const MAX_WAITING = 500;

/** How long the plugin waits for the backend before it gives up. */
const TIMEOUT_MS = 3000;

/** How long the plugin waits for the backend to come up. */
const START_TIMEOUT_MS = 20000;

let counter = 0;

/**
 * A delivery id that no other delivery has.
 *
 * The backend uses it to apply one delivery once: a call that is retried
 * must not be counted twice.
 */
function deliveryId(hook: string, id?: string): string {
  counter += 1;
  return id ? `${hook}:${id}` : `${hook}:${counter}:${Date.now()}`;
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** The answer of a promise, or nothing when it takes too long. */
async function within<T>(answer: Promise<T>, ms: number): Promise<T | undefined> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<undefined>((resolve) => {
    timer = setTimeout(() => resolve(undefined), ms);
  });
  try {
    return await Promise.race([answer, late]);
  } finally {
    clearTimeout(timer);
  }
}

/** Whether the backend answers. */
async function healthy(): Promise<boolean> {
  try {
    const answer = await fetch(HEALTH, { signal: AbortSignal.timeout(1000) });
    return answer.ok;
  } catch {
    return false;
  }
}

/** The folder the AgentPool project lives in. */
function projectRoot(): string | null {
  if (process.env.AGENTPOOL_ROOT && existsSync(process.env.AGENTPOOL_ROOT)) {
    return process.env.AGENTPOOL_ROOT;
  }
  try {
    const root = readFileSync(ROOT_FILE, "utf-8").trim();
    return root ? root : null;
  } catch {
    return null;
  }
}

/**
 * The script that starts the backend.
 *
 * It is the same script the Claude Code plugin uses: one place that
 * knows how to start the pool. It sits next to this file when
 * ``make plugin-opencode`` installs the plugin, and in the project
 * itself when it does not.
 */
function serverScript(): string | null {
  const meta = import.meta as unknown as { dir?: string };
  if (meta.dir) {
    const beside = join(meta.dir, "agentpool-ensure-server.sh");
    if (existsSync(beside)) return beside;
  }
  const root = projectRoot();
  if (root) {
    const inProject = join(root, "plugin/agentpool/scripts/agentpool-ensure-server.sh");
    if (existsSync(inProject)) return inProject;
  }
  return null;
}

/** Start the backend and wait for it to answer. */
async function startServer(): Promise<boolean> {
  const script = serverScript();
  if (!script) return false;
  try {
    await new Promise<void>((resolve) => {
      const child = spawn("bash", [script], {
        detached: true,
        stdio: "ignore",
        env: { ...process.env, AGENTPOOL_ONLY_START: "1" },
      });
      // The script starts the backend and goes away; the backend must not
      // die with the plugin.
      child.unref();
      child.on("exit", () => resolve());
      child.on("error", () => resolve());
    });
  } catch {
    return false;
  }

  const waited = Date.now();
  while (Date.now() - waited < START_TIMEOUT_MS) {
    if (await healthy()) return true;
    await sleep(200);
  }
  return false;
}

/** When the backend was last asked to start, and whether it is starting. */
let lastStart = 0;
let starting = false;

/**
 * Make sure the pool is running.
 *
 * The Claude Code plugin starts the backend on ``SessionStart``, so a
 * pool that is opened with a Claude Code session is always there. An
 * OpenCode session that comes first must find the same thing, or the
 * events of its first turn are delivered to a port nobody listens on.
 *
 * The backend is asked every time — the answer is a round trip on the
 * machine itself — but it is only *started* once in a while: a backend
 * that will not come up must not be started again for every event.
 */
async function ensureServer(): Promise<void> {
  try {
    if (await healthy()) return;
  } catch {
    // A pool that does not answer is a pool that has to be started.
  }
  const now = Date.now();
  if (starting || now - lastStart < 30000) return;
  starting = true;
  lastStart = now;
  try {
    await startServer();
  } finally {
    starting = false;
  }
}

/** Post one delivery. A failure is swallowed. */
async function post(payload: Record<string, unknown>, wake: boolean): Promise<void> {
  try {
    if (wake) await ensureServer();
    await fetch(ENDPOINT, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    // A plugin that cannot post simply does not post: the pool is a window
    // on a desk, not a part of the work.
  }
}

/** The deliveries that wait, as one chain: each starts when the last is done. */
let line: Promise<void> = Promise.resolve();
let waiting = 0;

/**
 * Put one delivery in the line.
 *
 * Nothing is awaited by the caller: a slow backend must not slow the
 * session down. The payload is built when its turn comes, because what is
 * known about a session may still be on its way. A delivery that is no news
 * does not ``wake`` the backend: a pool that was stopped on purpose must not
 * come back because a job is still running.
 */
function send(build: () => Promise<Record<string, unknown>>, wake = true): void {
  if (waiting >= MAX_WAITING) return;
  waiting += 1;
  line = line
    .then(async () => post(await build(), wake))
    .catch(() => undefined)
    .finally(() => {
      waiting -= 1;
    });
}

/** Remember what we learned about a session, and return it. */
function remember(sessionID: string, info: any): SessionFacts {
  const known = sessions.get(sessionID) ?? {};
  const facts: SessionFacts = {
    id: sessionID,
    directory: info?.location?.directory ?? known.directory,
    title: info?.title ?? known.title,
    agent: info?.agent ?? known.agent,
    model: info?.model ?? known.model,
    parentID: info?.parentID ?? known.parentID,
  };
  sessions.set(sessionID, facts);
  return facts;
}

/**
 * Everything there is to know about a session.
 *
 * The bus only tells what changes. A session that is older than the plugin
 * was created before anybody listened, so OpenCode is asked about it once —
 * above all for its parent: without it a subagent looks like a session of
 * its own, and the pool draws one agent as two.
 */
async function factsOf(ctx: any, sessionID: string): Promise<SessionFacts> {
  if (!asked.has(sessionID)) {
    asked.add(sessionID);
    try {
      const info = await within(ctx.session.get({ sessionID }), ASK_TIMEOUT_MS);
      // What the bus said in the meantime is newer than the answer.
      const heard = sessions.get(sessionID);
      remember(sessionID, info);
      if (heard) {
        remember(sessionID, { ...heard, location: { directory: heard.directory } });
      }
    } catch {
      // A session that is deleted has no record any more.
    }
  }
  const facts = sessions.get(sessionID) ?? { id: sessionID };
  if (!facts.parentID) return facts;
  // The parent of a subagent is a session unless it has a parent itself.
  const parent = await factsOf(ctx, facts.parentID);
  return { ...facts, parentParentID: parent.parentID };
}

/** The events that carry facts about a session, and not only news of it. */
const TELLING = new Set([
  "session.created",
  "session.renamed",
  "session.agent.selected",
  "session.model.selected",
  "session.step.started",
]);

/**
 * What is new about a background job, or nothing.
 *
 * ``running`` holds the jobs to speak for. The progress of a job is left out:
 * it may carry whole pictures, and the pool only asks whether it runs. A
 * subagent is a job as well, but its own session speaks for it.
 */
function jobNews(running: Map<string, any>, info: any): any {
  const { progress: _progress, ...job } = info;
  if (job.status !== "running") {
    running.delete(job.id);
    return job;
  }
  if (job.kind === "subagent") return job;
  const known = running.has(job.id);
  running.set(job.id, job);
  return known ? undefined : job;
}

export default {
  /** The name of the plugin. OpenCode shows it in its list. */
  id: "agentpool",

  /** What the plugin wants to hear. */
  async setup(ctx: any): Promise<() => void> {
    const controller = new AbortController();
    const jobs = new Map<string, any>();

    // The bus of the server: every session, every message, every
    // question that needs an answer.
    void (async () => {
      try {
        const stream = ctx.event.subscribe({
          types: EVENTS,
          signal: controller.signal,
        });
        for await (const event of stream) {
          try {
            const { id, type, data: said } = (event ?? {}) as any;
            // A question is a form, and a form names its session inside; so
            // does a background job.
            const sessionID = said?.sessionID ?? said?.form?.sessionID ?? said?.info?.sessionID;
            if (!sessionID) continue;
            let data = said;
            if (type === "experimental.job.updated") {
              const info = jobNews(jobs, said.info);
              if (!info) continue;
              data = { info };
            }
            if (TELLING.has(type)) remember(sessionID, data);
            send(async () => {
              const session = await factsOf(ctx, sessionID);
              if (type === "session.deleted") {
                sessions.delete(sessionID);
                asked.delete(sessionID);
              }
              return {
                hook: "event",
                delivery_id: deliveryId("event", id),
                event: { id, type, data },
                session,
              };
            });
          } catch {
            // An event that cannot be read is an event that is dropped.
          }
        }
      } catch {
        // The stream ended, or never began.
      }
    })();

    // The tools that run.
    await ctx.tool.hook("execute.before", async (event: any) => {
      try {
        if (!event?.sessionID) return;
        const { sessionID, id, tool, input } = event;
        send(async () => ({
          hook: "tool.execute.before",
          delivery_id: deliveryId("tool.execute.before", id),
          session_id: sessionID,
          session: await factsOf(ctx, sessionID),
          tool,
          callID: id,
          args: input,
        }));
      } catch {
        // A tool call that cannot be sent is a tool call that is dropped.
      }
    });

    await ctx.tool.hook("execute.after", async (event: any) => {
      try {
        if (!event?.sessionID) return;
        const { sessionID, id, tool, status } = event;
        send(async () => ({
          hook: "tool.execute.after",
          delivery_id: deliveryId("tool.execute.after", id),
          session_id: sessionID,
          session: await factsOf(ctx, sessionID),
          tool,
          callID: id,
          status,
        }));
      } catch {
        // A tool call that cannot be sent is a tool call that is dropped.
      }
    });

    // What the person asked: the session starts working.
    await ctx.session.hook("prompt", async (event: any) => {
      try {
        if (!event?.sessionID) return;
        const { sessionID, messageID } = event;
        const text = event?.prompt?.text;
        send(async () => ({
          hook: "chat.message",
          delivery_id: deliveryId("chat.message", messageID),
          session_id: sessionID,
          session: await factsOf(ctx, sessionID),
          message_id: messageID,
          prompt: typeof text === "string" ? text : undefined,
        }));
      } catch {
        // A prompt that cannot be sent is a prompt that is dropped.
      }
    });

    const beat = setInterval(() => {
      for (const job of jobs.values()) {
        send(
          async () => ({
            hook: "job.alive",
            delivery_id: deliveryId("job.alive"),
            job,
            session: await factsOf(ctx, job.sessionID),
          }),
          false,
        );
      }
    }, JOB_BEAT_MS);
    // A timer must not keep the server from closing.
    beat.unref?.();

    // The pool stops hearing when the plugin is unloaded.
    return () => {
      controller.abort();
      clearInterval(beat);
    };
  },
};
