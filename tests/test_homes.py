"""Claude Code in more than one folder.

Measured on a machine with a work account in ``~/.claude`` and a personal one
in a folder of its own: every session of the second was thrown out of the pool
thirty seconds after it came in, while it was working.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from agentpool.bridge.events import AgentEvent, AgentKind, AgentStatus
from agentpool.bridge.homes import ClaudeHomes, home_of
from agentpool.bridge.reconcile import gone_agents, reconcile
from agentpool.bridge.registry import AgentRegistry
from agentpool.bridge.sources import _cli_environment
from agentpool.config import Settings


def make_home(path: Path, session_id: str | None = None) -> Path:
    (path / "projects").mkdir(parents=True)
    (path / "sessions").mkdir()
    if session_id:
        (path / "sessions" / "1.json").write_text(
            json.dumps(
                {
                    "sessionId": session_id,
                    "cwd": "/home/user/project",
                    "status": "busy",
                    "updatedAt": time.time() * 1000,
                }
            ),
            encoding="utf-8",
        )
    return path


def hook_from(home: Path, session_id: str = "s1") -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": session_id,
        "transcript_path": str(home / "projects" / "-home-project" / f"{session_id}.jsonl"),
    }


def test_the_home_is_read_from_the_transcript_path() -> None:
    assert home_of(hook_from(Path("/home/user/personal"))) == Path("/home/user/personal")
    assert home_of({}) is None
    assert home_of({"transcript_path": "/tmp/somewhere/else.jsonl"}) is None
    assert home_of({"transcript_path": "projects/x/s1.jsonl"}) is None
    assert home_of("not a payload") is None


def test_the_sessions_of_every_home_are_brought_in_and_kept(tmp_path: Path) -> None:
    work = make_home(tmp_path / "work", "s-work")
    personal = make_home(tmp_path / "personal", "s-personal")
    registry = AgentRegistry()

    reconcile(registry, (work, personal), use_cli=False)

    assert {state.id for state in registry.snapshot()} == {
        "session:s-work",
        "session:s-personal",
    }
    # One home alone does not know the session of the other: this is how
    # the pool used to lose them.
    assert gone_agents(registry, work, use_cli=False) == ["session:s-personal"]
    assert gone_agents(registry, (work, personal), use_cli=False) == []


def test_a_home_is_learned_from_its_first_hook_and_remembered(tmp_path: Path) -> None:
    work = make_home(tmp_path / "work")
    personal = make_home(tmp_path / "personal")
    memory = tmp_path / "state" / "homes.json"
    homes = ClaudeHomes(work, memory=memory)

    assert homes.learn(hook_from(personal)) is True
    assert homes.learn(hook_from(personal)) is False
    assert homes.all() == (work, personal)
    # The reconciler runs at boot, before any hook arrives.
    assert ClaudeHomes(work, memory=memory).all() == (work, personal)


def test_a_home_that_is_not_on_this_disk_is_not_learned(tmp_path: Path) -> None:
    """A hook may come from a container, whose folders are its own."""
    homes = ClaudeHomes(tmp_path / "work", memory=tmp_path / "homes.json")
    assert homes.learn(hook_from(tmp_path / "in-a-container")) is False
    assert homes.all() == (tmp_path / "work",)


def test_a_broken_memory_is_no_memory(tmp_path: Path) -> None:
    memory = tmp_path / "homes.json"
    memory.write_text("{not json", encoding="utf-8")
    assert ClaudeHomes(tmp_path, memory=memory).all() == (tmp_path,)


def test_a_session_that_comes_in_while_the_disk_is_read_is_not_gone(
    tmp_path: Path, monkeypatch
) -> None:
    """Reading the disk takes seconds, and the hooks do not wait for it."""
    import agentpool.bridge.reconcile as reconcile_module

    registry = AgentRegistry()

    def slow_cli(home=None):
        registry.apply(
            AgentEvent.new(
                type="spawned",
                agent_id="session:just-came",
                kind=AgentKind.SESSION,
                session_id="just-came",
                parent_id=None,
                status=AgentStatus.IDLE,
            )
        )
        return []

    monkeypatch.setattr(reconcile_module, "read_agents_cli", slow_cli)
    assert gone_agents(registry, tmp_path) == []


def test_the_homes_come_from_the_environment(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AGENTPOOL_CLAUDE_DIR", raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
    settings = Settings.from_env()
    assert settings.claude_dir == Path.home() / ".claude"
    assert settings.more_claude_dirs == (tmp_path / "personal",)

    # Folders that are named are the ones that are meant.
    monkeypatch.setenv("AGENTPOOL_CLAUDE_DIR", f"{tmp_path / 'a'}:{tmp_path / 'b'}")
    settings = Settings.from_env()
    assert settings.claude_dir == tmp_path / "a"
    assert settings.more_claude_dirs == (tmp_path / "b",)


def test_the_cli_is_asked_about_the_home_that_is_meant(monkeypatch, tmp_path: Path) -> None:
    """The backend inherits the folder of the session that started it."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/somewhere/else")
    assert _cli_environment(tmp_path)["CLAUDE_CONFIG_DIR"] == str(tmp_path)
    assert "CLAUDE_CONFIG_DIR" not in _cli_environment(Path.home() / ".claude")
