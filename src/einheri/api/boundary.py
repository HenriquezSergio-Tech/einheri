"""Request boundary for the native HTTP API.

Applied app-wide by ``einheri.main`` as HTTP middleware, so it covers every route,
including /health, /ready, /metrics, the OpenAPI pages and unknown paths. It rejects:

- a Host header that is not loopback (127.0.0.1, localhost, ::1, any port) or listed
  in ``api.allowed_hosts`` / EINHERI_API_ALLOWED_HOSTS,
- any request carrying an Origin header that is not listed in ``api.allowed_origins`` /
  EINHERI_API_ALLOWED_ORIGINS (there is no browser origin by default),
- POST, PUT and PATCH requests that carry a body whose Content-Type is not JSON,
  independent of the installed FastAPI version's own content-type strictness,
- any request with ``Sec-Fetch-Site: cross-site``, top-level navigations included.

Browser requests (any request carrying Origin or a Sec-Fetch-* header) that are not from
an allowlisted origin are further limited, except for the WebUI page, its login link and
its static assets (``GET /``, ``/ui``, ``/ui/`` and ``/ui/assets/*``). They need:

- Einheri's own origin when they carry one (``http://`` plus the loopback Host),
- a ``Sec-Fetch-Site`` other than ``same-site`` (another port on the same loopback host),
- a valid WebUI session cookie, for every method,
- a valid ``X-Einheri-CSRF`` header on POST, PUT, PATCH and DELETE,
- a method and path inside the WebUI browser scope (``BROWSER_SCOPE``).

Non-browser clients (curl, the SDK, the CLI, server-to-server callers) send neither
Origin nor Sec-Fetch-* headers and are unaffected when they address the API by a
loopback or allowed host. See docs/architecture/webui.md, section 3.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from email.message import Message

from fastapi import Request

from einheri.config import Settings
from einheri.orchestration.service import OrchestrationError
from einheri.webui.session import (
    CSRF_HEADER,
    BrowserSession,
    SessionStore,
    cookie_name,
    csrf_valid,
)

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
JSON_METHODS = {"POST", "PATCH", "PUT"}
STATE_CHANGING_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
ANY_PORT = "*"

# Paths a browser may load without a session: the page, its login link and its assets.
BROWSER_EXEMPT = re.compile(r"^/(ui/?|ui/assets/[^?#]+)?$")
_ID = r"[^/]+"
# What a WebUI browser session may reach in 8B. 8C and 8D widen this with their UIs.
BROWSER_SCOPE: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (method, re.compile(f"^{pattern}$"))
    for method, pattern in (
        ("GET", "/health"),
        ("GET", "/ready"),
        ("GET", "/v1/models"),
        ("GET", "/ui/api/session"),
        ("POST", "/ui/api/logout"),
        ("GET", "/v1/conversations"),
        ("POST", "/v1/conversations"),
        ("GET", f"/v1/conversations/{_ID}"),
        ("PATCH", f"/v1/conversations/{_ID}"),
        ("DELETE", f"/v1/conversations/{_ID}"),
        ("GET", f"/v1/conversations/{_ID}/messages"),
        ("POST", f"/v1/conversations/{_ID}/messages"),
        ("POST", f"/v1/conversations/{_ID}/cancel"),
    )
)


@dataclass(frozen=True)
class BoundaryResult:
    violation: OrchestrationError | None = None
    # Set when the request was admitted on the strength of a WebUI browser session.
    session: BrowserSession | None = None


def boundary_violation(
    method: str,
    headers: Mapping[str, str],
    settings: Settings,
) -> OrchestrationError | None:
    """Return the rejection for a request, or None when it may proceed.

    This form knows no WebUI sessions: own-origin and browser requests are judged as if
    the WebUI were disabled.
    """
    return check_request(method, "/", headers, {}, settings, None).violation


def check_request(
    method: str,
    path: str,
    headers: Mapping[str, str],
    cookies: Mapping[str, str],
    settings: Settings,
    sessions: SessionStore | None,
) -> BoundaryResult:
    """Apply every boundary check to one request."""
    method = method.upper()
    host_header = headers.get("host", "")
    if not host_allowed(host_header, settings.api.allowed_hosts):
        return _result("host", "Request Host is not allowed.")

    fetch_site = (headers.get("sec-fetch-site") or "").strip().lower()
    origin = headers.get("origin")
    allowlisted = origin is not None and origin_allowed(origin, settings.api.allowed_origins)
    if fetch_site == "cross-site" and not allowlisted:
        # An operator-allowlisted Origin is cross-site by definition; anything else that is
        # cross-site (navigations carry no Origin, unlisted origins) is rejected.
        return _result("fetch_site", "Cross-site requests are not allowed.")

    if origin is None and fetch_site == "same-origin":
        # A same-origin page served through an allowlisted public name (a reverse proxy).
        # Only Sec-Fetch-Site: same-origin qualifies; anything else takes the browser rules.
        allowlisted = any(
            origin_allowed(f"{scheme}://{host_header}", settings.api.allowed_origins)
            for scheme in ("http", "https")
        )
    browser = origin is not None or any(name.lower().startswith("sec-fetch-") for name in headers)
    exempt = method in {"GET", "HEAD"} and BROWSER_EXEMPT.match(path) is not None

    session: BrowserSession | None = None
    if browser and not allowlisted:
        if sessions is not None:
            session = sessions.lookup(cookies.get(cookie_name(split_host(host_header)[1])))
        if origin is not None and (
            sessions is None
            or not is_own_origin(origin, host_header)
            or (session is None and not exempt)
        ):
            # Unlisted origins, and Einheri's own origin without a session.
            return _result("origin", "Cross-origin requests are not allowed.")
        if exempt:
            session = None
        else:
            if fetch_site == "same-site":
                return _result("fetch_site", "Requests from other local sites are not allowed.")
            if session is None:
                return _result("session", "A WebUI session is required.")
            if method in STATE_CHANGING_METHODS and not csrf_valid(
                session, headers.get(CSRF_HEADER)
            ):
                return _result("csrf", "A valid X-Einheri-CSRF header is required.")
            if not in_browser_scope(method, path):
                return _result("browser_scope", "This route is not available to the WebUI.")

    if (
        method in JSON_METHODS
        and has_body(headers)
        and not is_json_content_type(headers.get("content-type"))
    ):
        return _result("content_type", "Request body must be application/json.")
    return BoundaryResult(session=session)


async def require_api_boundary(request: Request) -> None:
    """Route dependency form of the boundary, for routers that declare it explicitly."""
    webui = getattr(request.app.state, "webui", None)
    result = check_request(
        request.method,
        request.url.path,
        request.headers,
        request.cookies,
        request.app.state.settings,
        webui.sessions if webui is not None else None,
    )
    if result.violation is not None:
        raise result.violation


def host_allowed(host_header: str, allowed_hosts: list[str]) -> bool:
    host, port = split_host(host_header)
    if not host:
        return False
    if host in LOOPBACK_HOSTS:
        return True
    for entry in allowed_hosts:
        allowed_host, allowed_port = split_host(entry)
        if allowed_host != host:
            continue
        if allowed_port is None or allowed_port in (ANY_PORT, port):
            return True
    return False


def in_browser_scope(method: str, path: str) -> bool:
    return any(method == allowed and pattern.match(path) for allowed, pattern in BROWSER_SCOPE)


def is_own_origin(origin: str, host_header: str) -> bool:
    """True when Origin is exactly ``http://`` + the Host, and the Host is loopback."""
    host, _port = split_host(host_header)
    if host not in LOOPBACK_HOSTS or not host_header:
        return False
    return origin.strip().lower() == f"http://{host_header.strip().lower()}"


