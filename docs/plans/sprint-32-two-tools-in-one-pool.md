# Sprint 32 — Two tools in one pool (Claude Code and OpenCode)

Read `README.md` in this folder first: the ground rules, the commands and
the checks apply here. This sprint is backend, plugin and frontend.

## Why

The pool shows one family of agents: Claude Code's. The bridge is
**scene-agnostic** — it knows nothing about lanes, loungers or gates, and
`tests/test_bridge_is_scene_agnostic.py` enforces that — but it is **not
source-agnostic**. Four places name Claude Code:

| Place | What it assumes |
|---|---|
| `backend/agentpool/bridge/normalizer.py` | the hook vocabulary: `hook_event_name`, `session_id`, `tool_name`, `tool_use_id`, `tool_input` |
| `backend/agentpool/bridge/sources.py`, `transcript.py`, `usage.py` | the disk layout of `~/.claude`: `sessions/*.json`, `projects/*/*/subagents/agent-*.meta.json`, `*.jsonl` |
| `plugin/agentpool/hooks/hooks.json` | the Claude Code plugin format, where a hook posts JSON over HTTP |
| `frontend/src/scene/model.ts` | the Claude model names: `claude-opus-5-5` |

The person who watches the pool runs **Claude Code in some projects and
OpenCode in others**, and sometimes both at the same time, in different
sessions. Today an OpenCode session is invisible to the pool.

The work is not "add OpenCode" as a second set of hooks bolted onto the
side. It is to make the bridge take a **source** the way it already takes a
**scene**: one shared model of agents and events, two sources that fill it.

## What OpenCode gives us

Measured on this machine (OpenCode v2.4.6, plugin SDK
`@opencode-ai/plugin` 1.18.10). The mapping is not a guess — every row is a
real event or a real column.

| What the pool needs | Claude Code | OpenCode |
|---|---|---|
| a session appears | `SessionStart` hook | `session.created` / `session.updated` event (`info`: id, title, directory, agent, model) |
| the person asked something | `UserPromptSubmit` hook | plugin hook `chat.message` (sessionID, agent, model, message parts) |
| a tool starts | `PreToolUse` hook | plugin hook `tool.execute.before` (tool, sessionID, callID, args) |
| a tool ends | `PostToolUse` hook | plugin hook `tool.execute.after` (+ title, output, metadata) |
| a subagent appears | `SubagentStart` hook + the Agent tool's result | a **child session** with `parentID`, spawned by the `subagent` tool |
| a subagent ends | `SubagentStop` hook | the child session going idle |
| the turn ends | `Stop` hook | `session.idle` event |
| the session is closed | `SessionEnd` hook | **nothing** — an OpenCode session outlives its process |
| the agent needs the person | `Notification`, `PermissionRequest` | `permission.asked`, `question.asked` events |
| the model | the hook payload, the transcript | `info.model` = `{id, providerID, variant}` |
| the reasoning effort | `effort: {level}` | `info.model.variant` (`"medium"`, `"high"`) |
| the tokens | the transcript's usage | `info.tokens` = `{input, output, reasoning, cache:{read, write}}` |
| what the agent is doing | `summarize_tool()` | the same, with OpenCode's tool names |
| the subagent's kind | `agent_type` | `info.agent` (`"build"`, `"plan"`, a custom agent's name) |
| the state after a restart | `~/.claude/sessions/*.json`, `*.meta.json`, `claude agents --json` | `~/.local/share/opencode/opencode.db`, table `session_v2` |

OpenCode is in some ways **richer** than the Claude Code hooks: the model,
the variant, the agent name, the whole token breakdown and the session
hierarchy (`parentID`) all arrive in one `session.updated` payload.

### The two places OpenCode has less

1. **No session end.** An OpenCode session stays on disk and can be resumed
   later; `session.deleted` only happens when a person deletes it. There is
   no "the process exited" event.
2. **No background-task list.** Claude Code's `Stop` payload carries
   `background_tasks`; OpenCode has no equivalent. Its subagents are child
   sessions, and that is where they come from.

