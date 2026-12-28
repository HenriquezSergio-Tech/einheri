"""WebUI sessions, the `ein serve` runtime file, `ein ui`, and the MCP default origins."""

from __future__ import annotations

import json
import logging
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from einheri.cli import main as cli_main
from einheri.config import Settings
from einheri.main import _LoginTokenRedactor
from einheri.systemd import render_user_unit
from einheri.webui.runtime import (
    RuntimeFileError,
    read_runtime_file,
    remove_runtime_file,
    runtime_file,
    write_runtime_file,
)
from einheri.webui.session import (
    LOGIN_TOKEN_TTL_SECONDS,
    MAX_LOGIN_TOKENS,
    MAX_SESSIONS,
    SESSION_ABSOLUTE_SECONDS,
    SESSION_IDLE_SECONDS,
    SessionStore,
    cookie_name,
    csrf_valid,
)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def runtime_env(tmp_path: Path) -> dict[str, str]:
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    return {"XDG_RUNTIME_DIR": str(run), "HOME": str(tmp_path)}


# Session store


def test_login_tokens_are_single_use_and_expire():
    clock = Clock()
    store = SessionStore(clock)
    token = store.mint_login_token()
    assert store.exchange(token) is not None
    assert store.exchange(token) is None

    late = store.mint_login_token()
    clock.now += LOGIN_TOKEN_TTL_SECONDS
    assert store.exchange(late) is None
    assert store.exchange("") is None


def test_outstanding_login_tokens_are_capped():
    store = SessionStore(Clock())
    tokens = [store.mint_login_token() for _ in range(MAX_LOGIN_TOKENS + 1)]
    assert store.exchange(tokens[0]) is None
    assert store.exchange(tokens[-1]) is not None


def test_tokens_are_stored_only_as_digests():
    store = SessionStore(Clock())
    token = store.mint_login_token()
    session_id, session = store.exchange(store.mint_login_token())
    stored = repr(store._tokens) + repr(store._sessions)
    assert token not in stored
    assert session_id not in stored
    assert session.csrf_token != session_id


def test_sessions_expire_when_idle_or_too_old():
    clock = Clock()
    store = SessionStore(clock)
    idle_id, _ = store.exchange(store.mint_login_token())
    clock.now += SESSION_IDLE_SECONDS + 1
    assert store.lookup(idle_id) is None

    old_id, _ = store.exchange(store.mint_login_token())
    for _ in range(SESSION_ABSOLUTE_SECONDS // SESSION_IDLE_SECONDS + 1):
        clock.now += SESSION_IDLE_SECONDS - 1
        store.lookup(old_id)
    assert store.lookup(old_id) is None


def test_sessions_are_capped_least_recently_used_first():
    store = SessionStore(Clock())
    ids = [store.exchange(store.mint_login_token())[0] for _ in range(MAX_SESSIONS)]
    assert store.lookup(ids[0]) is not None  # now most recently used
    store.exchange(store.mint_login_token())
    assert store.lookup(ids[0]) is not None
    assert store.lookup(ids[1]) is None


def test_csrf_comparison_and_cookie_names():
    store = SessionStore(Clock())
    _session_id, session = store.exchange(store.mint_login_token())
    assert csrf_valid(session, session.csrf_token)
    assert not csrf_valid(session, None)
    assert not csrf_valid(session, "")
    assert not csrf_valid(session, session.csrf_token + "x")
    assert cookie_name("8090") == "einheri_session_8090"
    assert cookie_name(None) == "einheri_session_80"
    assert cookie_name("8090;evil") == "einheri_session_80"


# Runtime file (amendment B)


def test_runtime_file_is_private(runtime_env):
    path = write_runtime_file(8090, "secret", env=runtime_env)
    assert path == runtime_file(8090, runtime_env)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    data = read_runtime_file(8090, runtime_env)
    assert data == {"pid": os.getpid(), "port": 8090, "secret": "secret"}


def test_runtime_file_from_a_dead_process_is_replaced(runtime_env):
    stale_pid = _dead_pid()
    write_runtime_file(8090, "old-secret", pid=stale_pid, env=runtime_env)
    path = write_runtime_file(8090, "new-secret", env=runtime_env)
    assert json.loads(path.read_text()) == {
        "pid": os.getpid(),
        "port": 8090,
        "secret": "new-secret",
    }
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_runtime_file_of_a_live_process_is_an_error_naming_the_port(runtime_env):
    live_pid = os.getppid()
    write_runtime_file(8090, "theirs", pid=live_pid, env=runtime_env)
    with pytest.raises(RuntimeFileError) as error:
        write_runtime_file(8090, "mine", env=runtime_env)
    assert "port 8090" in str(error.value)
    assert f"pid {live_pid}" in str(error.value)
    assert read_runtime_file(8090, runtime_env)["secret"] == "theirs"


def test_runtime_file_replaces_a_link_without_touching_its_target(runtime_env, tmp_path):
    target = tmp_path / "victim.txt"
    target.write_text("keep me")
    path = runtime_file(8090, runtime_env)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    path.symlink_to(target)
    write_runtime_file(8090, "secret", env=runtime_env)
    assert not path.is_symlink()
    assert target.read_text() == "keep me"


def test_runtime_file_with_loose_permissions_is_refused(runtime_env):
    path = write_runtime_file(8090, "secret", env=runtime_env)
    path.chmod(0o644)
    with pytest.raises(RuntimeFileError, match="0600"):
        read_runtime_file(8090, runtime_env)


def test_runtime_file_is_removed_only_by_its_owner(runtime_env):
    path = write_runtime_file(8090, "secret", pid=os.getppid(), env=runtime_env)
    remove_runtime_file(path)
    assert path.exists()
    remove_runtime_file(path, pid=os.getppid())
    assert not path.exists()


def test_runtime_dir_falls_back_to_the_data_dir(tmp_path):
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(tmp_path / "data")}
    path = write_runtime_file(8090, "secret", env=env)
    assert path.parent == tmp_path / "data" / "einheri" / "run"
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def _serve_env(monkeypatch, tmp_path: Path, runtime_env: dict[str, str]) -> None:
    for key, value in runtime_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("EINHERI_DATABASE_PATH", str(tmp_path / "ai.db"))