def origin_allowed(origin: str, allowed_origins: list[str]) -> bool:
    normalized = origin.strip().rstrip("/").lower()
    return bool(normalized) and normalized in {
        item.strip().rstrip("/").lower() for item in allowed_origins
    }


def split_host(value: str) -> tuple[str, str | None]:
    clean = value.strip().lower()
    if clean.startswith("["):
        end = clean.find("]")
        if end == -1:
            return "", None
        host = clean[1:end]
        rest = clean[end + 1 :]
        return host, rest[1:] if rest.startswith(":") and rest[1:] else None
    if clean.count(":") == 1:
        host, port = clean.split(":", 1)
        return host, port or None
    return clean, None


def has_body(headers: Mapping[str, str]) -> bool:
    if headers.get("transfer-encoding"):
        return True
    content_length = headers.get("content-length")
    if content_length is None:
        return False
    return content_length.strip() != "0"


def is_json_content_type(value: str | None) -> bool:
    if not value:
        return False
    message = Message()
    message["content-type"] = value
    if message.get_content_maintype() != "application":
        return False
    subtype = message.get_content_subtype()
    return subtype == "json" or subtype.endswith("+json")


def _rejected(check: str, message: str) -> OrchestrationError:
    return OrchestrationError("REQUEST_BOUNDARY_REJECTED", message, {"check": check})


def _result(check: str, message: str) -> BoundaryResult:
    return BoundaryResult(violation=_rejected(check, message))
