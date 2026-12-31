# The hook events

AgentPool listens to two sources. Claude Code comes through its hook
system: the hooks are registered by the plugin in
`plugin/agentpool/hooks/hooks.json`, every event is posted to
`http://127.0.0.1:38000/hooks/<EventName>` and the payload is the standard
hook input JSON. OpenCode comes through its plugin
(`plugin/opencode/agentpool.ts`), which posts to
`http://127.0.0.1:38000/ingest/opencode`.

Both are turned into the same events, and the pool shows the agents of both
at once. The events of OpenCode are in [the OpenCode section](#the-events-of-opencode)
below.

## What each event does

| Event | What the backend does |
|---|---|
| `SessionStart` | A session appears. A character walks in through the gate and takes a lounger. |
| `UserPromptSubmit` | The session starts working. Its character climbs into the pool and swims. |
| `PreToolUse` | A tool is about to run. For the `Agent` tool the description is remembered, because it arrives before the agent id. |
| `PostToolUse` | The tool is done. For the `Agent` tool the result carries the `agentId`, so the subagent is created and starts swimming. For every other tool the session is marked busy, and the tool is remembered. |
| `SubagentStart` | A subagent starts. It appears in its own lane. |
| `SubagentStop` | The subagent is done. It climbs out and takes a lounger. |
| `Stop` | The session is done. Its character climbs out of the pool. |
| `SessionEnd` | The session is closed. The character walks out through the gate and disappears. |
| `Notification` | Claude Code wants attention. The agent is marked as waiting. |

## The fields that matter

- `session_id` — the identity of the session. It becomes `session:<id>`.
- `agent_id` — only present for a subagent. It becomes `sub:<id>`.
- `agent_type` — the kind of subagent, for example `Explore`.
- `cwd` — the folder the session works in.
- `prompt` — the text of the prompt, kept as the detail of the agent.
- `source` — on `SessionStart`: `startup`, `resume` or `clear`.
- `model` — on `SessionStart`: the model the session runs on. It is the
  model the session *started* on: `/model` changes it while the session
  runs, and the transcript is what says which one it runs on now.
- `effort` — on the tool calls and on `Stop`: the reasoning effort the
  agent works at, as `{"level": "medium"}`.

## The payload is not the whole truth

Two things the pool shows do not come from a hook at all:

- **The model of a running session.** The transcript of the session names
  the model of its last assistant turn, and that is the one that is
  current. The reconciler reads it every 30 seconds.
- **The model of a subagent.** Its hook payload has none; the metadata
  file next to its transcript does: `pickedEffortModel`.

The token counts come from the same place: the usage of the last
assistant turn is the context that was sent and what came out of it.

## The description arrives late

The `PreToolUse` hook for the `Agent` tool carries the *description* of the
subagent, but not its id: the id is only known once the tool call is done. The
backend keeps the description with the `tool_use_id` and joins the two when
the `PostToolUse` result arrives with `agentId`.

This is why the bridge has a `spawn_hint` and a `spawn_bind` event: the agent
is created twice, once without a name and once with it.

## Every tool, not only the Agent tool

The tool hooks used to watch the `Agent` tool alone, which meant the
inspector only ever showed the subagent spawns. They watch every tool
now, so the list of recent tool calls is the real one.

A delivery that is retried is applied once: the events are told apart by
the `tool_use_id` and the `agent_id`, which are unique for one call.

## Every hook must be harmless

The dashboard is a background thing. A hook that fails must never break the
session, so:

- the ingest endpoint always answers `200`, even for a payload it cannot
  read;
- the scripts in the plugin always exit `0`;
- a hook that cannot reach the backend simply delivers nothing.

## A note on `parent_tool_use_id`

There is no such field in a hook payload. It only exists in the Agent SDK
stream format, so the bridge does not use it.

## The events of OpenCode

OpenCode has no hooks of its own for this: it has a plugin with an event
bus and a handful of hooks. The plugin (`plugin/opencode/agentpool.ts`)
forwards what it sees to `http://127.0.0.1:38000/ingest/opencode`, and
the backend turns it into the same events.

The shapes below were captured from OpenCode **2.7.0** and agree with the types
it publishes (`@opencode/schema`). The payload of an event is in `data`.

The plugin **forwards, it does not interpret**. It keeps what it learned
about a session — its folder, its title, its agent, its model, its parent —
and sends it with every delivery, so the backend does not have to ask for it.
What the bus did not say, because the session is older than the plugin, it
asks OpenCode for once, with `ctx.session.get`. The parent matters most:
without it a subagent looks like a session, and is drawn twice.

The deliveries are sent **one after the other**. A turn can be over in a tenth
of a second, and an end that overtakes its beginning leaves an agent in the
pool that works for ever.

### The shape of the plugin

OpenCode v2 loads a plugin as a file that exports an object with an `id`
and a `setup` that asks for what it wants to hear:

```ts
export default {
  id: "agentpool",
  async setup(ctx) {
    // The bus of the server.
    for await (const event of ctx.event.subscribe({ types: [...] })) { ... }
    // The tools that run.
    await ctx.tool.hook("execute.before", (event) => { ... })
    await ctx.tool.hook("execute.after", (event) => { ... })
    // What the person asked.
    await ctx.session.hook("prompt", (event) => { ... })
    return () => { /* the pool stops hearing */ }
  },
}
```

The package `@opencode/plugin` is provided by OpenCode itself, and
`Plugin.define` only adds types, so the object is written out here — the
plugin file is also bundled by the test suite, and a file that reaches
for a package the test cannot resolve is a file that cannot be tested.

A name the server does not know is ignored with a warning in its log. The
opposite is silent, and worse: `session.idle` and `session.status` are names
the server still knows and never sends. To see what is really on the bus,
subscribe without `types` in a small plugin and write everything down.

### The pool comes up by itself

The Claude Code plugin starts the backend on `SessionStart`, so a pool
that is opened with a Claude Code session is always there. The OpenCode
plugin does the same before it sends anything: it asks the backend
whether it answers, and if it does not, it starts it with the same script
the Claude Code plugin uses.

The script is told to only start, and not to deliver a hook: the
OpenCode plugin has no Claude Code payload to hand over, and one that
was delivered out of the wrong place would put a session with no id into
the pool.

A backend that will not come up is not started again for every event —
the plugin waits half a minute between two attempts.

| What the plugin sends | What the backend does |
|---|---|
| `event` — `session.created` | A session appears. A child session is a subagent, and it takes the lane of its parent. |
| `event` — `session.execution.started` | The session starts working. |
| `event` — `session.execution.succeeded`, `.failed`, `.interrupted` | The turn is done, and why. The character climbs out of the pool. |
| `event` — `session.renamed`, `session.agent.selected`, `session.model.selected`, `session.step.started` | The facts of the session change. Its state is left alone. |
| `event` — `session.step.ended` | The tokens of the last answer. |
| `event` — `session.usage.updated` | The tokens of the whole session. |
| `event` — `session.deleted`, `session.archived` | The session is put away. The character walks out through the gate. |
| `event` — `permission.asked`, `form.created` | OpenCode wants an answer. The agent raises its hand, a subagent as well. |
| `event` — `permission.replied`, `form.replied`, `form.cancelled` | It was answered. The hand goes down. |
| `event` — `experimental.job.updated` | A background job started or ended. A subagent is a job as well, and is ignored here: its own session speaks for it. A command that was waited for is only ever `completed`, and is ignored too. The name is experimental in OpenCode, so look here first when the jobs stop showing. |
| `job.alive` | The job still runs. Sent every half minute. |
| `chat.message` | The session starts working. Its prompt is the text of the message. |
| `tool.execute.before` | A tool is about to run. The summary says what it does. |
| `tool.execute.after` | The tool is done. |

### What OpenCode names differently

| In the pool | In Claude Code | In OpenCode |
|---|---|---|
| the model | `model` | `model` = `{id, providerID, variant}`; the pool shows `provider/id` |
| the effort | `effort.level` | `model.variant` — the same idea with another name |
| the tokens of a turn | the transcript | `tokens` = `{input, output, reasoning, cache: {read, write}}` |
| the subagent's kind | `agent_type` | `agent` — the name of the agent the subagent runs as |
| a subagent | the `Agent` tool | a **child session**, with `parentID` |
| the folder | `cwd` | `location.directory` |
| the tools | `Bash`, `Read`, `Agent`, … | `shell`, `read`, `subagent`, …; the bridge translates them, so that a view has to know one set of names only |

The tokens of OpenCode are counted in three parts: the ones that were
sent, the ones that came from the cache and the ones that were written to
it. All of them are context that was sent, so they are the context the
pool shows.

### What OpenCode does not have

**No session end.** An OpenCode session stays on disk and can be resumed
later; the process that ran it may be long gone. The pool therefore ends
an OpenCode session the way it ends a quiet Claude Code one: the
character climbs out, and the sweeper takes it away when nobody says
anything for a while. The next prompt brings it back.

**No list of background tasks.** Claude Code's `Stop` payload carries the
work that is still running. OpenCode's subagents are child sessions, and
that is where they come from.

### The state of OpenCode on disk

OpenCode keeps its sessions in a SQLite database
(`~/.local/share/opencode/opencode.db`), in the table `session_v2` — or
`session` in the older versions. The reconciler reads it: the database
first, because it is there without a server running, and OpenCode's own
API (`opencode api GET /session`) second, for when the database cannot be
read.

The database keeps every session OpenCode ever ran — hundreds of them —
so the reader only brings back the ones that were touched in the last few
minutes. The pool shows now, not a museum.

A session that is older than that is not taken away by the reader: the
reader only knows what it can see, and a session that is quiet is not
gone. The **sweeper** ends it, exactly as it ends a quiet Claude Code
session: the character climbs out of the water when the session goes
idle, and it leaves the pool when nobody has said anything for a while.
