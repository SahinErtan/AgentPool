"""The OpenCode side of the bridge, tested over what OpenCode really sends.

The events below were captured from a running OpenCode 2.7.0: a plugin that
wrote down everything on the bus, while a turn ran, failed, was interrupted,
asked for permission, asked a question and started a subagent. Only the ids
and the texts were changed. When OpenCode changes its events, capture them
again — a shape that is made up here passes here and nowhere else.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from agentpool.bridge import opencode
from agentpool.bridge.events import AgentEvent, AgentKind, AgentStatus, SessionEvent
from agentpool.bridge.registry import AgentRegistry

# -- the payloads -----------------------------------------------------

SESSION = "ses_000000000001aaaaaaaaaaaaaa"
CHILD = "ses_000000000002bbbbbbbbbbbbbb"
FOLDER = "/home/user/work/Greenhouse"
MODEL = {"id": "muse-ember-1.1-free", "providerID": "opencode", "variant": "medium"}

#: What the plugin knows about the session, and sends with every delivery.
SESSION_FACTS = {
    "id": SESSION,
    "directory": FOLDER,
    "title": "Işık ölçümlerini düzenle",
    "agent": "greenhouse-manager",
    "model": MODEL,
}

CHILD_FACTS = {
    "id": CHILD,
    "directory": FOLDER,
    "title": "Sera raporu üret",
    "agent": "greenhouse-researcher",
    "parentID": SESSION,
}


def bus(kind: str, data: dict, session: dict = SESSION_FACTS) -> dict:
    """The delivery the plugin makes of one event of the bus."""
    return {
        "hook": "event",
        "delivery_id": f"event:evt_{kind}",
        "event": {"id": f"evt_{kind}", "type": kind, "data": data},
        "session": session,
    }


TOKENS = {
    "input": 1000,
    "output": 200,
    "reasoning": 50,
    "cache": {"read": 300, "write": 100},
}

SESSION_CREATED = bus(
    "session.created",
    {
        "sessionID": SESSION,
        "projectID": "prj_1",
        "location": {"directory": FOLDER},
        "subpath": "",
        "slug": "neon-nebula",
        "model": MODEL,
        "version": "2.7.0",
    },
)

CHILD_CREATED = bus(
    "session.created",
    {
        "sessionID": CHILD,
        "projectID": "prj_1",
        "location": {"directory": FOLDER},
        "subpath": "",
        "parentID": SESSION,
        "slug": "swift-cactus",
        "title": "Sera raporu üret",
        "agent": "greenhouse-researcher",
        "version": "2.7.0",
    },
    session={"id": CHILD},
)

TURN_STARTED = bus("session.execution.started", {"sessionID": SESSION})
TURN_SUCCEEDED = bus("session.execution.succeeded", {"sessionID": SESSION})
TURN_FAILED = bus(
    "session.execution.failed",
    {
        "sessionID": SESSION,
        "error": {"type": "provider.no-route", "message": "Model unavailable: fake/nope"},
    },
)
TURN_INTERRUPTED = bus(
    "session.execution.interrupted", {"sessionID": SESSION, "reason": "user"}
)
SESSION_RENAMED = bus("session.renamed", {"sessionID": SESSION, "title": "Yeni başlık"})
SESSION_DELETED = bus("session.deleted", {"sessionID": SESSION})

STEP_STARTED = bus(
    "session.step.started",
    {
        "sessionID": SESSION,
        "assistantMessageID": "msg_1",
        "agent": "build",
        "model": {"id": "other-model", "providerID": "opencode"},
        "started": 1798726120769,
    },
)
STEP_ENDED = bus(
    "session.step.ended",
    {
        "sessionID": SESSION,
        "assistantMessageID": "msg_1",
        "finish": "stop",
        "rawFinish": "stop",
        "cost": 0,
        "tokens": TOKENS,
    },
)
USAGE_UPDATED = bus(
    "session.usage.updated", {"sessionID": SESSION, "cost": 0, "tokens": TOKENS}
)

PERMISSION_ASKED = bus(
    "permission.asked",
    {
        "id": "per_1",
        "sessionID": SESSION,
        "action": "shell",
        "resources": ["npm test", "echo hi"],
        "save": ["npm *", "echo *"],
        "source": {"type": "tool", "messageID": "msg_1", "id": "call_1"},
    },
)
PERMISSION_REPLIED = bus(
    "permission.replied", {"sessionID": SESSION, "requestID": "per_1", "reply": "once"}
)

#: A question. It is the one event that names its session inside the form.
FORM_CREATED = bus(
    "form.created",
    {
        "form": {
            "id": "frm_1",
            "sessionID": SESSION,
            "title": "Questions",
            "metadata": {"kind": "question", "tool": {"messageID": "msg_1", "id": "call_2"}},
            "fields": [
                {
                    "key": "q0",
                    "title": "Pick",
                    "description": "Which one?",
                    "type": "string",
                    "options": [{"value": "A", "label": "A", "description": "a"}],
                    "custom": True,
                }
            ],
        }
    },
)

PROMPT = {
    "hook": "chat.message",
    "delivery_id": "chat.message:msg_2",
    "session_id": SESSION,
    "session": SESSION_FACTS,
    "message_id": "msg_2",
    "prompt": "Şimdi OpenCode desteğini ekle",
}

TOOL_BEFORE = {
    "hook": "tool.execute.before",
    "delivery_id": "tool.execute.before:call_1",
    "session_id": SESSION,
    "session": SESSION_FACTS,
    "tool": "shell",
    "callID": "call_1",
    "args": {"command": "npm test\nnpm run build"},
}

TOOL_AFTER = {
    "hook": "tool.execute.after",
    "delivery_id": "tool.execute.after:call_1",
    "session_id": SESSION,
    "session": SESSION_FACTS,
    "tool": "shell",
    "callID": "call_1",
    "status": "completed",
}

JOB = {
    "kind": "shell",
    "id": "sh_2cc8fb6b8001tHEjamcOK4Zdph",
    "sessionID": SESSION,
    "status": "running",
    "title": "npm run build",
    "time": {"started": 1798728300332},
    "shellID": "sh_2cc8fb6b8001tHEjamcOK4Zdph",
    "command": "npm run build",
}


def job_update(session: dict = SESSION_FACTS, **changes) -> dict:
    """A background job, as the bus tells about it."""
    return bus("experimental.job.updated", {"info": {**JOB, **changes}}, session)


JOB_ALIVE = {
    "hook": "job.alive",
    "delivery_id": "job.alive:1:1798728330332",
    "job": JOB,
    "session": SESSION_FACTS,
}

JOB_AGENT = f"oc:job:{JOB['id']}"

AGENT = f"oc:session:{SESSION}"


def one(payload) -> object:
    """The only event a payload produces."""
    events = opencode.normalize(payload)
    assert len(events) == 1, f"expected one event, got {len(events)}"
    return events[0]


def pool_after(*payloads) -> AgentRegistry:
    """The registry after these deliveries."""
    registry = AgentRegistry()
    for payload in payloads:
        for event in opencode.normalize(payload):
            if isinstance(event, AgentEvent):
                registry.apply(event)
    return registry


# -- the normaliser ---------------------------------------------------


def test_a_session_that_appears_gets_an_opencode_id() -> None:
    """The ids of the two tools must never meet."""
    event = one(SESSION_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.agent_id == AGENT
    assert event.kind is AgentKind.SESSION
    assert event.status is AgentStatus.IDLE
    assert event.harness == "opencode"


def test_a_child_session_is_a_subagent_of_its_parent() -> None:
    """The event itself names the parent: the plugin need not know it yet."""
    event = one(CHILD_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.agent_id == f"oc:sub:{CHILD}"
    assert event.kind is AgentKind.SUBAGENT
    assert event.parent_id == AGENT
    assert event.subagent_type == "greenhouse-researcher"
    assert event.description == "Sera raporu üret"


def test_a_subagent_is_one_agent_whatever_is_said_about_it() -> None:
    """Measured on the live pool: 34 subagents were drawn twice, once as a
    subagent and once as a session without a name, because the deliveries of
    their tools did not say whose children they were."""
    tool = {**TOOL_BEFORE, "session_id": CHILD, "session": CHILD_FACTS}
    turn = {"sessionID": CHILD}
    registry = pool_after(
        CHILD_CREATED,
        bus("session.execution.started", turn, CHILD_FACTS),
        tool,
        bus("session.execution.succeeded", turn, CHILD_FACTS),
    )
    assert [state.id for state in registry.snapshot()] == [f"oc:sub:{CHILD}"]
    assert registry.get(f"oc:sub:{CHILD}").status is AgentStatus.FINISHED


def test_the_model_carries_its_provider_and_the_variant_is_the_effort() -> None:
    """OpenCode has no effort field; its variant is the same idea."""
    event = one(SESSION_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.model == "opencode/muse-ember-1.1-free"
    assert event.effort == "medium"


def test_the_folder_of_the_session_is_the_project() -> None:
    event = one({**SESSION_CREATED, "session": {"id": SESSION}})
    assert isinstance(event, AgentEvent)
    assert event.cwd == FOLDER


def test_a_prompt_starts_the_session() -> None:
    """The person asked something: the session works."""
    event = one(PROMPT)
    assert isinstance(event, AgentEvent)
    assert event.type == "started"
    assert event.status is AgentStatus.WORKING
    assert event.prompt == "Şimdi OpenCode desteğini ekle"


def test_a_tool_that_starts_says_what_it_does() -> None:
    """The tool has the name the shared model knows it by."""
    event = one(TOOL_BEFORE)
    assert isinstance(event, AgentEvent)
    assert event.type == "note"
    assert event.tool_name == "Bash"
    assert event.activity == "Bash: npm test"


def test_a_tool_that_ends_keeps_its_name() -> None:
    event = one(TOOL_AFTER)
    assert isinstance(event, AgentEvent)
    assert event.tool_name == "Bash"
    assert event.detail == "completed"


def test_a_tool_nobody_knows_keeps_its_own_name() -> None:
    event = one({**TOOL_BEFORE, "tool": "clickup_search"})
    assert isinstance(event, AgentEvent)
    assert event.tool_name == "clickup_search"


def test_a_tool_call_never_renames_the_session() -> None:
    """The name of the agent of OpenCode is not the name of the session."""
    event = one(TOOL_BEFORE)
    assert isinstance(event, AgentEvent)
    assert event.label == SESSION_FACTS["title"]


@pytest.mark.parametrize(
    "ending,detail",
    [
        (TURN_SUCCEEDED, None),
        (TURN_FAILED, "Model unavailable: fake/nope"),
        (TURN_INTERRUPTED, "interrupted: user"),
    ],
)
def test_a_turn_that_ends_finishes_the_session(ending, detail) -> None:
    """However it ends: OpenCode has no other end than the end of a turn."""
    event = one(ending)
    assert isinstance(event, AgentEvent)
    assert event.type == "finished"
    assert event.detail == detail
    registry = pool_after(PROMPT, TURN_STARTED, TOOL_BEFORE, TOOL_AFTER, ending)
    assert registry.get(AGENT).status is AgentStatus.FINISHED


def test_the_next_prompt_brings_a_finished_session_back() -> None:
    registry = pool_after(PROMPT, TURN_STARTED, TURN_SUCCEEDED, PROMPT, TURN_STARTED)
    assert registry.get(AGENT).status is AgentStatus.WORKING


@pytest.mark.parametrize(
    "fact", [SESSION_RENAMED, STEP_STARTED, STEP_ENDED, USAGE_UPDATED]
)
def test_a_fact_is_not_a_sign_of_life(fact) -> None:
    """OpenCode writes the title of a session when it is ready, and that may
    be after the turn. It must not bring the session back, wake it up or
    make it look as if it had just moved."""
    assert pool_after(fact).snapshot() == []

    registry = pool_after(PROMPT, TURN_STARTED, TURN_SUCCEEDED)
    before = registry.get(AGENT).last_event_at
    for event in opencode.normalize(fact):
        registry.apply(event)
    assert registry.get(AGENT).status is AgentStatus.FINISHED
    assert registry.get(AGENT).last_event_at == before


def test_a_new_title_is_the_name_of_the_session() -> None:
    renamed = pool_after(PROMPT, SESSION_RENAMED)
    assert renamed.get(AGENT).label == "Yeni başlık"
    assert renamed.get(AGENT).status is AgentStatus.WORKING


def test_the_model_that_answers_is_the_model_of_the_session() -> None:
    """A session that runs on the default model has none in its record; the
    step is the only one who says which it is."""
    assert pool_after(PROMPT, STEP_STARTED).get(AGENT).model == "opencode/other-model"


def test_a_session_that_is_deleted_leaves() -> None:
    event = one(SESSION_DELETED)
    assert isinstance(event, AgentEvent)
    assert event.type == "removed"
    assert pool_after(PROMPT, SESSION_DELETED).get(AGENT).status is AgentStatus.LEAVING


def test_a_deleted_session_that_was_not_in_the_pool_does_not_come_in() -> None:
    """Cleaning up last week's sessions is not a parade."""
    assert pool_after(SESSION_DELETED).snapshot() == []


