"""The stable internal event model.

This is the contract a future stadium / office project depends on. It must
never mention a pool, a lane, a lounger or a gate.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class AgentKind(str, Enum):
    SESSION = "session"  # a top-level Claude Code session
    SUBAGENT = "subagent"  # spawned through the Agent tool
    MCP = "mcp"  # an MCP server
    WORKFLOW = "workflow"  # workflow / background task


class AgentStatus(str, Enum):
    IDLE = "idle"  # exists, not working
    WORKING = "working"  # actively working
    FINISHED = "finished"  # just completed its turn (transient)
    LEAVING = "leaving"  # removed upstream, walking out (transient)
    REMOVED = "removed"  # gone from the scene


@dataclass(frozen=True)
class AgentEvent:
    """One normalised observation about one agent."""

    event_id: str
    ts: float
    type: str  # spawned | started | finished | removed | note | facts | alive
    agent_id: str
    kind: AgentKind
    session_id: Optional[str]
    parent_id: Optional[str]
    status: AgentStatus
    # None means the event does not name the agent. The registry keeps the
    # name it has, or a placeholder for the kind when it has none yet.
    label: Optional[str] = None
    detail: Optional[str] = None
    tool_name: Optional[str] = None
    tool_use_id: Optional[str] = None
    subagent_type: Optional[str] = None
    # The folder the agent works in. Only the events that know it set it;
    # a subagent's events do not, and the registry takes the parent's.
    cwd: Optional[str] = None
    # The task the agent was given (the Agent tool's description, the
    # transcript's, or a background task's). Only these sources set it.
    description: Optional[str] = None
    # The last thing the person asked the session, from UserPromptSubmit.
    prompt: Optional[str] = None
    # What the agent is doing right now, in a few words ("Bash: npm test").
    activity: Optional[str] = None
    # The model the agent runs on ("claude-opus-5-5"). The payload of a
    # session start carries it, and the transcript of a running session
    # carries it again when the model changes.
    model: Optional[str] = None
    # The reasoning effort the agent runs on ("medium", "high").
    effort: Optional[str] = None
    # The tokens of the last turn: what went in (the context and the
    # cache) and what came out.
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    # The tokens the agent has used in all.
    tokens_total: Optional[int] = None
    source: str = "hook"  # hook | reconcile | transcript
    # The tool the agent runs on: "claude-code" or "opencode". It is a fact
    # about the agent like the model or the folder, and it never changes
    # for an agent: an agent belongs to the tool it was born from.
    harness: str = "claude-code"
    raw: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def new(**kwargs: Any) -> "AgentEvent":
        kwargs.setdefault("event_id", uuid.uuid4().hex)
        kwargs.setdefault("ts", time.time())
        return AgentEvent(**kwargs)


@dataclass(frozen=True)
class SessionEvent:
    """A session-level observation that is not tied to a single agent."""

    event_id: str
    ts: float
    type: str  # session_started | session_ended | prompt | notification | permission
    session_id: str
    detail: Optional[str] = None
    source: str = "hook"
    # The tool the session runs on: "claude-code" or "opencode".
    harness: str = "claude-code"
    raw: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def new(**kwargs: Any) -> "SessionEvent":
        kwargs.setdefault("event_id", uuid.uuid4().hex)
        kwargs.setdefault("ts", time.time())
        return SessionEvent(**kwargs)