## Decisions taken with the user (2026-12-10)

1. **The sweeper ends an OpenCode session.** `session.idle` puts the
   character on a lounger; the sweeper's existing idle TTL (90 s) takes it
   away, and the next prompt brings it back (`started` upserts an agent that
   is not there any more). This is exactly what already happens to a Claude
   Code session, so no new lifecycle is invented.
2. **The reconciler reads the database first, the API second.**
   `opencode.db` is the counterpart of reading `~/.claude`; the HTTP API is
   the counterpart of `claude agents --json` and is the fallback when the
   database cannot be read (a new schema, a missing file).
3. **The pool does not change its look.** The characters stay as they are;
   the inspector gains a badge that says which tool the agent runs on.
4. **Full parity, plus the variant.** Everything Claude Code shows for an
   agent, OpenCode shows too — and OpenCode's `variant` is mapped onto the
   same `effort` field, so the inspector reads "medium" in both tools.

## The shape

```
Claude Code ──hook──▶ /hooks/<Event> ──▶ normalizer ─┐
                                                       ├─▶ AgentEvent ──▶ registry ──▶ WS ──▶ browser
OpenCode   ──plugin─▶ /ingest/opencode ─▶ opencode.py ─┘
                              ▲
                              └── the reconciler: opencode.db, then the API
```

The model in `bridge/events.py` **does not change**. The scene does not
change. Only the two ends move: what arrives, and how it is read from the
disk.

The ids are namespaced, so a Claude Code session and an OpenCode session
never meet in the registry:

| | Claude Code | OpenCode |
|---|---|---|
| session | `session:<id>` | `oc:session:<id>` |
| subagent | `sub:<id>` | `oc:sub:<id>` |

Claude Code's ids stay as they are. Nothing that works today changes.

## Steps

### Step 1 — The source layer

**New file `backend/agentpool/bridge/adapters.py`.** A small protocol and
the two implementations:

```python
class SourceAdapter(Protocol):
    name: str                                   # "claude-code" | "opencode"

    def session_agent_id(self, session_id: str) -> str: ...
    def sub_agent_id(self, agent_id: str) -> str: ...
    def normalize(self, payload: dict) -> list[BridgeEvent]: ...
    def reconcile(self, registry, now) -> list[AgentState]: ...
```

A registry `ADAPTERS: dict[str, SourceAdapter]` keyed by the source name.

**`normalizer.py` stays where it is** and becomes the Claude Code
adapter's normalizer — it is the code that works, and moving it would
break the "lift the whole `bridge/` folder" promise in `docs/porting.md`.
The adapter wraps it rather than replaces it.

**`bridge/events.py`**: `AgentEvent` and `SessionEvent` gain one field,
`harness: str = "claude-code"`. It is a fact about the agent like the model
or the folder, and it rides along with every event the same way.

**`bridge/registry.py`**: `AgentState` gains `harness`, and the registry
keeps the source of the event that created the agent. A later event from
another source does not overwrite it — an agent belongs to the tool it was
born from.

### Step 2 — The OpenCode normalizer

**New file `backend/agentpool/bridge/opencode.py`.** It is a **pure
function**, like `normalizer.py`: a payload in, events out, no I/O.

The payload the plugin sends:

```json
{
  "hook": "event" | "chat.message" | "tool.execute.before" | "tool.execute.after",
  "event": { "type": "session.updated", "properties": { "...": "..." } },
  "session": { "id": "ses_x", "directory": "/home/...", "title": "...",
               "agent": "build", "model": { "id": "...", "providerID": "...", "variant": "medium" } },
  "args": { "...": "..." }, "title": "...", "output": "..."
}
```

The mapping:

| Payload | Event |
|---|---|
| `session.created` | `spawned` — a session, or a subagent when `info.parentID` is there |
| `session.updated` | `spawned` (an update of the facts: title, agent, model, directory) |
| `session.idle` | `finished` |
| `session.deleted` | `removed` |
| `session.error` | `note` with the error |
| `permission.asked`, `question.asked` | a session event of the type `permission` |
| `message.updated` | `note` with the tokens of the turn |
| `chat.message` | `started` — the session works, and the prompt is the text of the message |
| `tool.execute.before` | `note` — the session is busy with a tool, and the activity is the summary |
| `tool.execute.after` | `note` — the tool is done |

The **effort** comes from `model.variant`, and the **tokens** from
`info.tokens`:

- `tokens_in` = `input + cache.read` (the context that was sent);
- `tokens_out` = `output`;
- `tokens_total` = the session's running total.

The reasoning tokens are not added to the output: Claude Code's transcript
counts them apart, and the two numbers should mean the same thing in the
inspector.

**A second summary function.** `summarize_tool()` in `normalizer.py` knows
Claude Code's tool names (`Bash`, `Read`, `Edit`, `WebFetch`, …). OpenCode's
are different — `bash`, `read`, `write`, `edit`, `grep`, `glob`, `list`,
`patch`, `webfetch`, `todowrite`, `subagent` — and the *arguments* are
different too (`command` instead of `file_path` for `bash`). A
`summarize_opencode_tool()` sits next to the Claude one, with the same
output shape: one line, at most 60 characters.

### Step 3 — Ingest

**`backend/agentpool/api/ingest.py`**: a new endpoint `POST /ingest/opencode`.
It reads the source's adapter, calls `normalize()`, and applies the events
exactly as the Claude Code path does — the same dedupe by delivery id, the
same "always answer 200" rule. A hook that fails must not break the
session, and an OpenCode plugin that cannot reach the backend delivers
nothing.

**`/hooks/<Event>`** does not change. Claude Code keeps its path.

### Step 4 — The OpenCode plugin

**New folder `plugin/opencode/`.** One file, `agentpool.ts`, an OpenCode
plugin (the `Hooks` interface of `@opencode-ai/plugin`):

- `event` — forwards every event whose type the pool cares about;
- `chat.message` — forwards the prompt and the model;
- `tool.execute.before` / `tool.execute.after` — forwards the tool calls.

The plugin **forwards, it does not interpret**. It keeps a small map of
`sessionID → {directory, title, agent, model}` from the session events and
sends it with every payload, so the backend does not have to ask for it.
That is the whole plugin: no pool vocabulary, no scene, no decisions.

**`make plugin-opencode`** copies it to `~/.config/opencode/plugins/agentpool.ts`
— together with the script that starts the backend — and prints how to
undo it. It stays separate from `make plugin`, for the same reason the
Claude Code plugin is separate from `make install`: writing to a global
configuration is a deliberate step.

OpenCode discovers the direct `.ts` and `.js` files of every
`.opencode/plugins/` directory it finds, and the global one lives beside
the global config: `~/.config/opencode/plugins/`. A change under a watched
config directory reloads on its own; a new file needs
`opencode service restart`.

### The pool comes up by itself

The Claude Code plugin starts the backend on `SessionStart`. The OpenCode
plugin does the same before it sends anything: it asks the backend
whether it answers, and if it does not, it starts it with the same
script — told to only start and not to deliver a hook, because the
OpenCode plugin has no Claude Code payload to hand over.

A backend that will not come up is not started again for every event.

### Step 5 — The reconciler

**`backend/agentpool/bridge/opencode.py`** grows a reader, next to
`sources.py`:

1. **The database** — `~/.local/share/opencode/opencode.db`. The table is
   `session_v2` in OpenCode v2 and `session` in v1; the reader tries v2 and
   falls back to v1, and if neither is there it says so instead of
   pretending there are no sessions. The columns it needs are `id`,
   `parent_id`, `directory`, `title`, `agent`, `model`, `tokens_input`,
   `tokens_output`, `time_created`, `time_updated`, `time_idle`,
   `time_busy`. The `model` column is a JSON string
   (`{"id": "...", "providerID": "...", "variant": "..."}`), and the
   timestamps are **milliseconds**, like Claude Code's.
