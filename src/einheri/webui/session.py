"""Browser sessions for the WebUI.

Everything here lives in process memory and ends when the server stops:

- Login tokens are single use, expire after ``LOGIN_TOKEN_TTL_SECONDS`` and are kept only
  as SHA-256 digests.
- A session is created by exchanging a login token. Its id travels in an HttpOnly,
  SameSite=Strict cookie; its CSRF token is read by the UI from ``/ui/api/session`` and
  sent back in the ``X-Einheri-CSRF`` header on state-changing requests.

See docs/architecture/webui.md, section 3.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

LOGIN_TOKEN_TTL_SECONDS = 10 * 60
SESSION_IDLE_SECONDS = 12 * 60 * 60
SESSION_ABSOLUTE_SECONDS = 7 * 24 * 60 * 60
MAX_LOGIN_TOKENS = 8
MAX_SESSIONS = 16
CSRF_HEADER = "x-einheri-csrf"
COOKIE_PREFIX = "einheri_session_"


@dataclass
class BrowserSession:
    csrf_token: str
    created_at: float
    last_seen: float


def cookie_name(port: str | None) -> str:
    """Session cookie name for a server port. Cookies ignore ports, names do not."""
    clean = port if port and port.isdigit() else "80"
    return f"{COOKIE_PREFIX}{clean}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SessionStore:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, float] = OrderedDict()
        self._sessions: OrderedDict[str, BrowserSession] = OrderedDict()

    def mint_login_token(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._drop_expired_tokens()
            self._tokens[_digest(token)] = self._clock() + LOGIN_TOKEN_TTL_SECONDS
            while len(self._tokens) > MAX_LOGIN_TOKENS:
                self._tokens.popitem(last=False)
        return token

    def exchange(self, token: str) -> tuple[str, BrowserSession] | None:
        """Consume a login token and open a session. Returns (session id, session)."""
        if not token:
            return None
        with self._lock:
            expires = self._tokens.pop(_digest(token), None)
            if expires is None or expires <= self._clock():
                return None
            session_id = secrets.token_urlsafe(32)
            now = self._clock()
            session = BrowserSession(
                csrf_token=secrets.token_urlsafe(32), created_at=now, last_seen=now
            )
            self._sessions[_digest(session_id)] = session
            while len(self._sessions) > MAX_SESSIONS:
                self._sessions.popitem(last=False)
            return session_id, session

    def lookup(self, session_id: str | None) -> BrowserSession | None:
        if not session_id:
            return None
        key = _digest(session_id)
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            now = self._clock()
            if (
                now - session.last_seen > SESSION_IDLE_SECONDS
                or now - session.created_at > SESSION_ABSOLUTE_SECONDS
            ):
                del self._sessions[key]
                return None
            session.last_seen = now
            self._sessions.move_to_end(key)
            return session

    def end(self, session_id: str | None) -> bool:
        if not session_id:
            return False
        with self._lock:
            return self._sessions.pop(_digest(session_id), None) is not None

    def _drop_expired_tokens(self) -> None:
        now = self._clock()
        for key in [key for key, expires in self._tokens.items() if expires <= now]:
            del self._tokens[key]


def csrf_valid(session: BrowserSession, value: str | None) -> bool:
    return bool(value) and hmac.compare_digest(session.csrf_token, value or "")