def test_a_permission_asked_is_a_session_event() -> None:
    """The agent needs the person: the pool raises its hand."""
    event = one(PERMISSION_ASKED)
    assert isinstance(event, SessionEvent)
    assert event.type == "permission"
    assert event.session_id == SESSION
    assert event.detail == "Bash: npm test"
    assert event.harness == "opencode"


def test_a_question_is_a_session_event_too() -> None:
    event = one(FORM_CREATED)
    assert isinstance(event, SessionEvent)
    assert event.type == "notification"
    assert event.session_id == SESSION
    assert event.detail == "Which one?"


def test_an_answer_lets_the_session_go_on() -> None:
    """The hand goes down when the agent is heard of again, and the tool that
    was allowed may run for minutes before it says anything."""
    event = one(PERMISSION_REPLIED)
    assert isinstance(event, AgentEvent)
    assert event.type == "note"
    assert event.status is AgentStatus.WORKING


def test_the_tokens_of_a_step_and_of_the_whole_session() -> None:
    """The step has the numbers of the last turn, the usage has the sum."""
    state = pool_after(PROMPT, STEP_ENDED).get(AGENT)
    # 1000 sent, 300 read from the cache, 100 written to it.
    assert state.tokens_in == 1400
    # 200 of answer and 50 of thinking.
    assert state.tokens_out == 250
    assert state.tokens_total is None

    state = pool_after(PROMPT, USAGE_UPDATED).get(AGENT)
    assert state.tokens_total == 1650
    assert state.tokens_in is None


