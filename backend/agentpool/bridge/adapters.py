"""The sources the bridge can read.

A source is the tool the agents run on: Claude Code, OpenCode, and
whatever comes next. The bridge is **scene-agnostic** — it knows nothing
about lanes, loungers or gates — and this module makes it
**source-agnostic** as well: the scene sees one model of agents, and the
sources fill it.

The contract is small on purpose:

- ``name`` — what the pool calls the source;
- ``session_agent_id`` / ``sub_agent_id`` — how an id of that source
  becomes an id of the pool. The namespaces must not meet: a session of
  one tool never collides with a session of the other;
- ``normalize`` — a payload in, events out. A **pure** function;
- ``reconcile`` — what the source knows on disk, merged into the
  registry.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Protocol

from . import opencode
from .normalizer import normalize as normalize_claude_code


class SourceAdapter(Protocol):
    """What every source must be able to do."""

    name: str

    def session_agent_id(self, session_id: str) -> str:
        """The pool id of a session of this source."""

    def sub_agent_id(self, session_id: str) -> str:
        """The pool id of a subagent of this source."""

    def normalize(self, payload: Dict[str, Any]) -> List[Any]:
        """The events a payload of this source means."""

    def reconcile(
        self,
        registry: Any,
        now: Optional[float] = None,
        db_path: Optional[Any] = None,
    ) -> List[Any]:
        """The agents this source knows about, merged into the registry."""


class ClaudeCodeAdapter:
    """Claude Code, the source the bridge was written for.

    The normaliser and the readers are the ones that already work. This
    class only gives them the shape every source has.
    """

    name = "claude-code"

    def session_agent_id(self, session_id: str) -> str:
        return f"session:{session_id}"

    def sub_agent_id(self, session_id: str) -> str:
        return f"sub:{session_id}"

    def normalize(self, payload: Dict[str, Any]) -> List[Any]:
        return normalize_claude_code(payload)

    def reconcile(
        self,
        registry: Any,
        now: Optional[float] = None,
        db_path: Optional[Any] = None,
    ) -> List[Any]:
        # The Claude Code reconciliation needs the folder Claude Code
        # writes to, and it is done by the reconciler itself.
        return []


class OpenCodeAdapter:
    """OpenCode, the second source."""

    name = "opencode"

    def session_agent_id(self, session_id: str) -> str:
        return opencode.session_agent_id(session_id)

    def sub_agent_id(self, session_id: str) -> str:
        return opencode.sub_agent_id(session_id)

    def normalize(self, payload: Dict[str, Any]) -> List[Any]:
        return opencode.normalize(payload)

    def reconcile(
        self,
        registry: Any,
        now: Optional[float] = None,
        db_path: Optional[Any] = None,
    ) -> List[Any]:
        sessions = opencode.read_all_sessions(db_path)
        return opencode.reconcile(registry, sessions, now=now)


#: Every source the bridge knows, by name. The name is what a delivery
#: says it comes from.
ADAPTERS: Dict[str, SourceAdapter] = {
    ClaudeCodeAdapter.name: ClaudeCodeAdapter(),
    OpenCodeAdapter.name: OpenCodeAdapter(),
}


def adapter_for(name: str) -> Optional[SourceAdapter]:
    """The source of that name, when the bridge knows it."""
    return ADAPTERS.get(name)
