from __future__ import annotations


def render_user_unit(
    *,
    host: str = "127.0.0.1",
    port: int = 8090,
    executable: str = "%h/.local/bin/ein",
) -> str:
    return f"""[Unit]
Description=Einheri local-first AI runtime
Documentation=https://github.com/HenriquezSergio-Tech/einheri
After=network-online.target

[Service]
Type=simple
ExecStart={executable} serve --host {host} --port {port}
Restart=on-failure
RestartSec=5s
KillSignal=SIGTERM
TimeoutStopSec=20s

[Install]
WantedBy=default.target
"""
