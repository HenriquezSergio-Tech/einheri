"""WebUI routes: the page, its assets, the login exchange and the session API.

The request boundary (einheri.api.boundary) runs first: it decides which browser
requests may reach these routes. See docs/architecture/webui.md.
"""

from __future__ import annotations

import hmac
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response

from einheri.api.boundary import split_host
from einheri.orchestration.service import OrchestrationError
from einheri.version import get_version
from einheri.webui import WebUIState, login_url
from einheri.webui.session import LOGIN_TOKEN_TTL_SECONDS, BrowserSession, cookie_name

router = APIRouter(include_in_schema=False)

ASSET_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".png": "image/png",
}
NO_STORE = {"cache-control": "no-store"}
IMMUTABLE = {"cache-control": "public, max-age=31536000, immutable"}
PAGE_METHODS = ["GET", "HEAD"]


def _webui(request: Request) -> WebUIState:
    state = getattr(request.app.state, "webui", None)
    if state is None:
        raise HTTPException(status_code=404)
    return state


def _cookie(request: Request) -> str:
    return cookie_name(split_host(request.headers.get("host", ""))[1])


def _session(request: Request, webui: WebUIState) -> BrowserSession | None:
    admitted = getattr(request.state, "browser_session", None)
    if admitted is not None:
        return admitted
    return webui.sessions.lookup(request.cookies.get(_cookie(request)))


@router.api_route("/", methods=PAGE_METHODS)
async def root(request: Request) -> Response:
    _webui(request)
    return RedirectResponse("/ui/", status_code=307)


@router.api_route("/ui", methods=PAGE_METHODS)
async def ui_no_slash(request: Request) -> Response:
    _webui(request)
    return RedirectResponse("/ui/", status_code=307)


@router.api_route("/ui/", methods=PAGE_METHODS)
async def index(
    request: Request,
    token: Annotated[str | None, Query(max_length=128)] = None,
) -> Response:
    webui = _webui(request)
    if token is not None:
        # Exchange the one-time token, then drop it from the address bar.
        response = RedirectResponse("/ui/", status_code=303, headers=NO_STORE)
        # HEAD must stay safe: a link checker or preview may not use up the token.
        opened = webui.sessions.exchange(token) if request.method == "GET" else None
        if opened is not None:
            response.set_cookie(
                _cookie(request), opened[0], httponly=True, samesite="strict", path="/"
            )
        return response
    if not webui.built:
        raise OrchestrationError(
            "WEBUI_NOT_BUILT",
            "The WebUI assets are not built. Run `npm ci && npm run build` in webui/.",
        )
    return FileResponse(
        webui.static_dir / "index.html", media_type="text/html; charset=utf-8", headers=NO_STORE
    )


@router.api_route("/ui/assets/{asset_path:path}", methods=PAGE_METHODS)
async def asset(request: Request, asset_path: str) -> Response:
    webui = _webui(request)
    root = (webui.static_dir / "assets").resolve()
    target = (root / asset_path).resolve()
    media_type = ASSET_TYPES.get(target.suffix)
    if media_type is None or not target.is_relative_to(root) or not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(target, media_type=media_type, headers=IMMUTABLE)


@router.get("/ui/api/session")
async def session_info(request: Request) -> Response:
    webui = _webui(request)
    session = _session(request, webui)
    if session is None:
        raise OrchestrationError(
            "WEBUI_UNAUTHORIZED", "No WebUI session. Run `ein ui` for a new login link."
        )
    body: dict[str, Any] = {
        "authenticated": True,
        "csrf_token": session.csrf_token,
        "conversations_enabled": getattr(request.app.state, "conversations", None) is not None,
        "version": get_version(),
    }
    return JSONResponse(body, headers=NO_STORE)


@router.post("/ui/api/logout")
async def logout(request: Request) -> Response:
    webui = _webui(request)
    ended = webui.sessions.end(request.cookies.get(_cookie(request)))
    response = JSONResponse({"logged_out": ended}, headers=NO_STORE)
    response.delete_cookie(_cookie(request), path="/", httponly=True, samesite="strict")
    return response


@router.post("/ui/api/login-token")
async def login_token(request: Request) -> Response:
    """Mint a login URL for `ein ui`. Never reachable from a browser."""
    webui = _webui(request)
    if request.headers.get("origin") is not None or any(
        name.startswith("sec-fetch-") for name in request.headers
    ):
        raise OrchestrationError(
            "REQUEST_BOUNDARY_REJECTED",
            "This route is not available to the WebUI.",
            {"check": "browser_scope"},
        )
    scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
    if (
        webui.secret is None
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(supplied.strip().encode(), webui.secret.encode())
    ):
        raise OrchestrationError("WEBUI_UNAUTHORIZED", "Invalid or missing login secret.")
    token = webui.sessions.mint_login_token()
    return JSONResponse(
        {
            "login_url": login_url(request.headers.get("host", "127.0.0.1"), token),
            "expires_in": LOGIN_TOKEN_TTL_SECONDS,
        },
        headers=NO_STORE,
    )