2. **The API** — `opencode api GET /session`, run as a subprocess, the
   same way `read_agents_cli()` runs `claude agents --json`. It is the
   fallback when the database cannot be read.

`reconcile.py` gains an OpenCode branch that merges into the registry with
the same rule as Claude Code's: the disk never undoes what a hook already
knows.

### Step 6 — The frontend

- **`frontend/src/scene/model.ts`**: `prettyModel()` learns the
  `provider/model` form (`anthropic/claude-sonnet-4-5`). The provider is
  not part of the name — the name is the part after the slash — and the
  full string stays in the row's title.
- **`frontend/src/net/types.ts`**: `AgentView` gains `source?: string`.
- **`frontend/src/ui/Inspector.tsx`**: a badge that says **Claude Code** or
  **OpenCode**, next to the model row.
- **`frontend/src/scene/names.ts` (line 73)** and
  **`frontend/src/ui/agentTree.ts` (line 94)**: both match a session by the
  prefix `session:`. With `oc:session:` that match fails and an OpenCode
  subagent would take its parent's colour by the wrong rule. Both become
  prefix-agnostic — the role comes from `kind`, and the id is matched with
  a pattern that knows both namespaces.
- The family colour and the character itself do **not** change: a character
  is a pure function of its agent id, and the id already contains the
  source, so the two tools' characters do not look alike by accident.

### Step 7 — The documents and the tests

- **`docs/hook-events.md`**: the events of Claude Code, the events of
  OpenCode, and what each one becomes.
- **`docs/porting.md`**: the bridge now has a source layer; the folder to
  lift is still the same one.
- **`docs/architecture.md`**: the source layer and the namespaces.
- **`docs/lifecycle.md`**: what ends an OpenCode session (the sweeper).
- **`tests/test_opencode_bridge.py`**: the normalizer against real payloads
  — one per event in the table above.
- **`tests/test_bridge_is_scene_agnostic.py`**: still passes. The bridge may
  name Claude Code and OpenCode; it may not name the pool.
- A test that the two sources do not collide: a Claude Code session and an
  OpenCode session with the same id are two agents.

## Checks

```sh
make test                 # the backend and the frontend suites
make test-backend
cd frontend && npx tsc -b
```

Then, with the backend running and the OpenCode plugin installed:

```sh
opencode run "hello"      # an OpenCode session appears in the pool
```

The pool shows an OpenCode character that swims while the model works and
climbs out when it is done, and the inspector says **OpenCode**.

## Review and verification

The sprint is done when every one of these holds. The list is the gate
before the commit, not a wish list.

### 1. The suites

| Check | How | Result |
|---|---|---|
| The backend suite passes | `make test-backend` | 241 passed |
| The frontend suite passes | `make test-frontend` | 490 passed |
| The types are right | `cd frontend && npx tsc -b` | no errors |
| The bridge is still scene-agnostic | `tests/test_bridge_is_scene_agnostic.py` | passes |

### 2. The new behaviour is covered by a test

