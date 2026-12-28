"""The browser WebUI served by ``ein serve`` at /ui/.

The built assets live in ``static/`` (produced by ``npm run build`` in ``webui/`` and
shipped in the wheel through hatch ``artifacts``). See docs/architecture/webui.md.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from einheri.webui.session import SessionStore


def default_static_dir() -> Path:
    return Path(str(resources.files("einheri.webui") / "static"))


def assets_built(static_dir: Path) -> bool:
    return (static_dir / "index.html").is_file()


@dataclass
class WebUIState:
    """Per-process WebUI state: sessions, assets and the `ein ui` secret."""

    sessions: SessionStore = field(default_factory=SessionStore)
    static_dir: Path = field(default_factory=default_static_dir)
    # Presented by `ein ui` as a bearer token; None disables POST /ui/api/login-token.
    secret: str | None = None
    # Set by `ein serve` to remove its runtime file; the app lifespan calls it on shutdown.
    on_shutdown: Callable[[], None] | None = None

    @classmethod
    def for_serve(cls, static_dir: Path | None = None) -> WebUIState:
        return cls(
            sessions=SessionStore(),
            static_dir=static_dir or default_static_dir(),
            secret=secrets.token_urlsafe(32),
        )

    @property
    def built(self) -> bool:
        return assets_built(self.static_dir)


def login_url(host_header: str, token: str) -> str:
    return f"http://{host_header}/ui/?token={token}"


CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
    "object-src 'none'"
)


def is_ui_path(path: str) -> bool:
    return path in {"/", "/ui"} or path.startswith("/ui/")