def test_a_background_job_swims_while_its_session_is_done() -> None:
    """The turn ends at once, and the build goes on for ten minutes."""
    registry = pool_after(PROMPT, job_update(), TURN_SUCCEEDED)
    assert registry.get(AGENT).status is AgentStatus.FINISHED
    job = registry.payload(registry.get(JOB_AGENT))
    assert job["status"] == "working"
    assert job["kind"] == "workflow"
    assert job["name"] == "npm run build"
    assert job["activity"] == "Bash: npm run build"
    assert job["tool_name"] == "Bash"
    assert job["parent_id"] == AGENT
    assert job["project"] == "Greenhouse"
    assert job["harness"] == "opencode"


@pytest.mark.parametrize(
    "status,detail", [("completed", None), ("error", "error"), ("cancelled", "cancelled")]
)
def test_a_background_job_ends(status, detail) -> None:
    state = pool_after(job_update(), job_update(status=status)).get(JOB_AGENT)
    assert state.status is AgentStatus.FINISHED
    assert state.detail == detail


def test_a_command_that_was_waited_for_is_not_a_background_job() -> None:
    """OpenCode says that those are completed, and never that they run."""
    assert pool_after(job_update(status="completed")).snapshot() == []


def test_a_job_of_a_subagent_belongs_to_the_subagent() -> None:
    event = one(job_update(CHILD_FACTS, sessionID=CHILD))
    assert event.parent_id == f"oc:sub:{CHILD}"


