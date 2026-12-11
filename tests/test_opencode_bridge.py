"""The OpenCode side of the bridge, tested over what OpenCode really sends.

The payloads below were taken from the types of the OpenCode plugin SDK
(``@opencode-ai/plugin`` 1.18.10) and from the rows of the database
OpenCode keeps on this machine. The shape of each one is what the server
really sends.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from agentpool.bridge import opencode
from agentpool.bridge.events import AgentEvent, AgentKind, AgentStatus, SessionEvent
from agentpool.bridge.registry import AgentRegistry

# -- the payloads -----------------------------------------------------

SESSION_INFO = {
    "id": "ses_000000000001aaaaaaaaaaaaaa",
    "projectID": "prj_1",
    "directory": "/home/user/work/Greenhouse",
    "title": "Işık ölçümlerini düzenle",
    "version": "2.4.6",
    "agent": "greenhouse-manager",
    "model": {"id": "muse-ember-1.1-free", "providerID": "opencode", "variant": "medium"},
    "time": {"created": 1796800000000, "updated": 1796803600000},
}

CHILD_INFO = {
    **SESSION_INFO,
    "id": "ses_000000000002bbbbbbbbbbbbbb",
    "parentID": "ses_000000000001aaaaaaaaaaaaaa",
    "title": "Sera raporu üret",
    "agent": "greenhouse-researcher",
}

SESSION_CREATED = {
    "hook": "event",
    "delivery_id": "d1",
    "event": {
        "id": "evt_1",
        "type": "session.created",
        "properties": {"sessionID": SESSION_INFO["id"], "info": SESSION_INFO},
    },
    "session": SESSION_INFO,
}

SESSION_IDLE = {
    "hook": "event",
    "delivery_id": "d2",
    "event": {
        "id": "evt_2",
        "type": "session.idle",
        "properties": {"sessionID": SESSION_INFO["id"]},
    },
    "session": SESSION_INFO,
}

SESSION_UPDATED = {
    "hook": "event",
    "delivery_id": "d2u",
    "event": {
        "id": "evt_2u",
        "type": "session.updated",
        "properties": {"sessionID": SESSION_INFO["id"], "info": SESSION_INFO},
    },
    "session": SESSION_INFO,
}

SESSION_DELETED = {
    "hook": "event",
    "delivery_id": "d3",
    "event": {
        "id": "evt_3",
        "type": "session.deleted",
        "properties": {"sessionID": SESSION_INFO["id"]},
    },
    "session": SESSION_INFO,
}

PERMISSION_ASKED = {
    "hook": "event",
    "delivery_id": "d4",
    "event": {
        "id": "evt_4",
        "type": "permission.asked",
        "properties": {
            "id": "per_1",
            "sessionID": SESSION_INFO["id"],
            "permission": "bash",
            "patterns": ["npm test"],
        },
    },
    "session": SESSION_INFO,
}

MESSAGE_UPDATED = {
    "hook": "event",
    "delivery_id": "d5",
    "event": {
        "id": "evt_5",
        "type": "message.updated",
        "properties": {
            "sessionID": SESSION_INFO["id"],
            "info": {
                "id": "msg_1",
                "role": "assistant",
                "sessionID": SESSION_INFO["id"],
                "tokens": {
                    "input": 1000,
                    "output": 200,
                    "reasoning": 50,
                    "cache": {"read": 300, "write": 100},
                },
            },
        },
    },
    "session": SESSION_INFO,
}

CHAT_MESSAGE = {
    "hook": "chat.message",
    "delivery_id": "d6",
    "session_id": SESSION_INFO["id"],
    "session": SESSION_INFO,
    "model": SESSION_INFO["model"],
    "agent": SESSION_INFO["agent"],
    "message_id": "msg_2",
    "prompt": "Şimdi OpenCode desteğini ekle",
}

TOOL_BEFORE = {
    "hook": "tool.execute.before",
    "delivery_id": "d7",
    "session_id": SESSION_INFO["id"],
    "session": SESSION_INFO,
    "tool": "bash",
    "callID": "call_1",
    "args": {"command": "npm test\nnpm run build"},
}

TOOL_AFTER = {
    "hook": "tool.execute.after",
    "delivery_id": "d8",
    "session_id": SESSION_INFO["id"],
    "session": SESSION_INFO,
    "tool": "bash",
    "callID": "call_1",
    "status": "completed",
}


def one(payload) -> object:
    """The only event a payload produces."""
    events = opencode.normalize(payload)
    assert len(events) == 1, f"expected one event, got {len(events)}"
    return events[0]


# -- the normaliser ---------------------------------------------------


def test_a_session_that_appears_gets_an_opencode_id() -> None:
    """The ids of the two tools must never meet."""
    event = one(SESSION_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.agent_id == "oc:session:ses_000000000001aaaaaaaaaaaaaa"
    assert event.kind is AgentKind.SESSION
    assert event.status is AgentStatus.IDLE
    assert event.harness == "opencode"


def test_a_child_session_is_a_subagent_of_its_parent() -> None:
    """OpenCode spawns a child session for a subagent, and the child knows."""
    payload = dict(SESSION_CREATED)
    payload["event"] = {
        "id": "evt_child",
        "type": "session.created",
        "properties": {"sessionID": CHILD_INFO["id"], "info": CHILD_INFO},
    }
    payload["session"] = CHILD_INFO
    event = one(payload)
    assert isinstance(event, AgentEvent)
    assert event.agent_id == "oc:sub:ses_000000000002bbbbbbbbbbbbbb"
    assert event.kind is AgentKind.SUBAGENT
    assert event.parent_id == "oc:session:ses_000000000001aaaaaaaaaaaaaa"
    assert event.subagent_type == "greenhouse-researcher"


def test_the_model_carries_its_provider_and_the_variant_is_the_effort() -> None:
    """OpenCode has no effort field; its variant is the same idea."""
    event = one(SESSION_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.model == "opencode/muse-ember-1.1-free"
    assert event.effort == "medium"


def test_the_folder_of_the_session_is_the_project() -> None:
    event = one(SESSION_CREATED)
    assert isinstance(event, AgentEvent)
    assert event.cwd == SESSION_INFO["directory"]


def test_a_prompt_starts_the_session() -> None:
    """The person asked something: the session works."""
    event = one(CHAT_MESSAGE)
    assert isinstance(event, AgentEvent)
    assert event.type == "started"
    assert event.status is AgentStatus.WORKING
    assert event.prompt == "Şimdi OpenCode desteğini ekle"


def test_a_tool_that_starts_says_what_it_does() -> None:
    """The activity is the summary of the tool call."""
    event = one(TOOL_BEFORE)
    assert isinstance(event, AgentEvent)
    assert event.type == "note"
    assert event.tool_name == "bash"
    assert event.activity == "Bash: npm test"


def test_a_tool_that_ends_keeps_its_name() -> None:
    event = one(TOOL_AFTER)
    assert isinstance(event, AgentEvent)
    assert event.tool_name == "bash"
    assert event.detail == "completed"


def test_a_prompt_that_came_in_parts_is_still_the_prompt() -> None:
    """The older shape of the plugin is read as well."""
    payload = dict(CHAT_MESSAGE)
    payload.pop("prompt")
    payload["parts"] = [{"type": "text", "text": "parçalardan gelen istem"}]
    event = one(payload)
    assert isinstance(event, AgentEvent)
    assert event.prompt == "parçalardan gelen istem"


def test_a_tool_call_never_renames_the_session() -> None:
    """The name of the agent of OpenCode is not the name of the session."""
    event = one(TOOL_BEFORE)
    assert isinstance(event, AgentEvent)
    assert event.label == SESSION_INFO["title"]


def test_a_session_that_goes_idle_is_finished() -> None:
    event = one(SESSION_IDLE)
    assert isinstance(event, AgentEvent)
    assert event.type == "finished"
    assert event.status is AgentStatus.FINISHED


def test_a_session_that_is_told_about_again_keeps_working() -> None:
    """The session is not a new arrival, and it is not a new state.

    OpenCode says something about a session again and again — every time
    the title, the agent or the model changes. A working session that is
    pushed back onto its lounger would climb out of the water in the
    middle of its work.
    """
    registry = AgentRegistry()
    registry.apply(
        AgentEvent.new(
            type="spawned",
            agent_id="oc:session:ses_000000000001aaaaaaaaaaaaaa",
            kind=AgentKind.SESSION,
            session_id=SESSION_INFO["id"],
            parent_id=None,
            status=AgentStatus.IDLE,
            harness="opencode",
        )
    )
    registry.apply(
        AgentEvent.new(
            type="started",
            agent_id="oc:session:ses_000000000001aaaaaaaaaaaaaa",
            kind=AgentKind.SESSION,
            session_id=SESSION_INFO["id"],
            parent_id=None,
            status=AgentStatus.WORKING,
            harness="opencode",
        )
    )
    assert registry.get("oc:session:ses_000000000001aaaaaaaaaaaaaa").status is AgentStatus.WORKING

    for event in opencode.normalize(SESSION_UPDATED):
        registry.apply(event)

    state = registry.get("oc:session:ses_000000000001aaaaaaaaaaaaaa")
    assert state.status is AgentStatus.WORKING
    # The facts still arrive: the title and the model are written down.
    assert state.model == "opencode/muse-ember-1.1-free"


def test_a_session_that_is_deleted_leaves() -> None:
    event = one(SESSION_DELETED)
    assert isinstance(event, AgentEvent)
    assert event.type == "removed"
    assert event.status is AgentStatus.REMOVED


def test_a_permission_asked_is_a_session_event() -> None:
    """The agent needs the person: the pool raises its hand."""
    event = one(PERMISSION_ASKED)
    assert isinstance(event, SessionEvent)
    assert event.type == "permission"
    assert event.detail == "bash"
    assert event.harness == "opencode"


def test_the_tokens_of_a_turn_are_the_pool_three_numbers() -> None:
    """The context that was sent, and what came out of it."""
    event = one(MESSAGE_UPDATED)
    assert isinstance(event, AgentEvent)
    # 1000 sent, 300 read from the cache, 100 written to it.
    assert event.tokens_in == 1400
    # 200 of answer and 50 of thinking.
    assert event.tokens_out == 250
    assert event.tokens_total == 1650


def test_an_unknown_hook_is_ignored() -> None:
    assert opencode.normalize({"hook": "something.else"}) == []
    assert opencode.normalize({}) == []
    assert opencode.normalize("not a payload") == []


# -- the summary of a tool --------------------------------------------


@pytest.mark.parametrize(
    "tool,args,expected",
    [
        ("bash", {"command": "make test"}, "Bash: make test"),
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
        "tokens_output integer, tokens_cache_read integer, "
        "time_created integer, time_updated integer, time_idle integer, "
        "time_busy integer)"
    )
    for row in rows:
        handle.execute(
            "INSERT INTO session_v2 VALUES (?, 'p', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                json.dumps(SESSION_INFO["model"]),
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
    """The sweeper ends it, not the reader: OpenCode has no session end."""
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
    """A parent that is a subagent itself is named as one."""
    middle = {**CHILD_INFO, "parentID": "ses_middle"}
    payload = dict(SESSION_CREATED)
    payload["event"] = {
        "id": "evt_grandchild",
        "type": "session.created",
        "properties": {"sessionID": CHILD_INFO["id"], "info": middle},
    }
    # The plugin knows the parent of the parent: the middle session is a
    # subagent of the top session.
    payload["session"] = {**middle, "parentParentID": SESSION_INFO["id"]}
    event = one(payload)
    assert isinstance(event, AgentEvent)
    assert event.parent_id == "oc:sub:ses_middle"


# -- the endpoint -----------------------------------------------------


class _Journal:
    """A journal that only keeps what it was given."""

    def __init__(self) -> None:
        self.appended: list = []

    def append(self, event) -> None:
        self.appended.append(event)


def _client(registry=None, journal=None):
    """A tiny app that carries only the ingest router."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentpool.api.ingest import create_ingest_router
    from agentpool.bridge.broker import Broker
    from agentpool.scenes.pool import PoolScene

    registry = registry or AgentRegistry()
    app = FastAPI()
    app.include_router(
        create_ingest_router(registry, Broker(), PoolScene(), journal or _Journal())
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
    going."""
    now = 100000.0
    old = 1000.0
    sessions = [
        {"session_id": "ses_busy", "updated_at": old, "busy_at": old, "idle_at": 0.0},
        {"session_id": "ses_quiet", "updated_at": old, "busy_at": old, "idle_at": old + 1},
    ]
    live = opencode.live_sessions(sessions, now=now)
    assert live is not None
    assert [item["session_id"] for item in live] == ["ses_busy"]


def test_a_session_that_was_read_is_working_only_when_it_is() -> None:
    """The reader brings a session back in the state it is in."""
    registry = AgentRegistry()
    sessions = [
        {
            "session_id": "ses_quiet",
            "parent_id": None,
            "cwd": "/home/user/project",
            "title": "Quiet",
            "agent": "build",
            "model": None,
            "tokens_total": 10,
            "updated_at": 1000.0,
            "busy_at": 1000.0,
            "idle_at": 1001.0,
        }
    ]
    opencode.reconcile(registry, sessions, now=1002.0)
    state = registry.get("oc:session:ses_quiet")
    assert state is not None
    assert state.status is AgentStatus.IDLE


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