| What | Where |
|---|---|
| Every OpenCode event becomes the right event | `tests/test_opencode_bridge.py` |
| A child session is a subagent of its parent | `tests/test_opencode_bridge.py` |
| The model carries its provider, the variant is the effort | `tests/test_opencode_bridge.py` |
| The tokens are the pool's three numbers | `tests/test_opencode_bridge.py` |
| A delivery reaches the pool through the endpoint | `tests/test_opencode_bridge.py` |
| A retried delivery is applied once | `tests/test_opencode_bridge.py` |
| An unknown source delivers nothing | `tests/test_opencode_bridge.py` |
| A broken delivery never breaks the source | `tests/test_opencode_bridge.py` |
| The Claude Code path still works | `tests/test_opencode_bridge.py` |
| The two tools do not meet in the registry | `tests/test_opencode_bridge.py` |
| One tool never takes the agents of the other away | `tests/test_opencode_bridge.py` |
| The database reader finds the live sessions | `tests/test_opencode_bridge.py` |
| A database that cannot be read takes nothing away | `tests/test_opencode_bridge.py` |
| A quiet OpenCode session is ended by the sweeper | `tests/test_opencode_bridge.py` |
| The journal keeps the tool of an agent | `tests/test_opencode_bridge.py` |
| The other tool's reader leaves a replayed agent alone | `tests/test_opencode_bridge.py` |
| A session that ended is not announced as working | `tests/test_opencode_bridge.py` |
| A busy session is live even when its row is old | `tests/test_opencode_bridge.py` |
| A second spawn does not move the character | `tests/test_scene_truth.py` |
| A swimmer keeps its lane when its session is told about again | `tests/test_scene_truth.py` |
| The last part is the name of the model in every convention | `frontend/test/harness.test.ts` |
| The plugin sends what the backend expects | `frontend/test/opencodePlugin.test.ts` |
| The pool is asked whether it is running before the first event | `frontend/test/opencodePlugin.test.ts` |
| A broken event never breaks the session | `frontend/test/opencodePlugin.test.ts` |
| The plugin stops hearing when it is unloaded | `frontend/test/opencodePlugin.test.ts` |
| The plugin has the name OpenCode shows | `frontend/test/opencodePlugin.test.ts` |
| The script that starts the backend delivers the hook — or nothing | `tests/test_ensure_server.py` |
| The script never breaks the session | `tests/test_ensure_server.py` |
| The model of a provider is named without the provider | `frontend/test/harness.test.ts` |
| A subagent of OpenCode takes the colour of its session | `frontend/test/harness.test.ts` |

### 3. The controls

- **The read-only observer.** A UI change is watched by an agent that may
  not edit a file and may not touch git. It reports what it *saw*
  separately from what it *inferred*.
- **The live run.** With the plugin installed (`make plugin-opencode`) and
  the backend running, an `opencode run` puts an OpenCode character in
  the pool, and the inspector says **OpenCode**.
- **The other tool keeps working.** A Claude Code session is in the pool
  at the same time, and the two do not interfere.

### 4. What is not covered

The plugin is tested by feeding it the events it will see, not by running
it inside a real OpenCode. The two halves — the plugin that sends and the
backend that reads — are tested against the same payload shape, but the
join between them is only proven by a live run.

## Deviations

Filled in as the sprint goes. When the code and this plan disagree, the
code wins and the difference is written here.

1. **The field is called `harness`, not `source`.** `AgentEvent.source`
   was already taken: it says where the event came from (`hook`,
   `reconcile`, `transcript`). The tool an agent runs on is a fact about
   the agent, so it got a name of its own.
2. **The plugin lives in `plugins/`, not `plugin/`.** OpenCode discovers
   the direct `.ts` and `.js` files of every `.opencode/plugins/`
   directory; the global one is `~/.config/opencode/plugins/`.
3. **The payload carries the parent of the parent.** A subagent of a
   subagent has a parent that is a subagent itself, and the pool has to
   name it the right way. The plugin sends `parentParentID` and the
   backend decides — the rule lives in one place.
4. **The reconciler reads the database, not the API, first.** The API
   fallback is written defensively: the exact shape of its answer was
   not measured on this machine, so every field is read by name and a
   missing one is simply missing.
5. **The frontend test runner was broken.** `node --test <dir>` does not
   work on Node 24: it tries to load the directory as a module. The
   runner now names the files one by one, which every version of Node
   understands.
6. **The live run is missing.** The sandbox refused to install the plugin
   into the global OpenCode configuration and refused to run OpenCode
   with the plugin. The check needs the user's hand.
7. **The sweeper ends an OpenCode session, not the reader.** The reader
   of OpenCode brings back what it can see and takes nothing away: a
   session that is quiet is not gone, and OpenCode has no event that says
   it is. The reconciler of Claude Code keeps its own rule — the folder
   of Claude Code lists the sessions that are running — and the two
   readers never touch each other's agents.
