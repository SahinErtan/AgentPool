"""OpenCode: the second source the bridge can read.

The module has two halves and they do not know each other:

- the **normaliser**, a pure function from a payload to the events of the
  shared model. It is the counterpart of ``normalizer.py``, which does the
  same for Claude Code.
- the **readers**, which look at what OpenCode keeps on disk and on its
  server. They are the counterpart of ``sources.py``.

Both halves know nothing about the pool. The bridge stays scene-agnostic:
OpenCode is a *source*, not a scene.

The payloads were captured from OpenCode v2 (``@opencode-ai/plugin``
1.18.10). The plugin sends what it sees; this module decides what it means.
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

#: How long a session that OpenCode has not touched is still considered
#: alive by the reader. OpenCode keeps every session it ever ran, so the
#: reader has to decide which of them are still going.
LIVE_WINDOW_S = 300.0


def session_agent_id(session_id: str) -> str:
    """The agent id of an OpenCode session."""
    return f"{PREFIX}:session:{session_id}"


def sub_agent_id(session_id: str) -> str:
    """The agent id of an OpenCode child session (a subagent)."""
    return f"{PREFIX}:sub:{session_id}"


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


def _text_of(parts: Any) -> str:
    """The text of a message, from the parts of it.

    A message is a list of parts: text, a file, a tool call. Only the
    text is what the person asked.
    """
    if not isinstance(parts, list):
        return ""
    chunks: List[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            chunks.append(part["text"])
    return "\n".join(chunks).strip()


# -- the tools --------------------------------------------------------

#: The longest a summary of what an agent does may be, the same limit the
#: Claude Code summary has.
ACTIVITY_LIMIT = 60

_FILE_TOOLS = frozenset({"read", "write", "edit", "patch", "multiedit"})

#: How the tools of OpenCode are named for a person. OpenCode calls them
#: in lower case — "bash", "read" — and the pool has always shown the
#: name the way it is written elsewhere.
_TOOL_NAMES = {
    "bash": "Bash",
    "read": "Read",
    "write": "Write",
    "edit": "Edit",
    "patch": "Patch",
    "grep": "Grep",
    "glob": "Glob",
    "list": "List",
    "webfetch": "WebFetch",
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

    if name == "bash":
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
    elif name in {"task", "subagent"}:
        description = " ".join(str(args.get("description") or "").split())
        summary = f"Subagent: {description}" if description else label
    elif name == "todowrite":
        summary = "Todo"
    else:
        summary = label
    return _clip(summary)


# -- the normaliser ---------------------------------------------------


def _session_facts(payload: Dict[str, Any]) -> Dict[str, Any]:
    """What the payload knows about the session it is about.

    The plugin sends what it has learned about the session, so the
    backend does not have to ask the disk for it.

    The parent's own parent is sent as well: it is the only way to tell
    whether the parent of a subagent is a session or another subagent,
    and the answer decides the name the parent gets in the pool.
    """
    session = payload.get("session")
    facts: Dict[str, Any] = {}
    if isinstance(session, dict):
        facts["id"] = session.get("id")
        facts["directory"] = session.get("directory")
        facts["title"] = session.get("title")
        facts["agent"] = session.get("agent")
        facts["model"] = session.get("model")
        facts["parent_id"] = session.get("parentID") or session.get("parent_id")
        facts["parent_parent_id"] = (
            session.get("parentParentID") or session.get("parent_parent_id")
        )
    else:
        facts["id"] = payload.get("session_id")
    return facts


def _event_info(event: Dict[str, Any]) -> Dict[str, Any]:
    """The session information an event carries, when it carries one."""
    properties = event.get("properties")
    if not isinstance(properties, dict):
        return {}
    info = properties.get("info")
    return info if isinstance(info, dict) else {}


def _info_facts(info: Dict[str, Any], fallback: Dict[str, Any]) -> Dict[str, Any]:
    """The facts of a session, from its own information or from the plugin."""
    facts = dict(fallback)
    if not info:
        return facts
    facts["id"] = info.get("id") or facts.get("id")
    facts["directory"] = info.get("directory") or facts.get("directory")
    facts["title"] = info.get("title") or facts.get("title")
    facts["agent"] = info.get("agent") or facts.get("agent")
    facts["model"] = info.get("model") or facts.get("model")
    facts["parent_id"] = info.get("parentID") or info.get("parent_id") or facts.get("parent_id")
    facts["parent_parent_id"] = facts.get("parent_parent_id")
    return facts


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


def normalize(payload: Dict[str, Any]) -> List[Any]:
    """Turn one OpenCode payload into zero or more events.

    The payload is what the plugin sends: which hook fired, and what it
    saw. The events are the ones the shared model knows.
    """
    if not isinstance(payload, dict):
        return []

    hook = payload.get("hook")
    hook = hook if isinstance(hook, str) else ""
    facts = _session_facts(payload)
    events: List[Any] = []

    if hook == "event":
        event = payload.get("event")
        if not isinstance(event, dict):
            return events
        kind = event.get("type")
        properties = event.get("properties") if isinstance(event.get("properties"), dict) else {}
        session_id = str(properties.get("sessionID") or facts.get("id") or "")
        facts = _info_facts(_event_info(event), facts)
        facts["id"] = session_id or facts.get("id")

        if kind == "session.created":
            facts_session = dict(facts)
            facts_session["id"] = session_id
            events.append(
                _session_event(
                    facts_session,
                    type="spawned",
                    status=AgentStatus.IDLE,
                    detail=_base_name(facts_session.get("directory")) or None,
                )
            )
            return events

        if kind == "session.updated":
            # The session is told about again: its title, its agent, its
            # model or its tokens changed. It is not a new arrival and it
            # is not a new state — a working session must not be pushed
            # back onto its lounger because its title changed.
            facts_session = dict(facts)
            facts_session["id"] = session_id
            events.append(
                _session_event(
                    facts_session,
                    type="note",
                    status=AgentStatus.IDLE,
                    detail=_base_name(facts_session.get("directory")) or None,
                )
            )
            return events

        if kind == "session.idle":
            facts["id"] = session_id
            events.append(
                _session_event(facts, type="finished", status=AgentStatus.FINISHED)
            )
            return events

        if kind == "session.deleted":
            facts["id"] = session_id
            events.append(
                _session_event(facts, type="removed", status=AgentStatus.REMOVED)
            )
            return events

        if kind == "session.error":
            facts["id"] = session_id
            error = properties.get("error")
            detail = error.get("name") if isinstance(error, dict) else None
            events.append(
                _session_event(
                    facts,
                    type="note",
                    status=AgentStatus.WORKING,
                    detail=str(detail)[:120] if detail else None,
                )
            )
            return events

        if kind == "session.status":
            facts["id"] = session_id
            status = properties.get("status")
            # The status is an object with a type in the newer versions
            # and a word in the older ones. Both are read, so a version
            # that writes it differently does not make every session look
            # quiet.
            if isinstance(status, dict):
                busy = status.get("type") == "busy"
            else:
                busy = str(status or "").strip().lower() == "busy"
            events.append(
                _session_event(
                    facts,
                    type="started" if busy else "note",
                    status=AgentStatus.WORKING if busy else AgentStatus.IDLE,
                )
            )
            return events

        if kind in {"permission.asked", "permission.replied", "question.asked"}:
            detail = properties.get("permission") or properties.get("question")
            events.append(
                SessionEvent.new(
                    type="permission",
                    session_id=session_id,
                    detail=str(detail)[:200] if detail else str(kind),
                    harness=HARNESS,
                    raw=dict(payload),
                )
            )
            return events

        if kind == "message.updated":
            info = properties.get("info")
            if not isinstance(info, dict):
                return events
            facts["id"] = str(info.get("sessionID") or session_id)
            tokens = _tokens(info.get("tokens"))
            events.append(
                _session_event(
                    facts,
                    type="note",
                    status=AgentStatus.WORKING,
                    extra=tokens,
                )
            )
            return events

        return events

    if hook == "chat.message":
        message = payload.get("message")
        text = payload.get("prompt")
        if not isinstance(text, str) or not text:
            text = _text_of(payload.get("parts"))
        if not text and isinstance(message, dict):
            text = _text_of(message.get("parts"))
        facts["id"] = str(payload.get("session_id") or facts.get("id") or "")
        model = facts.get("model")
        if isinstance(payload.get("model"), dict):
            model = payload["model"]
            facts["model"] = model
        events.append(
            _session_event(
                facts,
                type="started",
                status=AgentStatus.WORKING,
                detail=text[:120] or None,
                prompt=(text[:200] or None),
                label=_title_label(facts),
            )
        )
        return events

    if hook in {"tool.execute.before", "tool.execute.after"}:
        tool = payload.get("tool")
        call_id = payload.get("callID") or payload.get("call_id")
        facts["id"] = str(payload.get("session_id") or facts.get("id") or "")
        args = payload.get("args")
        before = hook == "tool.execute.before"
        detail = payload.get("title") or payload.get("status") or tool
        events.append(
            _session_event(
                facts,
                type="note",
                status=AgentStatus.WORKING,
                detail=str(detail)[:120] if detail else None,
                tool_name=str(tool) if tool else None,
                tool_use_id=str(call_id) if call_id else None,
                activity=summarize_tool(str(tool) if tool else None, args) if before else None,
            )
        )
        return events

    return events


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
    """The live sessions of OpenCode, read from its database.

    ``None`` means the database could not be read. That is not the same
    as an empty list: an empty list says there are no live sessions,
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
                "tokens_cache_read",
                "time_created",
                "time_updated",
                "time_idle",
                "time_busy",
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
                "tokens_total": _int(item.get("tokens_input"))
                + _int(item.get("tokens_output"))
                + _int(item.get("tokens_cache_read")),
                "updated_at": _seconds(item.get("time_updated")),
                "created_at": _seconds(item.get("time_created")),
                "busy_at": _seconds(item.get("time_busy")),
                "idle_at": _seconds(item.get("time_idle")),
            }
        )
    return sessions


