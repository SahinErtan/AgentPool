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
 *   same script, with the same rules.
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

/** Whether the backend answers. */
async function healthy(): Promise<boolean> {
  try {
    const answer = await fetch(HEALTH, {
      signal: AbortSignal.timeout(1000),
    });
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

/**
 * Send one delivery to the pool.
 *
 * Nothing is awaited by the caller: a slow backend must not slow the
 * session down. A failure is swallowed — the pool is a window on a desk,
 * not a part of the work.
 */
function send(payload: Record<string, unknown>): void {
  void (async () => {
    try {
      await ensureServer();
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
      await fetch(ENDPOINT, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      }).catch(() => undefined);
      clearTimeout(timer);
    } catch {
      // A plugin that cannot post simply does not post.
    }
  })();
}

/** Remember what we learned about a session, and return it. */
function remember(sessionID: string, info: any): SessionFacts {
  const known = sessions.get(sessionID) || {};
  const parentID = info?.parentID ?? known.parentID;
  const facts: SessionFacts = {
    id: sessionID,
    directory: info?.directory ?? known.directory,
    title: info?.title ?? known.title,
    agent: info?.agent ?? known.agent,
    model: info?.model ?? known.model,
    parentID,
    // The parent of the parent, when we know it: the parent of a
    // subagent is a session unless it is another subagent.
    parentParentID:
      known.parentParentID ??
      (parentID ? sessions.get(parentID)?.parentID : undefined),
  };
  sessions.set(sessionID, facts);
  return facts;
}

export const AgentPoolPlugin = async () => {
  return {
    /** Everything that happens on OpenCode's event bus. */
    event: async ({ event }: { event: any }) => {
      try {
        const type = event?.type;
        if (typeof type !== "string") return;
        const properties = event?.properties ?? {};
        const sessionID = properties.sessionID;

        if (type === "session.created" || type === "session.updated") {
          if (!sessionID) return;
          const facts = remember(sessionID, properties.info);
          send({
            hook: "event",
            delivery_id: deliveryId(type, event.id),
            event,
            session: facts,
          });
          return;
        }

        if (
          type === "session.idle" ||
          type === "session.deleted" ||
          type === "session.error" ||
          type === "session.status"
        ) {
          if (!sessionID) return;
          send({
            hook: "event",
            delivery_id: deliveryId(type, event.id),
            event,
            session: sessions.get(sessionID) ?? { id: sessionID },
          });
          return;
        }

        if (type === "permission.asked" || type === "question.asked") {
          if (!sessionID) return;
          send({
            hook: "event",
            delivery_id: deliveryId(type, event.id),
            event,
            session: sessions.get(sessionID) ?? { id: sessionID },
          });
          return;
        }

        if (type === "message.updated") {
          const info = properties.info;
          if (!sessionID || !info) return;
          send({
            hook: "event",
            delivery_id: deliveryId(type, event.id),
            event,
            session: sessions.get(sessionID) ?? { id: sessionID },
          });
        }
      } catch {
        // A plugin that breaks must not break the session.
      }
    },

    /** The person asked something: the session starts working. */
    "chat.message": async (input: any, output: any) => {
      try {
        const sessionID = input?.sessionID;
        if (!sessionID) return;
        const facts = remember(sessionID, {
          model: input?.model,
          agent: input?.agent,
        });
        send({
          hook: "chat.message",
          delivery_id: deliveryId("chat.message", input?.messageID),
          session_id: sessionID,
          session: facts,
          model: input?.model,
          agent: input?.agent,
          message: output?.message,
          parts: output?.parts ?? input?.parts,
        });
      } catch {
        // A plugin that breaks must not break the session.
      }
    },

    /** A tool is about to run. */
    "tool.execute.before": async (input: any, output: any) => {
      try {
        const sessionID = input?.sessionID;
        if (!sessionID) return;
        send({
          hook: "tool.execute.before",
          delivery_id: deliveryId("tool.execute.before", input?.callID),
          session_id: sessionID,
          session: sessions.get(sessionID) ?? { id: sessionID },
          tool: input?.tool,
          callID: input?.callID,
          args: output?.args,
        });
      } catch {
        // A plugin that breaks must not break the session.
      }
    },

    /** A tool is done. */
    "tool.execute.after": async (input: any, output: any) => {
      try {
        const sessionID = input?.sessionID;
        if (!sessionID) return;
        send({
          hook: "tool.execute.after",
          delivery_id: deliveryId("tool.execute.after", input?.callID),
          session_id: sessionID,
          session: sessions.get(sessionID) ?? { id: sessionID },
          tool: input?.tool,
          callID: input?.callID,
          title: output?.title,
          args: input?.args ?? output?.args,
        });
      } catch {
        // A plugin that breaks must not break the session.
      }
    },
  };
};

export default AgentPoolPlugin;