def test_a_subagent_is_not_drawn_a_second_time_as_a_job() -> None:
    job = job_update(kind="subagent", id=CHILD, childSessionID=CHILD)
    assert opencode.normalize(job) == []
    assert opencode.normalize({**JOB_ALIVE, "job": job["event"]["data"]["info"]}) == []


def _pool_with_a_job() -> tuple:
    """A pool with a clock that can be moved, and one job from the moment 1000."""
    clock = [1000.0]
    registry = AgentRegistry(clock=lambda: clock[0])
    for event in opencode.normalize(job_update()):
        registry.apply(event)
    return registry, clock


def test_a_long_job_that_is_spoken_for_goes_on_working() -> None:
    registry, clock = _pool_with_a_job()
    for moment in range(1030, 4600, 30):
        clock[0] = float(moment)
        # Nothing to draw: the browser is not told the same thing 120 times.
        assert registry.apply(one(JOB_ALIVE)) == []
        assert registry.sweep() == []
        assert opencode.end_silent_jobs(registry) == []
    state = registry.get(JOB_AGENT)
    assert state.status is AgentStatus.WORKING
    assert len(state.last_events) == 1


def test_a_job_whose_server_was_killed_does_not_stay() -> None:
    """Nobody speaks for it any more, and no end will ever be heard."""
    registry, clock = _pool_with_a_job()
    clock[0] = 1060.0
    registry.sweep()
    assert opencode.end_silent_jobs(registry) == []

    clock[0] = 1100.0
    registry.sweep()
    assert [state.id for state in opencode.end_silent_jobs(registry)] == [JOB_AGENT]
    clock[0] = 1120.0
    registry.sweep()
    assert registry.snapshot() == []


def test_a_job_that_is_alive_comes_back_to_a_pool_that_forgot_it() -> None:
    """The backend was restarted while the job ran."""
    state = pool_after(JOB_ALIVE).get(JOB_AGENT)
    assert state.status is AgentStatus.WORKING
    assert state.started_at is not None


def test_a_late_word_does_not_wake_a_job_that_is_over() -> None:
    registry = pool_after(job_update(), job_update(status="completed"), JOB_ALIVE)
    assert registry.get(JOB_AGENT).status is AgentStatus.FINISHED


def test_a_silent_claude_code_task_is_left_to_its_own_reader() -> None:
    registry = AgentRegistry(clock=lambda: 1000.0)
    registry.apply(
        AgentEvent.new(
            type="started",
            agent_id="wf:build",
            kind=AgentKind.WORKFLOW,
            session_id="s1",
            parent_id="session:s1",
            status=AgentStatus.WORKING,
        )
    )
    registry.sweep(now=1100.0)
    assert opencode.end_silent_jobs(registry) == []


