/**
 * AgentPool — the OpenCode plugin.
 *
 * It does one thing: it tells the pool what OpenCode is doing. It
 * decides nothing. Every event it sees is forwarded to the backend, and
 * the backend — which knows what a session, a tool call and a token
 * count are — turns it into what the pool draws.
 *
 * The rules are the same as for the Claude Code plugin:
 *
 * - a plugin that fails must never break the session, so every call is
 *   wrapped and nothing is thrown;
 * - a plugin that cannot reach the backend simply delivers nothing;
 * - nothing waits for the answer: the call is fired and forgotten.
 *
 * OpenCode loads the plugins of ``~/.config/opencode/plugins/`` when its
 * server starts. ``make plugin-opencode`` puts this file there.
 */

const PORT = process.env.AGENTPOOL_PORT || "38000";
const ENDPOINT = `http://127.0.0.1:${PORT}/ingest/opencode`;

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

/**
 * Send one delivery to the pool.
 *
 * Nothing is awaited by the caller: a slow backend must not slow the
 * session down. A failure is swallowed — the pool is a window on a desk,
 * not a part of the work.
 */
function send(payload: Record<string, unknown>): void {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
    fetch(ENDPOINT, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    })
      .catch(() => undefined)
      .finally(() => clearTimeout(timer));
  } catch {
    // A plugin that cannot post simply does not post.
  }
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
