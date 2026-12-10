"""The script that starts the backend.

The Claude Code plugin runs it on ``SessionStart`` and hands its own hook
payload over. The OpenCode plugin runs it too, but it has no payload: it
only wants the backend to be there. The two must not be mixed up — a
Claude Code hook delivered out of the OpenCode plugin would put a
phantom session with no id into the pool.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import List

SCRIPT = Path(__file__).resolve().parents[1] / "plugin/agentpool/scripts/agentpool-ensure-server.sh"


class _Recorder(BaseHTTPRequestHandler):
    """A backend that answers the health line and remembers what it got."""

    received: List[str] = []

    def do_GET(self) -> None:  # noqa: N802 - the name is the http.server one
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def do_POST(self) -> None:  # noqa: N802 - the name is the http.server one
        length = int(self.headers.get("content-length") or 0)
        self.rfile.read(length)
        type(self).received.append(self.path)
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *args) -> None:
        return


def _server() -> tuple:
    """A recorder on a free port, and the thread that serves it."""
    _Recorder.received = []
    server = HTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _run(port: int, env_extra: dict, payload: str = "", root: str = "") -> None:
    """Run the script the way a plugin runs it."""
    env = dict(os.environ)
    env["AGENTPOOL_PORT"] = str(port)
    # A root without a backend in it: the script must not find a project
    # to start, and it must not fall back to the one of this machine.
    env["AGENTPOOL_ROOT"] = root
    env.update(env_extra)
    subprocess.run(
        ["bash", str(SCRIPT)],
        input=payload.encode(),
        capture_output=True,
        timeout=30,
        env=env,
        check=False,
    )


def test_the_script_starts_the_backend_and_delivers_the_hook(tmp_path) -> None:
    """The way the Claude Code plugin uses it: the payload goes over."""
    server, _ = _server()
    try:
        _run(
            server.server_port,
            {},
            '{"hook_event_name": "SessionStart"}',
            root=str(tmp_path),
        )
        assert "/hooks/SessionStart" in _Recorder.received
    finally:
        server.shutdown()


def test_the_script_delivers_nothing_when_it_is_only_asked_to_start(tmp_path) -> None:
    """The way the OpenCode plugin uses it: no payload, no hook."""
    server, _ = _server()
    try:
        _run(
            server.server_port,
            {"AGENTPOOL_ONLY_START": "1"},
            "",
            root=str(tmp_path),
        )
        assert _Recorder.received == []
    finally:
        server.shutdown()


def test_the_script_never_breaks_the_session(tmp_path) -> None:
    """A backend that is not there is not an error: the script exits 0."""
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        input=b"",
        capture_output=True,
        timeout=30,
        env={
            **os.environ,
            "AGENTPOOL_PORT": "1",
            "AGENTPOOL_ROOT": str(tmp_path),
            "AGENTPOOL_ONLY_START": "1",
        },
        check=False,
    )
    assert result.returncode == 0
