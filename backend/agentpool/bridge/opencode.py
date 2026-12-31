"""OpenCode: the second source the bridge can read.

The module has two halves and they do not know each other:

- the **normaliser**, a pure function from a payload to the events of the
  shared model. It is the counterpart of ``normalizer.py``, which does the
  same for Claude Code.
- the **readers**, which look at what OpenCode keeps on disk and on its
  server. They are the counterpart of ``sources.py``.

Both halves know nothing about the pool. The bridge stays scene-agnostic:
OpenCode is a *source*, not a scene.

The payloads were captured from a running OpenCode 2.7.0, and they agree with
the types it publishes (``@opencode/schema`` 2.7.0). The plugin sends what it
sees; this module decides what it means.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from .events import AgentEvent, AgentKind, AgentStatus, SessionEvent

if TYPE_CHECKING:  # pragma: no cover - the import is only for the types
    from .registry import AgentRegistry, AgentState

#: The name the pool knows this source by.
HARNESS = "opencode"

#: The prefix every OpenCode agent id carries. The Claude Code ids keep
#: their own names, so a session of one tool never meets a session of the
#: other in the registry.
PREFIX = "oc"

#: How long a session that says it is busy is believed. A server that is
#: killed in the middle of a turn never writes the end of it, and the row
#: says "busy" for ever. This is as long as the sweeper waits for a silent
#: session: what the sweeper took out must not come back from the disk.
BUSY_WINDOW_S = 900.0

#: How long the bus has to be silent about an agent before the database may
#: say that its turn is over. The events and the rows are written a moment
#: apart, and a turn that has just begun still has the end of the last one
#: in its row.
QUIET_S = 30.0


def session_agent_id(session_id: str) -> str:
    """The agent id of an OpenCode session."""
    return f"{PREFIX}:session:{session_id}"


def sub_agent_id(session_id: str) -> str:
    """The agent id of an OpenCode child session (a subagent)."""
    return f"{PREFIX}:sub:{session_id}"


def job_agent_id(job_id: str) -> str:
    """The agent id of a background job of OpenCode."""
    return f"{PREFIX}:job:{job_id}"


# -- the facts of a session -------------------------------------------


def _model_name(model: Any) -> Optional[str]:
    """The name of a model, with the provider in front of it.

    OpenCode names a model by its provider and its id: ``{"id":
    "claude-sonnet-4-5", "providerID": "anthropic"}``. The pool shows one
    name, so the two are joined with a slash — the same shape a model
    name has in every other tool that names models this way.
    """
    if isinstance(model, str):
        return model or None
    if not isinstance(model, dict):
        return None
    model_id = model.get("id")
    provider = model.get("providerID") or model.get("provider")
    if not isinstance(model_id, str) or not model_id:
        return None
    if isinstance(provider, str) and provider and "/" not in model_id:
        return f"{provider}/{model_id}"
    return model_id


def _effort(model: Any) -> Optional[str]:
    """The reasoning effort of a model.

    OpenCode has no effort field. It has the *variant* of a model, which
    is the same idea with another name: ``"medium"``, ``"high"``. A model
    without one says nothing about the effort.
    """
    if not isinstance(model, dict):
        return None
    variant = model.get("variant")
    if isinstance(variant, str) and variant:
        return variant
    return None


def _tokens(tokens: Any) -> Dict[str, Optional[int]]:
    """The tokens of a turn, in the pool's three numbers.

    OpenCode counts the context in three parts: the tokens that were sent
    (``input``), the ones that came from the cache (``cache.read``) and
    the ones that were written to it (``cache.write``). All of them are
    context that was sent, so they are the context the pool shows.

    What came out is the answer (``output``) and the thinking behind it
    (``reasoning``): the pool shows both, because Claude Code's output
    count includes its thinking as well.
    """
    if not isinstance(tokens, dict):
        return {"tokens_in": None, "tokens_out": None, "tokens_total": None}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    into = _int(tokens.get("input")) + _int(cache.get("read")) + _int(cache.get("write"))
    out = _int(tokens.get("output")) + _int(tokens.get("reasoning"))
    total = into + out
    return {
        "tokens_in": into if into else None,
        "tokens_out": out if out else None,
        "tokens_total": total if total else None,
    }


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    return 0


# -- the tools --------------------------------------------------------

#: The longest a summary of what an agent does may be, the same limit the
#: Claude Code summary has.
ACTIVITY_LIMIT = 60

_FILE_TOOLS = frozenset({"read", "write", "edit", "patch", "multiedit"})

#: The tools of OpenCode under the names the shared model has for them. The
#: views read the kind of work from the tool name, and they must not have to
#: know the words of every source: a tool that is not here keeps its own.
_SHARED_TOOLS = {
    "bash": "Bash",
    "shell": "Bash",
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "patch": "Edit",
    "multiedit": "MultiEdit",
    "grep": "Grep",
    "glob": "Glob",
    "list": "LS",
    "webfetch": "WebFetch",
    "websearch": "WebSearch",
    "todowrite": "TodoWrite",
    "task": "Agent",
    "subagent": "Agent",
    "question": "AskUserQuestion",
}

#: How the tools of OpenCode are named for a person. OpenCode calls them
#: in lower case — "bash", "read" — and the pool has always shown the
#: name the way it is written elsewhere.
_TOOL_NAMES = {
    "bash": "Bash",
    "shell": "Bash",
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "patch": "Patch",
    "grep": "Grep",
    "glob": "Glob",
    "list": "List",
    "webfetch": "WebFetch",
    "websearch": "WebSearch",
    "question": "Question",
    "todowrite": "Todo",
    "task": "Subagent",
    "subagent": "Subagent",
}


def _clip(text: str, limit: int = ACTIVITY_LIMIT) -> str:
    """One line, at most ``limit`` characters, with the cut marked by dots."""
    line = " ".join(text.split())
    if len(line) <= limit:
        return line
    return line[: limit - 3].rstrip() + "..."


def _first_line(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    for line in value.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _base_name(path: Any) -> str:
    if not isinstance(path, str) or not path.strip():
        return ""
    parts = [part for part in path.replace("\\", "/").rstrip("/").split("/") if part]
    return parts[-1] if parts else ""


def summarize_tool(tool_name: Optional[str], args: Any) -> Optional[str]:
    """What an OpenCode tool call is doing, in one short line.

    The same shape as the Claude Code summary: the first line of a
    command, the name of a file, the host of a page. A missing input
    gives the bare tool name, so the summary always says something.
    """
    if not tool_name:
        return None
    args = args if isinstance(args, dict) else {}
    name = tool_name.lower()
    label = _TOOL_NAMES.get(name, tool_name)

    if name in {"bash", "shell"}:
        command = _first_line(args.get("command"))
        summary = f"Bash: {command}" if command else "Bash"
    elif name in _FILE_TOOLS:
        file_name = _base_name(args.get("filePath") or args.get("path"))
        summary = f"{label}: {file_name}" if file_name else label
    elif name in {"grep", "glob"}:
        pattern = " ".join(str(args.get("pattern") or "").split())
        summary = f"{label}: {pattern}" if pattern else label
    elif name == "list":
        folder = _base_name(args.get("path")) or str(args.get("path") or "")
        summary = f"List: {folder}" if folder else label
    elif name == "webfetch":
        url = str(args.get("url") or "")
        host = url.split("//", 1)[-1].split("/", 1)[0] if "//" in url else ""
        summary = f"WebFetch: {host}" if host else label
    elif name == "websearch":
        query = " ".join(str(args.get("query") or "").split())
        summary = f"WebSearch: {query}" if query else label
    elif name in {"task", "subagent"}:
        description = " ".join(str(args.get("description") or "").split())
        summary = f"Subagent: {description}" if description else label
    elif name == "todowrite":
        summary = "Todo"
    else:
        summary = label
    return _clip(summary)


# -- the normaliser ---------------------------------------------------


def _facts_of(info: Any) -> Dict[str, Any]:
    """The facts a session's own record or one of its events carries.

    The record of a session and the event that creates it have the same
    names for the same things, except that the event calls the session
    ``sessionID``. A fact that is not there is ``None``.
    """
    if not isinstance(info, dict):
        return {}
    location = info.get("location")
    folder = location.get("directory") if isinstance(location, dict) else None
    return {
        "id": info.get("id") or info.get("sessionID"),
        "directory": info.get("directory") or folder,
        "title": info.get("title"),
        "agent": info.get("agent"),
        "model": info.get("model"),
        "parent_id": info.get("parentID"),
        # The parent's own parent: it is the only way to tell whether the
        # parent of a subagent is a session or another subagent, and the
        # answer decides the name the parent gets in the pool.
        "parent_parent_id": info.get("parentParentID"),
    }


def _merged(known: Dict[str, Any], news: Dict[str, Any]) -> Dict[str, Any]:
    """The facts that were known, with the news written over them."""
    return {**known, **{name: value for name, value in news.items() if value}}


def _session_event(
    facts: Dict[str, Any],
    *,
    type: str,
    status: AgentStatus,
    detail: Optional[str] = None,
    label: Optional[str] = None,
    description: Optional[str] = None,
    subagent_type: Optional[str] = None,
    activity: Optional[str] = None,
    tool_name: Optional[str] = None,
    tool_use_id: Optional[str] = None,
    prompt: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> AgentEvent:
    """One agent event about an OpenCode session.

    A session with a parent is a subagent: OpenCode spawns a child
    session for every subagent it starts, and the child knows its parent.
    """
    session_id = str(facts.get("id") or "")
    parent_id = facts.get("parent_id")
    is_sub = bool(parent_id)
    agent_id = sub_agent_id(session_id) if is_sub else session_agent_id(session_id)
    # The parent of a subagent is a session — unless the parent is a
    # subagent itself, which the payload says by naming the parent's own
    # parent. The rule lives here and nowhere else.
    parent = None
    if is_sub:
        parent = (
            sub_agent_id(str(parent_id))
            if facts.get("parent_parent_id")
            else session_agent_id(str(parent_id))
        )

    model = facts.get("model")
    effort = _effort(model)
    values = dict(extra or {})

    if label is None:
        # A session is named by its title, a subagent by the agent it runs
        # as. A tool call must never rename a session: the name of the
        # agent of OpenCode is not the name of the session.
        if is_sub:
            label = str(facts.get("agent")) if facts.get("agent") else None
        else:
            label = _title_label(facts)
    if is_sub and description is None:
        # OpenCode gives a child session the task it was started for as its
        # title, and the task is what names a subagent.
        description = _title_label(facts)

    return AgentEvent.new(
        type=type,
        agent_id=agent_id,
        kind=AgentKind.SUBAGENT if is_sub else AgentKind.SESSION,
        session_id=session_id,
        parent_id=parent,
        status=status,
        label=label,
        detail=detail,
        description=description,
        subagent_type=subagent_type or (str(facts.get("agent")) if is_sub and facts.get("agent") else None),
        prompt=prompt,
        activity=activity,
        tool_name=tool_name,
        tool_use_id=tool_use_id,
        cwd=facts.get("directory"),
        model=_model_name(model),
        effort=effort,
        harness=HARNESS,
        **values,
    )


#: The events that end a turn. OpenCode keeps a session for ever and never
#: says that it was closed, so the end of the turn is the end that counts:
#: the same moment Claude Code calls ``Stop``.
_TURN_ENDS = frozenset(
    {
        "session.execution.succeeded",
        "session.execution.failed",
        "session.execution.interrupted",
    }
)

#: The events that only say something about a session.
_FACTS = frozenset(
    {
        "session.renamed",
        "session.agent.selected",
        "session.model.selected",
        "session.step.started",
        "session.step.ended",
        "session.usage.updated",
    }
)

#: The events that say a question was answered, one way or the other.
_ANSWERS = frozenset({"permission.replied", "form.replied", "form.cancelled"})


def _end_detail(kind: str, data: Dict[str, Any]) -> Optional[str]:
    """Why a turn ended, when it did not simply succeed."""
    if kind == "session.execution.failed":
        error = data.get("error")
        message = error.get("message") if isinstance(error, dict) else None
        return _clip(str(message or "failed"), 120)
    if kind == "session.execution.interrupted":
        return _clip(f"interrupted: {data.get('reason') or 'unknown'}", 120)
    return None


def _question_of(form: Dict[str, Any]) -> str:
    """What a form asks the person: its first question, or its title."""
    fields = form.get("fields")
    first = fields[0] if isinstance(fields, list) and fields else None
    asked = first.get("description") if isinstance(first, dict) else None
    return str(asked or form.get("title") or "a question")


def _normalize_event(event: Dict[str, Any], facts: Dict[str, Any]) -> List[Any]:
    """The events of the shared model one event of the bus means."""
    kind = event.get("type")
    data = event.get("data")
    if not isinstance(kind, str) or not isinstance(data, dict):
        return []
    if kind == "experimental.job.updated":
        return _normalize_job(data.get("info"), facts)
    form = data.get("form") if isinstance(data.get("form"), dict) else {}
    session_id = data.get("sessionID") or form.get("sessionID")
    if not session_id:
        return []
    facts = {**facts, "id": str(session_id)}

    if kind == "session.created":
        facts = _merged(facts, _facts_of(data))
        return [
            _session_event(
                facts,
                type="spawned",
                status=AgentStatus.IDLE,
                detail=_base_name(facts.get("directory")) or None,
            )
        ]

    if kind == "session.execution.started":
        return [_session_event(facts, type="started", status=AgentStatus.WORKING)]

    if kind in _TURN_ENDS:
        return [
            _session_event(
                facts,
                type="finished",
                status=AgentStatus.FINISHED,
                detail=_end_detail(kind, data),
            )
        ]

    if kind in {"session.deleted", "session.archived"}:
        return [_session_event(facts, type="removed", status=AgentStatus.REMOVED)]

    if kind in _FACTS:
        numbers: Dict[str, Optional[int]] = {}
        if kind == "session.step.ended":
            # One step is one answer of the model: the last turn's numbers.
            numbers = _tokens(data.get("tokens"))
            numbers.pop("tokens_total")
        elif kind == "session.usage.updated":
            # The usage is the sum of the whole session.
            numbers = {"tokens_total": _tokens(data.get("tokens"))["tokens_total"]}
        return [
            _session_event(
                _merged(facts, _facts_of(data)),
                type="facts",
                status=AgentStatus.IDLE,
                extra=numbers,
            )
        ]

    if kind == "permission.asked":
        action = str(data.get("action") or "")
        resources = data.get("resources")
        first = str(resources[0]) if isinstance(resources, list) and resources else ""
        label = _TOOL_NAMES.get(action.lower(), action) or "permission"
        return [_asked("permission", facts, f"{label}: {first}" if first else label, event)]

    if kind == "form.created":
        return [_asked("notification", facts, _question_of(form), event)]

    if kind in _ANSWERS:
        # The session goes on with what it was doing, and that is news: the
        # tool it asked for may run for minutes before anything else is said.
        return [_session_event(facts, type="note", status=AgentStatus.WORKING)]

    return []


def _normalize_job(job: Any, facts: Dict[str, Any], *, alive: bool = False) -> List[Any]:
    """The event one background job means.

    ``facts`` are the ones of the session that started the job. A subagent is
    a job as well, but it has a session of its own and is in the pool as that
    session: it is left out here, or one agent would be drawn twice.
    """
    if not isinstance(job, dict) or job.get("kind") == "subagent":
        return []
    job_id = job.get("id")
    owner = job.get("sessionID") or facts.get("id")
    running = job.get("status") == "running"
    if not job_id or not owner or (alive and not running):
        return []

    kind = str(job.get("kind") or "task")
    shell = kind == "shell"
    title = _first_line(job.get("title")) or _first_line(job.get("command"))
    outcome = job.get("status")
    owner_id = sub_agent_id if facts.get("parent_id") else session_agent_id
    return [
        AgentEvent.new(
            type="alive" if alive else "started" if running else "finished",
            agent_id=job_agent_id(str(job_id)),
            kind=AgentKind.WORKFLOW,
            session_id=str(owner),
            parent_id=owner_id(str(owner)),
            status=AgentStatus.WORKING if running else AgentStatus.FINISHED,
            label=kind,
            detail=None if running or outcome == "completed" else str(outcome),
            description=_clip(title, 120) or None,
            activity=summarize_tool(kind, job) if shell and running else None,
            tool_name=_SHARED_TOOLS["shell"] if shell and running else None,
            cwd=facts.get("directory"),
            harness=HARNESS,
        )
    ]


def _asked(
    type: str, facts: Dict[str, Any], detail: str, event: Dict[str, Any]
) -> SessionEvent:
    """A session that is waiting for the person."""
    return SessionEvent.new(
        type=type,
        session_id=str(facts["id"]),
        detail=_clip(detail, 200),
        harness=HARNESS,
        raw=dict(event),
    )


def normalize(payload: Dict[str, Any]) -> List[Any]:
    """Turn one OpenCode payload into zero or more events.

    The payload is what the plugin sends: which hook fired, what it saw, and
    what it knows about the session. The events are the ones the shared
    model knows.
    """
    if not isinstance(payload, dict):
        return []

    hook = payload.get("hook")
    facts = _facts_of(payload.get("session"))

    if hook == "event":
        event = payload.get("event")
        return _normalize_event(event, facts) if isinstance(event, dict) else []

    if hook == "job.alive":
        return _normalize_job(payload.get("job"), facts, alive=True)

    session_id = payload.get("session_id") or facts.get("id")
    if not session_id:
        return []
    facts["id"] = str(session_id)

    if hook == "chat.message":
        text = payload.get("prompt")
        text = text if isinstance(text, str) else ""
        return [
            _session_event(
                facts,
                type="started",
                status=AgentStatus.WORKING,
                detail=text[:120] or None,
                prompt=text[:200] or None,
            )
        ]

    if hook in {"tool.execute.before", "tool.execute.after"}:
        tool = str(payload.get("tool") or "") or None
        call_id = payload.get("callID")
        shared = _SHARED_TOOLS.get(tool.lower(), tool) if tool else None
        detail = payload.get("status") or shared
        before = hook == "tool.execute.before"
        return [
            _session_event(
                facts,
                type="note",
                status=AgentStatus.WORKING,
                detail=str(detail)[:120] if detail else None,
                tool_name=shared,
                tool_use_id=str(call_id) if call_id else None,
                activity=summarize_tool(tool, payload.get("args")) if before else None,
            )
        ]

    return []


def _title_label(facts: Dict[str, Any]) -> Optional[str]:
    """The name of a session, when it has one that says something."""
    title = facts.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return None


# -- the readers ------------------------------------------------------


def _opencode_tables(handle: sqlite3.Connection) -> List[str]:
    """The session tables the database has, the newest first."""
    try:
        rows = handle.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name IN ('session_v2', 'session')"
        ).fetchall()
    except sqlite3.Error:
        return []
    names = {str(row[0]) for row in rows}
    return [name for name in ("session_v2", "session") if name in names]


def _columns(handle: sqlite3.Connection, table: str) -> List[str]:
    try:
        rows = handle.execute(f"PRAGMA table_info({table})").fetchall()
    except sqlite3.Error:
        return []
    return [str(row[1]) for row in rows]


def _seconds(value: Any) -> float:
    """OpenCode writes its timestamps in milliseconds."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number <= 0:
        return 0.0
    if number > 1e11:
        return number / 1000.0
    return number


