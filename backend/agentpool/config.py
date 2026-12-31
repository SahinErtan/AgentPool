"""Runtime configuration for the AgentPool backend."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _claude_dirs(default: Path) -> Tuple[Path, ...]:
    """The Claude Code homes to read from the start.

    ``AGENTPOOL_CLAUDE_DIR`` may name several, separated like the entries of
    ``PATH``. Without it the default home is read, and the one the backend was
    started from when that session had a home of its own.
    """
    raw = os.environ.get("AGENTPOOL_CLAUDE_DIR")
    if raw:
        named = [part for part in raw.split(os.pathsep) if part.strip()]
    else:
        named = [str(default), os.environ.get("CLAUDE_CONFIG_DIR", "")]
    homes = [Path(part.strip()).expanduser() for part in named if part.strip()]
    return tuple(dict.fromkeys(homes)) or (default,)


@dataclass(frozen=True)
class Settings:
    """Everything the backend needs, overridable through ``AGENTPOOL_*`` env vars."""

    port: int = 38000
    host: str = "127.0.0.1"
    scene: str = "pool"
    claude_dir: Path = Path.home() / ".claude"
    #: The other Claude Code homes to read. The hooks teach the backend about
    #: more of them while it runs (``bridge/homes.py``).
    more_claude_dirs: Tuple[Path, ...] = ()
    #: The database OpenCode keeps its sessions in. It is the counterpart
    #: of the folder Claude Code writes its sessions to, and it is read
    #: only when it is there.
    opencode_db: Path = (
        Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    )
    state_dir: Path = Path.home() / ".local" / "state" / "agentpool"
    frontend_dist: Path = REPO_ROOT / "frontend" / "dist"
    idle_ttl_s: float = 90.0
    session_ttl_s: float = 900.0
    exit_grace_s: float = 15.0
    journal_enabled: bool = True
    journal_keep_days: int = 7
    #: The shared token the local port asks for. Empty means the port is
    #: open to the machine, which is the old behaviour.
    token: str = ""
    #: Tell the user with a desktop notification when an agent finishes.
    notify: bool = True
    #: How much of the journal is put back into the pool at boot. The
    #: journal keeps a week; the pool is for now, not for the archive.
    journal_replay_window_s: float = 900.0

    @classmethod
    def from_env(cls) -> "Settings":
        defaults = cls()
        claude_dir, *more_claude_dirs = _claude_dirs(defaults.claude_dir)
        return cls(
            port=_env_int("AGENTPOOL_PORT", defaults.port),
            host=os.environ.get("AGENTPOOL_HOST", defaults.host),
            scene=os.environ.get("AGENTPOOL_SCENE", defaults.scene),
            claude_dir=claude_dir,
            more_claude_dirs=tuple(more_claude_dirs),
            opencode_db=Path(
                os.environ.get("AGENTPOOL_OPENCODE_DB", str(defaults.opencode_db))
            ).expanduser(),
            state_dir=Path(
                os.environ.get("AGENTPOOL_STATE_DIR", str(defaults.state_dir))
            ).expanduser(),
            frontend_dist=Path(
                os.environ.get("AGENTPOOL_FRONTEND_DIST", str(defaults.frontend_dist))
            ).expanduser(),
            idle_ttl_s=_env_float("AGENTPOOL_IDLE_TTL_S", defaults.idle_ttl_s),
            session_ttl_s=_env_float("AGENTPOOL_SESSION_TTL_S", defaults.session_ttl_s),
            exit_grace_s=_env_float("AGENTPOOL_EXIT_GRACE_S", defaults.exit_grace_s),
            journal_enabled=_env_bool("AGENTPOOL_JOURNAL", defaults.journal_enabled),
            journal_keep_days=_env_int(
                "AGENTPOOL_JOURNAL_KEEP_DAYS", defaults.journal_keep_days
            ),
            token=os.environ.get("AGENTPOOL_TOKEN", defaults.token).strip(),
            notify=_env_bool("AGENTPOOL_NOTIFY", defaults.notify),
            journal_replay_window_s=_env_float(
                "AGENTPOOL_JOURNAL_REPLAY_WINDOW_S", defaults.journal_replay_window_s
            ),
        )
