"""The folders Claude Code keeps its state in.

There may be more than one. ``CLAUDE_CONFIG_DIR`` gives a session a folder of
its own, and one machine can run a work account from ``~/.claude`` and a
personal one from another folder at the same time. The hooks of both arrive
here, so the reconciler has to read both disks: a reader that knows only one
of them takes every session of the other for gone, and throws it out while it
is working.

Nobody has to list the folders. Every hook carries the path of its transcript,
``<home>/projects/<project>/<session>.jsonl``, so a home is learned from the
first hook that comes from it — and remembered on disk, because after a
restart the reconciler runs before the next hook arrives.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Iterable, List, Optional, Tuple, Union

log = logging.getLogger("agentpool.homes")

#: More homes than this is not a machine, it is a mistake.
MAX_HOMES = 8

Homes = Union[Path, Iterable[Path]]


def as_homes(value: Homes) -> Tuple[Path, ...]:
    """One folder or several, always as several."""
    return (value,) if isinstance(value, Path) else tuple(value)


def home_of(payload: Any) -> Optional[Path]:
    """The home a hook payload comes from, read from its transcript path."""
    if not isinstance(payload, dict):
        return None
    transcript = payload.get("transcript_path")
    if not isinstance(transcript, str) or not transcript:
        return None
    projects = Path(transcript).parent.parent
    if projects.name != "projects" or not projects.is_absolute():
        return None
    return projects.parent


class ClaudeHomes:
    """The homes that are known, the configured ones first."""

    def __init__(self, homes: Homes, memory: Optional[Path] = None) -> None:
        self._memory = memory
        self._homes: List[Path] = []
        for home in (*as_homes(homes), *self._remembered()):
            if home not in self._homes:
                self._homes.append(home)

    def all(self) -> Tuple[Path, ...]:
        """Every known home, as a copy the reconciler thread may walk."""
        return tuple(self._homes)

    def learn(self, payload: Any) -> bool:
        """Take the home of a hook in. True when it was a new one."""
        home = home_of(payload)
        if home is None or home in self._homes or len(self._homes) >= MAX_HOMES:
            return False
        # A hook may come from a container whose folders are not on this
        # disk. There is nothing to read there.
        if not (home / "projects").is_dir():
            return False
        self._homes.append(home)
        log.info("Claude Code also keeps its state in %s", home)
        self._remember()
        return True

    def _remembered(self) -> List[Path]:
        if self._memory is None:
            return []
        try:
            data = json.loads(self._memory.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        homes = [Path(item) for item in data if isinstance(item, str)]
        return [home for home in homes if (home / "projects").is_dir()][:MAX_HOMES]

    def _remember(self) -> None:
        if self._memory is None:
            return
        try:
            self._memory.parent.mkdir(parents=True, exist_ok=True)
            self._memory.write_text(
                json.dumps([str(home) for home in self._homes]), encoding="utf-8"
            )
        except OSError:
            # It is learned again from the next hook.
            log.warning("the Claude Code homes could not be written down")