def test_what_cannot_be_read_is_ignored() -> None:
    assert opencode.normalize({"hook": "something.else"}) == []
    assert opencode.normalize({"hook": "chat.message"}) == []
    assert opencode.normalize({"hook": "event", "event": {"type": "session.created"}}) == []
    assert opencode.normalize(bus("session.created", {})) == []
    assert opencode.normalize(bus("session.text.delta", {"sessionID": SESSION})) == []
    assert opencode.normalize({}) == []
    assert opencode.normalize("not a payload") == []


# -- the summary of a tool --------------------------------------------


@pytest.mark.parametrize(
    "tool,args,expected",
    [
        ("bash", {"command": "make test"}, "Bash: make test"),
        ("shell", {"command": "make test"}, "Bash: make test"),
        ("websearch", {"query": "opencode events"}, "WebSearch: opencode events"),
        ("read", {"filePath": "/tmp/a/b/file.ts"}, "Read: file.ts"),
        ("edit", {"filePath": "/tmp/a/b/file.ts"}, "Edit: file.ts"),
        ("grep", {"pattern": "def main"}, "Grep: def main"),
        ("glob", {"pattern": "**/*.ts"}, "Glob: **/*.ts"),
        ("webfetch", {"url": "https://example.com/x"}, "WebFetch: example.com"),
        ("todowrite", {}, "Todo"),
        ("task", {"description": "look at the logs"}, "Subagent: look at the logs"),
    ],
)
def test_the_tool_summary_says_what_the_tool_does(tool, args, expected) -> None:
    assert opencode.summarize_tool(tool, args) == expected


def test_a_tool_without_arguments_still_says_something() -> None:
    assert opencode.summarize_tool("bash", {}) == "Bash"
    assert opencode.summarize_tool(None, {}) is None


# -- the readers ------------------------------------------------------


def _database(path, rows) -> None:
    """A database with the shape OpenCode's has."""
    handle = sqlite3.connect(path)
    handle.execute(
        "CREATE TABLE session_v2 ("
        "id text PRIMARY KEY, project_id text, parent_id text, directory text, "
        "title text, agent text, model text, tokens_input integer, "
        "tokens_output integer, tokens_reasoning integer, "
        "tokens_cache_read integer, tokens_cache_write integer, "
        "time_created integer, time_updated integer, time_idle integer, "
        "time_busy integer)"
    )
    for row in rows:
        handle.execute(
            "INSERT INTO session_v2 VALUES (?, 'p', ?, ?, ?, ?, ?, ?, ?, 30, ?, 7, ?, ?, ?, ?)",
            row,
        )
    handle.commit()
    handle.close()


def test_the_reader_finds_the_live_sessions(tmp_path) -> None:
    """The database is the counterpart of the folder Claude Code writes to."""
    db = tmp_path / "opencode.db"
    _database(
        db,
        [
            (
                "ses_live",
                None,
                "/home/user/project",
                "Live session",
                "build",
                json.dumps(MODEL),
                100,
                20,
                5,
                1796852920000,
                1796852926000,
                None,
                1796852926100,
            ),
            (
                "ses_old",
                None,
                "/home/user/project",
                "Old session",
                "build",
                None,
                10,
                2,
                0,
                1790000000000,
                1790000000000,
                None,
                None,
            ),
        ],
    )
    sessions = opencode.read_sessions(db)
    assert sessions is not None
    live = opencode.live_sessions(sessions, now=1796852927.0)
    assert live is not None
    assert [item["session_id"] for item in live] == ["ses_live"]
    assert live[0]["cwd"] == "/home/user/project"
    assert live[0]["model"]["variant"] == "medium"
    # Every part is in the sum, the thinking and the written cache as well:
    # the number that is read must agree with the number that is heard.
    assert live[0]["tokens_total"] == 100 + 20 + 30 + 5 + 7


def test_the_reader_says_nothing_when_the_database_is_not_there(tmp_path) -> None:
    """Nothing known is not the same as nothing there."""
    assert opencode.read_sessions(tmp_path / "missing.db") is None
    assert opencode.live_sessions(None) is None


def test_a_reader_that_knows_nothing_writes_nothing(tmp_path) -> None:
    """A database that cannot be read must not empty the pool."""
    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_1",
            kind=AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    assert opencode.reconcile(registry, None) == []
    # The agent is still there: nothing was known, so nothing was written.
    assert registry.get("oc:session:ses_1") is not None


