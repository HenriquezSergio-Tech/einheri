"""Request boundary for the native HTTP API.

Applied app-wide by ``einheri.main`` as HTTP middleware, so it covers every route,
including /health, /ready, /metrics, the OpenAPI pages and unknown paths. It rejects:

- a Host header that is not loopback (127.0.0.1, localhost, ::1, any port) or listed
  in ``api.allowed_hosts`` / EINHERI_API_ALLOWED_HOSTS,
- any request carrying an Origin header that is not listed in ``api.allowed_origins`` /
  EINHERI_API_ALLOWED_ORIGINS (there is no browser origin by default),
- POST, PUT and PATCH requests that carry a body whose Content-Type is not JSON,
  independent of the installed FastAPI version's own content-type strictness.

Non-browser clients (curl, the SDK, the CLI, server-to-server callers) send no Origin
header and are unaffected when they address the API by a loopback or allowed host.
"""

from __future__ import annotations

from collections.abc import Mapping
from email.message import Message

from fastapi import Request

from einheri.config import Settings
from einheri.orchestration.service import OrchestrationError

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
JSON_METHODS = {"POST", "PATCH", "PUT"}
ANY_PORT = "*"


def boundary_violation(
    method: str,
    headers: Mapping[str, str],
    settings: Settings,
) -> OrchestrationError | None:
    """Return the rejection for a request, or None when it may proceed."""
    if not host_allowed(headers.get("host", ""), settings.api.allowed_hosts):
        return _rejected("host", "Request Host is not allowed.")

    origin = headers.get("origin")
    if origin is not None and not origin_allowed(origin, settings.api.allowed_origins):
        return _rejected("origin", "Cross-origin requests are not allowed.")

    if (
        method.upper() in JSON_METHODS
        and has_body(headers)
        and not is_json_content_type(headers.get("content-type"))
    ):
        return _rejected("content_type", "Request body must be application/json.")
    return None


async def require_api_boundary(request: Request) -> None:
    """Route dependency form of the boundary, for routers that declare it explicitly."""
    violation = boundary_violation(request.method, request.headers, request.app.state.settings)
    if violation is not None:
        raise violation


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