def read_sessions_api(timeout: float = 5.0) -> Optional[List[Dict[str, Any]]]:
    """The live sessions of OpenCode, read from its server.

    The counterpart of ``claude agents --json``: the machine interface
    OpenCode sanctions. It is the fallback for the database, and it is
    only asked when the database could not be read.
    """
    try:
        result = subprocess.run(
            ["opencode", "api", "GET", "/session"],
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
    items = data
    if isinstance(data, dict):
        items = data.get("data") or data.get("sessions") or []
    if not isinstance(items, list):
        return None
    sessions: List[Dict[str, Any]] = []
    now = time.time()
    for item in items:
        if not isinstance(item, dict):
            continue
        session_id = item.get("id") or item.get("sessionID")
        if not session_id:
            continue
        model = item.get("model")
        time_info = item.get("time") if isinstance(item.get("time"), dict) else {}
        tokens = item.get("tokens") if isinstance(item.get("tokens"), dict) else {}
        updated = _seconds(time_info.get("updated"))
        # The server does not say whether a session is busy. A session that
        # was touched a moment ago is working; one that has been quiet for
        # a while is not.
        working = bool(updated) and (now - updated) <= 60.0
        sessions.append(
            {
                "session_id": session_id,
                "parent_id": item.get("parentID") or item.get("parent_id"),
                "cwd": item.get("directory"),
                "title": item.get("title"),
                "agent": item.get("agent"),
                "model": model if isinstance(model, dict) else None,
                "tokens_total": _int(tokens.get("input"))
                + _int(tokens.get("output"))
                + _int(tokens.get("cache", {}).get("read") if isinstance(tokens.get("cache"), dict) else 0),
                "updated_at": updated,
                "created_at": _seconds(time_info.get("created")),
                "busy_at": updated if working else 0.0,
                "idle_at": 0.0 if working else updated,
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


def live_sessions(
    sessions: Optional[List[Dict[str, Any]]],
    *,
    now: Optional[float] = None,
    window_s: float = LIVE_WINDOW_S,
) -> Optional[List[Dict[str, Any]]]:
    """The sessions that are still going.

    OpenCode keeps every session it ever ran — this machine has hundreds
    of them — so the reader has to say which ones are alive.

    A session that is **working** is alive wherever it is: a long build
    does not write to the database, and the work is still going. A
    session that is **quiet** is alive only when it was touched a moment
    ago; an old one is history, and the pool shows now, not a museum.
    """
    if sessions is None:
        return None
    now = now if now is not None else time.time()
    live: List[Dict[str, Any]] = []
    for session in sessions:
        updated = float(session.get("updated_at") or 0.0)
        if is_busy(session) or (now - updated) <= window_s:
            live.append(session)
    return live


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


def reconcile(
    registry: "AgentRegistry",
    sessions: Optional[List[Dict[str, Any]]],
    *,
    now: Optional[float] = None,
) -> List["AgentState"]:
    """Merge what OpenCode knows into the registry.

    The same rule as the Claude Code reconciliation: the disk never undoes
    what a hook already knows, and an agent that is not in the pool is not
    brought back.
    """
    now = now if now is not None else time.time()
    changed: List[Any] = []

    live = live_sessions(sessions, now=now)
    if live is None:
        # Nothing is known: nothing is written, and nothing is taken away.
        return []

    # The parent of every session, so a subagent's parent can be named
    # the right way: a session or another subagent.
    parents = {
        str(item.get("session_id")): item.get("parent_id")
        for item in live
        if item.get("session_id")
    }

    for session in live:
        session_id = str(session.get("session_id") or "")
        if not session_id:
            continue
        parent_id = session.get("parent_id")
        agent_id = sub_agent_id(session_id) if parent_id else session_agent_id(session_id)
        disk_ts = float(session.get("updated_at") or 0.0)

        state = registry.get(agent_id)
        if state is not None and state.last_event_at >= disk_ts:
            continue

        working = is_busy(session)
        facts = {
            "id": session_id,
            "parent_id": parent_id,
            # The parent's own parent: it says whether the parent is a
            # session or another subagent.
            "parent_parent_id": parents.get(str(parent_id)) if parent_id else None,
            "directory": session.get("cwd"),
            "title": session.get("title"),
            "agent": session.get("agent"),
            "model": session.get("model"),
        }
        event = _session_event(
            facts,
            type="spawned",
            status=AgentStatus.WORKING if working else AgentStatus.IDLE,
            detail=session.get("cwd"),
            label=session.get("title"),
            extra={"tokens_total": session.get("tokens_total")},
        )
        # The reconciliation is a fact about the disk, not about the hook.
        event = replace(event, source="reconcile", ts=now)
        changed.extend(registry.apply(event))

    return changed
