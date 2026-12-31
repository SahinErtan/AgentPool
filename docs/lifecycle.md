# The lifecycle of an agent

An agent is a row in the registry. The registry owns the truth; the scene
only decides where the agent belongs.

```
                 SessionStart                UserPromptSubmit
                      │                            │
                      ▼                            ▼
   ┌──────────▶   SPAWNED  ────────────────▶   WORKING
   │              (idle, on a lounger)          (swimming)
   │                   │                            │
   │              SessionEnd                       │ Stop
   │                   │                            ▼
   └──────────────── LEAVING  ◀───────────────  FINISHED
              (walks out through the gate)   (climbs out, takes a lounger)
```

## The states

| State | Meaning | What the character does |
|---|---|---|
| `IDLE` | The agent exists but does not work. | It lies on a lounger, or waits at the pool edge when every lounger is taken. |
| `WORKING` | The agent is doing something. | It swims in its lane. |
| `FINISHED` | The work is done. | It climbs out of the water and takes a lounger. |
| `LEAVING` | The session is closed. | It walks out through the gate, and the backend drops it. |
| `REMOVED` | The agent is gone. | The character is removed from the scene. |

## The events

The normaliser turns a hook payload into one or more events:

- `spawned` — the agent exists.
- `spawn_hint` — a description arrived before the agent id.
- `spawn_bind` — the agent id arrived; the description is joined in.
- `started` — the agent starts working.
- `finished` — the agent is done.
- `removed` — the agent leaves.
- `note` — something happened that is only worth a line in the feed.
- `facts` — a title, a model or a token count. It is written on an agent that
  is in the pool and is no sign of life: it brings nobody in, wakes nobody up
  and moves no clock.
- `alive` — the opposite: the agent still works, and there is nothing else to
  say. It moves the clock of the sweeper and leaves no line in the history. An
  agent that is not in the pool any more is started by it.

The registry applies them in order and returns the agents that changed. Those
are the ones that are sent to the browser.

## The exit grace

A session that ends does not remove its agent right away: it becomes `LEAVING`
and gets a deadline. The character walks out through the gate and, when it
arrives, the browser sends `agent_exited` back. Only then is the agent
dropped.

The grace period covers the case where the browser is closed: the sweeper
removes the agent when the deadline passes.

A prompt that arrives while the character is on its way turns it back: the
session works again, and the deadline is gone. The end of an agent that is not
in the pool is ignored — nobody walks in only to walk out.

## The sweeper

Every ten seconds the registry checks the agents that have not been heard from
for a while:

- an idle agent is dropped after `idle_ttl_s` (90 s by default);
- a session is dropped after `session_ttl_s` (900 s by default).

Both are configurable with `AGENTPOOL_IDLE_TTL_S` and
`AGENTPOOL_SESSION_TTL_S`.

A quiet subagent of Claude Code is left to the reconciler, because its file
says whether it is still going. A quiet subagent of any other tool is dropped
like a session.

## The end of an OpenCode session

Claude Code says when a session is closed, and the character walks out
through the gate. OpenCode does not: its sessions stay on disk and can be
resumed later, and the process that ran them may be long gone.

So the end that counts is the end of the **turn**. OpenCode says it in one of
three ways — `session.execution.succeeded`, `.failed`, `.interrupted` — and
each of them finishes the agent, as `Stop` does for Claude Code: the character
climbs out and leaves after the grace period. The next prompt brings it back.

Three nets are under it, for the end that is not heard:

1. **The database.** Every thirty seconds the reader compares the rows with the
   pool. An agent whose row says that its turn is over is finished. It waits
   until the bus has been silent about the agent for half a minute, or until
   the end in the row is newer than the last thing that was heard: a turn that
   has just begun still has the end of the last one in its row.
2. **The sweeper**, for an agent without a row.
3. **A limit on "busy".** A server that is killed in the middle of a turn never
   writes the end of it. A busy row is believed for fifteen minutes, as long
   as the sweeper waits, so what the sweeper took out does not come back.

The reader brings in only the sessions that work. A quiet one has climbed out
already. And an agent that has no row at all is left alone: it may come from a
server with a database of its own, in a container for instance.

## The background jobs of OpenCode

A command that is started in the background outlives the turn that started it:
the session climbs out, and the job swims on as a `workflow` agent with the
session as its parent. When the job ends, OpenCode wakes the session up, and
the session comes back by itself.

A job says nothing between its beginning and its end, and an end may never
come. So the plugin, which lives in the server that runs the job, sends `alive`
every half minute. When the server is killed the signal stops, the sweeper
takes the job for stalled after `idle_ttl_s`, and the next round of the
reconciler finishes it. The database is not asked: after a crash its row says
"running" for ever.

The signal does not start the backend. A pool that was stopped on purpose
stays stopped, even while a job runs.

## The reconciler

When the backend starts, it reads `~/.claude` and rebuilds the agents that are
still alive: the live sessions from `~/.claude/sessions/*.json` and the
subagents that have not finished yet. An agent that the reconciler finds is
replayed into the scene, so it gets the same lane and the same lounger it
would have had.

There may be more than one such folder: `CLAUDE_CONFIG_DIR` gives a session one
of its own, for a second account for instance. Every hook carries the path of
its transcript, so the backend learns a folder from the first hook that comes
from it, and remembers it in `claude-homes.json` in its state folder. An agent
is only gone when **none** of the folders knows it.

Every thirty seconds it reads the disk again. That is the safety net for the
hooks that never arrived — the server was down, the request timed out, the
plugin was not installed yet.

Two rules keep it harmless:

- **The merge never goes backwards.** The disk is only allowed to correct an
  agent when the file is newer than the last event the hooks delivered. A
  session that the hooks say is working is not put back to idle because a
  file says so.
- **A known agent keeps its place.** The reconciler only *places* an agent the
  scene has never seen. The ones it knows keep their lane or their lounger,
  they just hear about a state that changed.

A missed `SubagentStop` is the case this exists for: the file says the
subagent is done, the pool says it is still swimming, and thirty seconds
later the character climbs out.