def test_a_quiet_opencode_session_is_ended_by_the_sweeper() -> None:
    """The last net: no end was heard, and no row says anything either."""
    registry = AgentRegistry(idle_ttl_s=90.0, session_ttl_s=900.0)
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_1",
            kind=AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    # A long time later, with nothing said in between.
    after = registry.get("oc:session:ses_1").last_event_at
    registry.sweep(now=after + 100.0)
    assert registry.get("oc:session:ses_1").status is AgentStatus.IDLE
    registry.sweep(now=after + 1000.0)
    assert registry.get("oc:session:ses_1").status is AgentStatus.LEAVING
    registry.sweep(now=after + 1100.0)
    assert registry.get("oc:session:ses_1") is None


# -- the two tools together -------------------------------------------


def test_the_two_tools_do_not_meet_in_the_registry() -> None:
    """The same session id in both tools is two agents."""
    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="session:same-id",
            kind=AgentKind.SESSION,
            session_id="same-id",
            parent_id=None,
            status=AgentStatus.WORKING,
        )
    )
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:same-id",
            kind=AgentKind.SESSION,
            session_id="same-id",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    assert len(registry.snapshot()) == 2
    assert registry.get("session:same-id").harness == "claude-code"
    assert registry.get("oc:session:same-id").harness == "opencode"


def test_one_tool_never_takes_the_agents_of_the_other_away(tmp_path) -> None:
    """The reader of Claude Code knows nothing about the OpenCode agents."""
    from agentpool.bridge.reconcile import gone_agents

    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_1",
            kind=AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    gone = gone_agents(registry, tmp_path / "claude", use_cli=False)
    assert gone == []


def test_the_payload_says_which_tool_it_comes_from() -> None:
    """The wire carries the tool, so the inspector can name it."""
    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_1",
            kind=AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.IDLE,
            harness="opencode",
        )
    )
    payload = registry.payload(registry.get("oc:session:ses_1"))
    assert payload["harness"] == "opencode"


def test_a_subagent_of_a_subagent_names_its_parent_right() -> None:
    """A parent that is a subagent itself is named as one.

    The plugin knows the parent of the parent: the middle session is a
    subagent of the top session.
    """
    facts = {**CHILD_FACTS, "parentID": "ses_middle", "parentParentID": SESSION}
    event = one(bus("session.execution.started", {"sessionID": CHILD}, facts))
    assert isinstance(event, AgentEvent)
    assert event.parent_id == "oc:sub:ses_middle"


# -- the endpoint -----------------------------------------------------


class _Journal:
    """A journal that only keeps what it was given."""

    def __init__(self) -> None:
        self.appended: list = []

    def append(self, event) -> None:
        self.appended.append(event)