8. **The scene had to learn that a second spawn is not a new arrival.**
   OpenCode says something about a session again and again — every time
   the title, the agent or the model changes — and the scene put the
   character in its place a second time. The swimmer left its lane and
   walked back to the gate to dive in again. The scene now leaves a
   character it already knows where it is.
9. **A session that is told about again is not a new state.** The same
   `session.updated` event also pushed a working session back onto its
   lounger: the character climbed out of the water in the middle of its
   work. It is now a **note** — the facts (the title, the agent, the
   model, the tokens) are written down, and the state of the session is
   left alone. Only `chat.message`, `session.status` and `session.idle`
   move an OpenCode session from one state to another.
10. **The journal had to learn the harness.** The field was written to
    the journal and dropped on the way back, so an OpenCode agent came
    back from the boot as an agent of Claude Code — and the reader of
    Claude Code took it away at once. The observer found this; a test
    now writes an OpenCode event, replays it and checks the harness.
11. **A busy moment is not a flag.** OpenCode writes the moment a
    session became busy and the moment it went idle, and every session
    that ever ran has both of them. The reader announced all of them as
    working. A session is working when the idle moment came *after* the
    busy one — and a working session is alive wherever it is, because a
    long build does not write to the database.
12. **The name of a model is its last part.** "provider/id" is dropped
    down to the last part, because that is the name of the model in
    every convention there is: "openrouter/anthropic/claude-opus-4-5" and
    "meta-llama/Llama-3-8B" both end in the model itself.
13. **The plugin is written for the shape of OpenCode v2.** The first
    version exported a function, as the V1 plugin SDK does, and OpenCode
    refused to load it: *"Plugin must export a default definition with an
    id and an effect or setup function."* A v2 plugin is an object with
    an `id` and a `setup`, and it hears the bus with
    `ctx.event.subscribe(...)`, the tools with `ctx.tool.hook(...)` and
    the prompt with `ctx.session.hook("prompt", ...)`. The package
    `@opencode/plugin` is provided by OpenCode itself and `Plugin.define`
    only adds types, so the object is written out and the plugin file
    stays bundleable — and therefore testable.
14. **The events the plugin listens to are the ones the server knows.**
    The names were read out of the server binary: `question.asked` is
    not one of them in this version, and a name the server does not know
    is ignored with a warning.
15. **The live run was made at last, against OpenCode 2.7.0, and most of what
    came over the bus had never arrived.** (2026-12-31; it corrects 7, 9, 11
    and 14.) The payload of an event is in `data` and not in `properties`, so
    the plugin found no session id and dropped every event: in a week of
    journal there was not one end of a turn. `session.idle` and
    `session.status` are known to the server and never sent; the end of a turn
    is `session.execution.succeeded`, `.failed` or `.interrupted`. The tests
    were green because their events were made up. They are captured now.
16. **A subagent was drawn twice.** Its tool calls did not say whose child it
    was, so it was a session to the plugin and a subagent to the database. The
    plugin asks `ctx.session.get` now.
17. **The reader ends a turn that ended unheard**, and brings in only the
    sessions that work. See `docs/lifecycle.md`.
18. **The background jobs are shown**, from `experimental.job.updated`, and the
    plugin sends a sign of life for each of them. See `docs/lifecycle.md`.
19. **The `/agentpool` command goes with `make plugin-opencode`.** OpenCode
    reads the same command files, from `~/.config/opencode/commands/`.
20. **A start of the backend no longer reads everything.** The journal is read
    from its end (`docs/next.md`, 39) and the transcripts line by line. A
    session that has to start the pool waits for it: that was about 15
    seconds on the live machine, and is about 3 now.
21. **The queues of the kiosk and the shower move on.** Not part of this
    sprint, found while watching the live pool: only the bodies on a lounger
    were asked, and one that queues has left its lounger. It stood at the
    kiosk until its agent had work again.
22. **A background session without a process is not in the pool.** `claude
    agents --json` goes on listing one that stopped with an open question.
    Only the ones with a `pid` are running.