def read_sessions(db_path: Path) -> Optional[List[Dict[str, Any]]]:
    """Every session of OpenCode, read from its database.

    ``None`` means the database could not be read. That is not the same
    as an empty list: an empty list says there are no sessions,
    ``None`` says that nothing is known — and the caller must not throw
    every agent away on the word of a database it could not open.
    """
    if not db_path or not Path(db_path).exists():
        return None
    try:
        handle = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        tables = _opencode_tables(handle)
        if not tables:
            return None
        table = tables[0]
        columns = _columns(handle, table)
        if not columns:
            return None
        wanted = [
            name
            for name in (
                "id",
                "parent_id",
                "directory",
                "title",
                "agent",
                "model",
                "tokens_input",
                "tokens_output",
                "tokens_reasoning",
                "tokens_cache_read",
                "tokens_cache_write",
                "time_created",
                "time_updated",
                "time_idle",
                "time_busy",
                "idle_outcome",
            )
            if name in columns
        ]
        if "id" not in wanted:
            return None
        rows = handle.execute(
            f"SELECT {', '.join(wanted)} FROM {table}"  # noqa: S608 - the names come from PRAGMA
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        try:
            handle.close()
        except sqlite3.Error:
            pass

    sessions: List[Dict[str, Any]] = []
    for row in rows:
        item = dict(zip(wanted, row))
        model = item.get("model")
        if isinstance(model, str):
            try:
                model = json.loads(model)
            except ValueError:
                model = {"id": model}
        sessions.append(
            {
                "session_id": item.get("id"),
                "parent_id": item.get("parent_id"),
                "cwd": item.get("directory"),
                "title": item.get("title"),
                "agent": item.get("agent"),
                "model": model if isinstance(model, dict) else None,
                # Every part is counted, as it is in the events: a total
                # that is read and a total that is heard must agree.
                "tokens_total": sum(
                    _int(item.get(name)) for name in wanted if name.startswith("tokens_")
                ),
                "updated_at": _seconds(item.get("time_updated")),
                "created_at": _seconds(item.get("time_created")),
                "busy_at": _seconds(item.get("time_busy")),
                "idle_at": _seconds(item.get("time_idle")),
                "outcome": item.get("idle_outcome"),
            }
        )
    return sessions


def read_sessions_api(timeout: float = 5.0) -> Optional[List[Dict[str, Any]]]:
    """The sessions of OpenCode, read from its server.

    The counterpart of ``claude agents --json``: the machine interface
    OpenCode sanctions. It is the fallback for the database, and it is
    only asked when the database could not be read.
    """
    try:
        result = subprocess.run(
            ["opencode", "api", "session.list"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout or "null")
    except ValueError:
        return None
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return None
    sessions: List[Dict[str, Any]] = []
    for item in items:
        facts = _facts_of(item)
        if not facts.get("id"):
            continue
        model = facts["model"]
        moments = item.get("time") if isinstance(item.get("time"), dict) else {}
        sessions.append(
            {
                "session_id": facts["id"],
                "parent_id": facts["parent_id"],
                "cwd": facts["directory"],
                "title": facts["title"],
                "agent": facts["agent"],
                "model": model if isinstance(model, dict) else None,
                "tokens_total": _tokens(item.get("tokens"))["tokens_total"] or 0,
                "updated_at": _seconds(moments.get("updated")),
                "created_at": _seconds(moments.get("created")),
                "busy_at": _seconds(moments.get("busy")),
                "idle_at": _seconds(moments.get("idle")),
                "outcome": item.get("outcome"),
            }
        )
    return sessions


def is_busy(session: Dict[str, Any]) -> bool:
    """Whether a session is working right now.

    OpenCode does not write a flag. It writes the moment the session
    became busy and the moment it went idle, and the session is working
    when the second moment came after the first. Every session that ever
    ran has both of them, so the mere presence of a busy moment says
    nothing.
    """
    busy = float(session.get("busy_at") or 0.0)
    idle = float(session.get("idle_at") or 0.0)
    return busy > idle


def _touched_at(session: Dict[str, Any]) -> float:
    """The last moment OpenCode wrote something about a session."""
    return max(
        float(session.get("updated_at") or 0.0), float(session.get("busy_at") or 0.0)
    )


def live_sessions(
    sessions: Optional[List[Dict[str, Any]]],
    *,
    now: Optional[float] = None,
    window_s: float = BUSY_WINDOW_S,
) -> Optional[List[Dict[str, Any]]]:
    """The sessions that are working.

    OpenCode keeps every session it ever ran — this machine has thousands
    of them — and never says which of them somebody still has open. The
    ones that work are the ones that are alive; a quiet one is history until
    it is asked something again.

    A long build does not write to the database, so a working session may
    have an old row. It is believed for ``window_s``, and not for ever: a
    server that was killed never writes that its sessions are done.
    """
    if sessions is None:
        return None
    now = now if now is not None else time.time()
    return [
        session
        for session in sessions
        if is_busy(session) and now - _touched_at(session) <= window_s
    ]


def _is_over(session: Dict[str, Any], state: "AgentState", now: float) -> bool:
    """Whether the row says an agent in the pool is done, and may say so.

    This is for the end that was never heard: the plugin was not loaded, or
    the backend was down. A session that was created and never asked anything
    has no end in its row, and it is left alone.
    """
    idle_at = float(session.get("idle_at") or 0.0)
    if not idle_at or is_busy(session):
        return False
    if state.status not in (AgentStatus.WORKING, AgentStatus.IDLE):
        return False
    return idle_at >= state.last_event_at or now - state.last_event_at >= QUIET_S


def read_all_sessions(
    db_path: Optional[Path],
    *,
    use_api: bool = True,
) -> Optional[List[Dict[str, Any]]]:
    """Every session OpenCode knows, from the database or from its server.

    The database comes first: it is the counterpart of the folder Claude
    Code writes its sessions to, and it is there without a server
    running. The server is the fallback — the machine interface OpenCode
    sanctions — for when the database cannot be read.

    ``None`` means neither could be read: nothing is known, and the
    caller must not conclude that every agent is gone.
    """
    sessions = read_sessions(db_path) if db_path else None
    if sessions is None and use_api:
        sessions = read_sessions_api()
    return sessions


def end_silent_jobs(registry: "AgentRegistry") -> List["AgentState"]:
    """Finish the background jobs that nobody speaks for any more.

    The plugin says every half minute that a job still runs, and it lives in
    the server that runs it. A job that was silent for so long that the sweeper
    took it for stalled has lost its server, or its end was not heard. The
    database is not asked: the row of a job says "running" for ever when the
    server is killed.
    """
    changed: List[Any] = []
    for state in registry.snapshot():
        if (
            state.harness == HARNESS
            and state.kind is AgentKind.WORKFLOW
            and state.status is AgentStatus.IDLE
        ):
            event = AgentEvent.new(
                type="finished",
                agent_id=state.id,
                kind=state.kind,
                session_id=state.session_id,
                parent_id=state.parent_id,
                status=AgentStatus.FINISHED,
                harness=HARNESS,
            )
            changed.extend(registry.apply(replace(event, source="reconcile")))
    return changed


def reconcile(
    registry: "AgentRegistry",
    sessions: Optional[List[Dict[str, Any]]],
    *,
    now: Optional[float] = None,
) -> List["AgentState"]:
    """Merge what OpenCode knows into the registry.

    The bus tells the pool almost everything, and this is the net under it:

    - a session that works and is not in the pool is brought in;
    - an agent whose turn ended without the pool hearing it is finished;
    - what the row knows about an agent in the pool is written on it.

    A session that is quiet and not in the pool stays out: it has climbed out
    already, and its next prompt brings it back. An agent that has no row is
    left alone, because it may belong to a server with another database.
    """
    now = now if now is not None else time.time()
    live = live_sessions(sessions, now=now)
    if sessions is None or live is None:
        # Nothing is known: nothing is written, and nothing is taken away.
        return []

    changed: List[Any] = []
    working = {str(item.get("session_id")) for item in live}
    # The parent of every session, so a subagent's parent can be named
    # the right way: a session or another subagent.
    parents = {str(item.get("session_id")): item.get("parent_id") for item in sessions}

    for session in sessions:
        session_id = str(session.get("session_id") or "")
        if not session_id:
            continue
        parent_id = session.get("parent_id")
        agent_id = sub_agent_id(session_id) if parent_id else session_agent_id(session_id)
        state = registry.get(agent_id)
        busy = session_id in working
        if state is None and not busy:
            continue

        facts = {
            "id": session_id,
            "parent_id": parent_id,
            "parent_parent_id": parents.get(str(parent_id)) if parent_id else None,
            "directory": session.get("cwd"),
            "title": session.get("title"),
            "agent": session.get("agent"),
            "model": session.get("model"),
        }
        if busy and (state is None or state.last_event_at < _touched_at(session)):
            event = _session_event(
                facts,
                type="spawned",
                status=AgentStatus.WORKING,
                detail=session.get("cwd"),
            )
        elif state is not None and _is_over(session, state, now):
            outcome = session.get("outcome")
            event = _session_event(
                facts,
                type="finished",
                status=AgentStatus.FINISHED,
                detail=str(outcome) if outcome and outcome != "succeeded" else None,
            )
        else:
            event = _session_event(facts, type="facts", status=AgentStatus.IDLE)
        # The reconciliation is a fact about the disk, not about the hook.
        event = replace(
            event,
            source="reconcile",
            ts=now,
            tokens_total=session.get("tokens_total") or None,
        )
        changed.extend(registry.apply(event))

    return changed