def _client(registry=None, journal=None, scene=None):
    """A tiny app that carries only the ingest router."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentpool.api.ingest import create_ingest_router
    from agentpool.bridge.broker import Broker
    from agentpool.scenes.pool import PoolScene

    registry = registry or AgentRegistry()
    app = FastAPI()
    app.include_router(
        create_ingest_router(
            registry, Broker(), scene or PoolScene(), journal or _Journal()
        )
    )
    return registry, TestClient(app)


def test_an_opencode_delivery_reaches_the_pool() -> None:
    """The whole way: a payload in, an agent in the pool."""
    registry, client = _client()
    answer = client.post("/ingest/opencode", json=SESSION_CREATED)
    assert answer.status_code == 200
    assert answer.json()["accepted"] == 1
    state = registry.get("oc:session:ses_000000000001aaaaaaaaaaaaaa")
    assert state is not None
    assert state.harness == "opencode"
    assert state.status is AgentStatus.IDLE


def test_a_job_the_pool_forgot_gets_a_place_in_the_scene() -> None:
    from agentpool.scenes.pool import PoolScene

    scene = PoolScene()
    registry, client = _client(scene=scene)
    assert client.post("/ingest/opencode", json=JOB_ALIVE).json()["accepted"] == 1
    assert scene.presentation(registry.get(JOB_AGENT))["mode"] == "swim"


def test_the_same_opencode_delivery_is_applied_only_once() -> None:
    """A retried delivery must not be counted twice."""
    registry, client = _client()
    first = client.post("/ingest/opencode", json=SESSION_CREATED)
    second = client.post("/ingest/opencode", json=SESSION_CREATED)
    assert first.json() == {"ok": True, "accepted": 1, "duplicates": 0}
    assert second.json() == {"ok": True, "accepted": 0, "duplicates": 1}
    state = registry.get("oc:session:ses_000000000001aaaaaaaaaaaaaa")
    assert state is not None
    assert state.event_count == 1


def test_a_delivery_from_an_unknown_source_is_ignored() -> None:
    """A source the bridge does not know delivers nothing."""
    registry, client = _client()
    answer = client.post("/ingest/emacs", json=SESSION_CREATED)
    assert answer.status_code == 200
    assert answer.json() == {"ok": True, "accepted": 0, "duplicates": 0}
    assert registry.snapshot() == []


def test_a_broken_delivery_never_breaks_the_source() -> None:
    """The endpoint always answers 200: a plugin must never see a failure."""
    _, client = _client()
    answer = client.post("/ingest/opencode", content=b"not json")
    assert answer.status_code == 200
    assert answer.json() == {"ok": True, "accepted": 0, "duplicates": 0}


def test_the_claude_code_path_still_works() -> None:
    """The other source keeps its own path, and its own answers."""
    registry, client = _client()
    answer = client.post(
        "/hooks/SubagentStart",
        json={
            "hook_event_name": "SubagentStart",
            "session_id": "s1",
            "agent_id": "agent-abc123",
            "agent_type": "Explore",
        },
    )
    assert answer.status_code == 200
    assert registry.get("sub:abc123") is not None
    assert registry.get("sub:abc123").harness == "claude-code"


# -- the journal ------------------------------------------------------


def test_the_journal_keeps_the_tool_of_an_agent(tmp_path) -> None:
    """An event that is replayed must come back as the agent it was.

    The harness is the field that keeps the two tools apart. If the
    journal drops it, an OpenCode agent comes back from the boot as an
    agent of Claude Code — and the reader of Claude Code takes it away
    right away.
    """
    from agentpool.store.journal import Journal

    journal = Journal(tmp_path, keep_days=7)
    registry = AgentRegistry()
    for event in opencode.normalize(SESSION_CREATED):
        journal.append(event)

    replayed = Journal(tmp_path, keep_days=7)
    import asyncio

    asyncio.run(replayed.replay_into(registry))

    state = registry.get("oc:session:ses_000000000001aaaaaaaaaaaaaa")
    assert state is not None
    assert state.harness == "opencode"


def test_the_claude_code_reader_leaves_a_replayed_opencode_agent_alone(tmp_path) -> None:
    """The whole path: the journal, the boot and the reader of the other."""
    import asyncio

    from agentpool.bridge.reconcile import gone_agents
    from agentpool.store.journal import Journal

    journal = Journal(tmp_path, keep_days=7)
    for event in opencode.normalize(SESSION_CREATED):
        journal.append(event)

    registry = AgentRegistry()
    asyncio.run(Journal(tmp_path, keep_days=7).replay_into(registry))

    gone = gone_agents(registry, tmp_path / "claude", use_cli=False)
    assert gone == []


# -- busy and quiet ---------------------------------------------------


def test_a_session_that_ended_is_not_announced_as_working() -> None:
    """OpenCode writes the moment a session was busy and the moment it
    went idle. Every session that ever ran has both of them, so the
    mere presence of a busy moment says nothing."""
    session = {"busy_at": 1000.0, "idle_at": 1200.0}
    assert opencode.is_busy(session) is False
    assert opencode.is_busy({"busy_at": 1200.0, "idle_at": 1000.0}) is True


def test_a_busy_session_is_live_even_when_its_row_is_old() -> None:
    """A long build does not write to the database, and the work is still
    going. A quiet session is history, however fresh its row is."""
    now = 100000.0
    old = now - 600.0
    sessions = [
        {"session_id": "ses_busy", "updated_at": old, "busy_at": old, "idle_at": 0.0},
        {"session_id": "ses_quiet", "updated_at": now, "busy_at": old, "idle_at": now},
    ]
    live = opencode.live_sessions(sessions, now=now)
    assert live is not None
    assert [item["session_id"] for item in live] == ["ses_busy"]


def test_a_session_of_a_server_that_was_killed_is_not_busy_for_ever() -> None:
    """Measured: ``kill -9`` in the middle of a turn leaves a row with a busy
    moment and no idle one, and nobody ever writes the end of it."""
    row = {"session_id": "ses_killed", "updated_at": 1000.0, "busy_at": 1000.0, "idle_at": 0.0}
    assert opencode.live_sessions([row], now=1060.0) == [row]
    assert opencode.live_sessions([row], now=1000.0 + 86400.0) == []


def _row(**changes) -> dict:
    """A session as the reader returns it: a turn from 1000 to 1010."""
    return {
        "session_id": "ses_1",
        "parent_id": None,
        "cwd": "/home/user/project",
        "title": "A session",
        "agent": "build",
        "model": None,
        "tokens_total": 10,
        "updated_at": 1010.0,
        "busy_at": 1000.0,
        "idle_at": 1010.0,
        "outcome": "succeeded",
        **changes,
    }


def _working(at: float, agent_id: str = "oc:session:ses_1") -> AgentRegistry:
    """A pool with one OpenCode agent that started to work at that moment."""
    registry = AgentRegistry(clock=lambda: at)
    registry.apply(
        AgentEvent.new(
            type="started",
            agent_id=agent_id,
            kind=AgentKind.SUBAGENT if ":sub:" in agent_id else AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    return registry


def test_only_a_working_session_is_brought_in_from_the_database() -> None:
    """A quiet one has climbed out already, and must not come back."""
    registry = AgentRegistry()
    opencode.reconcile(registry, [_row()], now=1011.0)
    assert registry.snapshot() == []

    opencode.reconcile(registry, [_row(busy_at=1020.0)], now=1021.0)
    assert registry.get("oc:session:ses_1").status is AgentStatus.WORKING


@pytest.mark.parametrize("agent_id", ["oc:session:ses_1", "oc:sub:ses_1"])
def test_an_end_that_was_never_heard_is_read_from_the_database(agent_id) -> None:
    registry = _working(1000.0, agent_id)
    row = _row(parent_id="ses_parent" if ":sub:" in agent_id else None, outcome="failed")
    opencode.reconcile(registry, [row], now=1012.0)
    state = registry.get(agent_id)
    assert state.status is AgentStatus.FINISHED
    assert state.detail == "failed"


def test_the_end_of_the_last_turn_does_not_end_the_next_one() -> None:
    """The prompt is heard a moment before the row says "busy" again."""
    registry = _working(1015.0)
    opencode.reconcile(registry, [_row()], now=1015.5)
    assert registry.get("oc:session:ses_1").status is AgentStatus.WORKING


def test_a_session_that_was_never_asked_anything_is_not_over() -> None:
    registry = pool_after(SESSION_CREATED)
    quiet = _row(session_id=SESSION, busy_at=0.0, idle_at=0.0)
    later = registry.get(AGENT).last_event_at + 100.0
    opencode.reconcile(registry, [quiet], now=later)
    assert registry.get(AGENT).status is AgentStatus.IDLE


def test_an_agent_without_a_row_is_left_alone() -> None:
    """It may belong to a server with a database of its own."""
    registry = _working(1000.0)
    opencode.reconcile(registry, [_row(session_id="ses_other")], now=5000.0)
    assert registry.get("oc:session:ses_1").status is AgentStatus.WORKING


def test_a_quiet_opencode_subagent_does_not_stay_for_ever() -> None:
    """The sweeper used to end the sessions only, and no disk ends these."""
    registry = _working(1000.0, "oc:sub:ses_1")
    registry.sweep(now=1100.0)
    registry.sweep(now=2000.0)
    assert registry.get("oc:sub:ses_1").status is AgentStatus.LEAVING
    registry.sweep(now=2100.0)
    assert registry.snapshot() == []


def test_the_server_is_asked_when_there_is_no_database(monkeypatch) -> None:
    """The answer below is the one of ``opencode api session.list``."""
    answer = {
        "data": [
            {
                "id": SESSION,
                "projectID": "prj_1",
                "cost": 0,
                "tokens": TOKENS,
                "outcome": "succeeded",
                "time": {
                    "created": 1798726123419,
                    "updated": 1798726123571,
                    "busy": 1798726123488,
                    "idle": 1798726123576,
                },
                "title": "perm-one",
                "location": {"directory": FOLDER},
            }
        ]
    }

    class Result:
        returncode = 0
        stdout = json.dumps(answer)

    calls = []
    monkeypatch.setattr(
        opencode.subprocess, "run", lambda command, **_: calls.append(command) or Result()
    )
    sessions = opencode.read_all_sessions(None)
    assert calls == [["opencode", "api", "session.list"]]
    assert sessions is not None
    assert sessions[0]["cwd"] == FOLDER
    assert sessions[0]["tokens_total"] == 1650
    assert opencode.is_busy(sessions[0]) is False


def test_the_opencode_reader_leaves_a_claude_code_agent_alone(tmp_path) -> None:
    """The other way round: the OpenCode reader never takes anything away."""
    from agentpool.bridge.reconcile import gone_agents

    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="session:s1",
            kind=AgentKind.SESSION,
            session_id="s1",
            parent_id=None,
            status=AgentStatus.WORKING,
        )
    )
    # The OpenCode reader writes; it never prunes.
    opencode.reconcile(registry, [], now=1000.0)
    assert registry.get("session:s1") is not None

    # And the Claude Code reader leaves the OpenCode agents alone too.
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_1",
            kind=AgentKind.SESSION,
            session_id="ses_1",
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    # The Claude Code reader takes away the agents its own disk does not
    # know — and only those. The OpenCode agent is not one of them.
    gone = gone_agents(registry, tmp_path / "claude", use_cli=False)
    assert "session:s1" in gone
    assert "oc:session:ses_1" not in gone