def test_serve_refuses_to_start_when_a_live_server_owns_the_port(
    monkeypatch, tmp_path, runtime_env
):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    port = _free_port()
    write_runtime_file(port, "theirs", pid=os.getppid(), env=runtime_env)
    started = []
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: started.append(args))
    result = CliRunner().invoke(cli_main.app, ["serve", "--port", str(port)])
    assert result.exit_code == 1
    assert f"port {port}" in result.output
    assert str(runtime_file(port, runtime_env)) in result.output
    assert "If no Einheri server is running, delete this file." in result.output
    assert started == []


@pytest.mark.parametrize(
    ("sent", "returncode"),
    # uvicorn re-raises SIGTERM after a graceful shutdown. systemd counts death by SIGTERM
    # as a clean stop, and exit code 143 as a failure.
    [(signal.SIGTERM, -signal.SIGTERM), (signal.SIGINT, 0)],
)
def test_serve_removes_the_runtime_file_when_stopped_by_a_signal(
    monkeypatch, tmp_path, runtime_env, sent, returncode
):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    monkeypatch.delenv("EINHERI_CONFIG", raising=False)
    port = _free_port()
    log = tmp_path / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "einheri.cli.main", "serve", "--port", str(port)],
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        _wait_until_healthy(process, port, log)
        assert read_runtime_file(port, runtime_env)["pid"] == process.pid
        process.send_signal(sent)
        assert process.wait(timeout=10) == returncode, log.read_text()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert not runtime_file(port, runtime_env).exists()


def _wait_until_healthy(process: subprocess.Popen, port: int, log: Path) -> None:
    deadline = time.monotonic() + 15
    with httpx.Client(trust_env=False, timeout=1) as client:
        while time.monotonic() < deadline and process.poll() is None:
            try:
                client.get(f"http://127.0.0.1:{port}/health")
                return
            except httpx.TransportError:
                time.sleep(0.05)
    pytest.fail(f"ein serve did not start: {log.read_text()}")


def test_serve_replaces_a_stale_file_prints_a_login_url_and_cleans_up(
    monkeypatch, tmp_path, runtime_env
):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    port = _free_port()
    write_runtime_file(port, "stale", pid=_dead_pid(), env=runtime_env)
    seen = {}
    import uvicorn

    def fake_run(app, **kwargs):
        from einheri import main as app_module

        seen["file"] = read_runtime_file(port, runtime_env)
        seen["app"] = app
        seen["kwargs"] = kwargs
        seen["webui"] = app_module._serve_webui

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = CliRunner().invoke(cli_main.app, ["serve", "--port", str(port)])
    assert result.exit_code == 0, result.output
    assert seen["file"]["pid"] == os.getpid()
    assert seen["file"]["secret"] != "stale"
    assert seen["kwargs"]["port"] == port
    # Must stay below TimeoutStopSec in the systemd unit, or systemd kills the server first.
    assert seen["kwargs"]["timeout_graceful_shutdown"] == 10
    assert "TimeoutStopSec=20s" in render_user_unit()
    assert seen["app"] == "einheri.main:create_app"
    assert seen["webui"].secret == seen["file"]["secret"]
    assert not runtime_file(port, runtime_env).exists()
    # Assets may or may not be built in a dev checkout; either way serve says so.
    assert f"webui: http://127.0.0.1:{port}/ui/?token=" in result.output or (
        "webui: assets not built" in result.output
    )


# `ein ui`


def test_ein_ui_posts_the_secret_and_prints_the_url(monkeypatch, tmp_path, runtime_env):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    write_runtime_file(8123, "the-secret", env=runtime_env)
    calls = []

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"login_url": "http://127.0.0.1:8123/ui/?token=abc", "expires_in": 600}

    def fake_post(url, headers, timeout):
        calls.append((url, headers))
        return Response()

    import httpx

    monkeypatch.setattr(httpx, "post", fake_post)
    result = CliRunner().invoke(cli_main.app, ["ui", "--port", "8123"])
    assert result.exit_code == 0, result.output
    assert "http://127.0.0.1:8123/ui/?token=abc" in result.output
    assert calls == [
        (
            "http://127.0.0.1:8123/ui/api/login-token",
            {"authorization": "Bearer the-secret"},
        )
    ]
    assert "origin" not in {key.lower() for key in calls[0][1]}


def test_ein_ui_without_a_running_server_explains(monkeypatch, tmp_path, runtime_env):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    result = CliRunner().invoke(cli_main.app, ["ui", "--port", "8124"])
    assert result.exit_code == 1
    assert "ein serve" in result.output


def test_ein_ui_refuses_non_loopback_hosts(monkeypatch, tmp_path, runtime_env):
    _serve_env(monkeypatch, tmp_path, runtime_env)
    result = CliRunner().invoke(cli_main.app, ["ui", "--host", "example.com"])
    assert result.exit_code == 2


# Access log


def test_login_tokens_are_redacted_from_the_access_log():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/ui/?token=SECRET-token_1&x=1", "1.1", 303),
        None,
    )
    assert _LoginTokenRedactor().filter(record)
    assert "SECRET" not in record.getMessage()
    assert "/ui/?token=[redacted]&x=1" in record.getMessage()


def test_webui_is_enabled_by_default():
    assert Settings().webui.enabled is True
