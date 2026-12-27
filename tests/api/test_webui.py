"""WebUI login, sessions, CSRF, browser classification and response headers.

Browser requests are those that carry Origin or any Sec-Fetch-* header. They need a
WebUI session (and CSRF on state-changing methods) and stay inside the 8B browser scope,
except for the page, its login link and its assets. Requests with neither header (the
CLI, the SDK, curl) are unchanged. See docs/architecture/webui.md, section 3.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

import einheri.webui
from einheri.api.boundary import boundary_violation
from einheri.config import Settings, load_settings
from einheri.main import create_test_app
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.workspace import WorkspaceRepository
from einheri.webui import CONTENT_SECURITY_POLICY, WebUIState, default_static_dir
from einheri.webui.session import (
    LOGIN_TOKEN_TTL_SECONDS,
    SESSION_IDLE_SECONDS,
    SessionStore,
)
from tests.fixtures.fakes import FakeProvider

FIXTURE_STATIC = Path(__file__).resolve().parents[1] / "fixtures" / "webui_static"
HOST = "127.0.0.1:8090"
OWN_ORIGIN = f"http://{HOST}"
COOKIE = "einheri_session_8090"
SECRET = "test-login-secret"

# What browsers send for a link opened from a terminal, and for the UI's own fetches.
NAVIGATION = {"sec-fetch-site": "none", "sec-fetch-mode": "navigate", "sec-fetch-dest": "document"}
SAME_ORIGIN_GET = {
    "sec-fetch-site": "same-origin",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Harness:
    def __init__(self, settings: Settings, *, static_dir: Path = FIXTURE_STATIC) -> None:
        self.settings = settings
        self.clock = Clock()
        self.webui = WebUIState(
            sessions=SessionStore(self.clock), static_dir=static_dir, secret=SECRET
        )
        self.provider = FakeProvider()
        self.app = create_test_app(settings, self.provider, webui=self.webui)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=f"http://{HOST}",
            headers={"host": HOST},
        )

    async def login(self, client: httpx.AsyncClient) -> tuple[str, str]:
        """Open a session the way a browser does. Returns (session id, CSRF token)."""
        token = self.webui.sessions.mint_login_token()
        response = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
        assert response.status_code == 303, response.text
        session_id = _set_cookie(response)[COOKIE]
        info = await client.get(
            "/ui/api/session", headers={**SAME_ORIGIN_GET, "cookie": f"{COOKIE}={session_id}"}
        )
        assert info.status_code == 200, info.text
        return session_id, info.json()["csrf_token"]

    def nothing_changed(self) -> bool:
        db = self.settings.storage.database_path
        if not db.exists():
            return not self.provider.requests
        return (
            not KnowledgeRepository(db).list_collections()
            and not WorkspaceRepository(db).list_workspaces()
            and not self.provider.requests
        )


def _set_cookie(response: httpx.Response) -> dict[str, str]:
    cookies = {}
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        cookies[name] = rest.split(";", 1)[0]
    return cookies


def _browser(session_id: str | None, csrf: str | None = None, **extra: str) -> dict[str, str]:
    headers = {"origin": OWN_ORIGIN, "sec-fetch-site": "same-origin", "sec-fetch-mode": "cors"}
    if session_id is not None:
        headers["cookie"] = f"{COOKIE}={session_id}"
    if csrf is not None:
        headers["x-einheri-csrf"] = csrf
    headers.update(extra)
    return headers


def _assert_rejected(response: httpx.Response, check: str) -> None:
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "REQUEST_BOUNDARY_REJECTED"
    assert error["details"]["check"] == check


@pytest.fixture
def harness(settings: Settings) -> Harness:
    return Harness(settings)


# Login link, cookie and clean URL


@pytest.mark.asyncio
async def test_login_sets_cookie_and_redirects_to_clean_url(harness: Harness):
    token = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        response = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
    assert response.status_code == 303
    assert response.headers["location"] == "/ui/"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    [cookie] = response.headers.get_list("set-cookie")
    name, _, rest = cookie.partition("=")
    attributes = {part.strip().split("=", 1)[0].lower() for part in rest.split(";")[1:]}
    assert name == COOKIE
    assert "httponly" in attributes
    assert "path" in attributes and "path=/" in cookie.lower()
    assert "samesite=strict" in cookie.lower()
    # A browser-session cookie: no persistence, no Domain; plain HTTP on loopback.
    assert not attributes & {"max-age", "expires", "domain", "secure"}
    assert token not in cookie


@pytest.mark.asyncio
async def test_login_token_is_single_use(harness: Harness):
    token = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        first = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
        second = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
    assert COOKIE in _set_cookie(first)
    assert second.status_code == 303
    assert second.headers["location"] == "/ui/"
    assert _set_cookie(second) == {}


@pytest.mark.asyncio
async def test_login_token_expires_after_ten_minutes(harness: Harness):
    fresh = harness.webui.sessions.mint_login_token()
    stale = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        harness.clock.now += LOGIN_TOKEN_TTL_SECONDS - 1
        ok = await client.get(f"/ui/?token={fresh}", headers=NAVIGATION)
        harness.clock.now += 2
        expired = await client.get(f"/ui/?token={stale}", headers=NAVIGATION)
    assert COOKIE in _set_cookie(ok)
    assert _set_cookie(expired) == {}


@pytest.mark.asyncio
async def test_unknown_token_gives_no_cookie(harness: Harness):
    async with harness.client() as client:
        response = await client.get("/ui/?token=not-a-real-token", headers=NAVIGATION)
    assert response.status_code == 303
    assert _set_cookie(response) == {}


@pytest.mark.asyncio
async def test_terminal_link_navigation_logs_in(harness: Harness):
    """A link opened from a terminal arrives with Sec-Fetch-Site: none."""
    token = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        response = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
        session_id = _set_cookie(response)[COOKIE]
        page = await client.get("/ui/", headers={**NAVIGATION, "cookie": f"{COOKIE}={session_id}"})
    assert page.status_code == 200
    assert '<div id="app">' in page.text


@pytest.mark.asyncio
async def test_cross_site_navigation_is_rejected_everywhere(harness: Harness):
    token = harness.webui.sessions.mint_login_token()
    cross_site = {**NAVIGATION, "sec-fetch-site": "cross-site"}
    async with harness.client() as client:
        for path in (f"/ui/?token={token}", "/ui/", "/", "/ui/assets/index-Fixture1.js"):
            _assert_rejected(await client.get(path, headers=cross_site), "fetch_site")
        # Cross-site is rejected before the route runs, so the token was not consumed.
        later = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
    assert COOKIE in _set_cookie(later)


@pytest.mark.asyncio
async def test_session_idle_timeout_and_logout(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        ok = await client.get("/v1/conversations", headers=_browser(session_id))
        out = await client.post("/ui/api/logout", headers=_browser(session_id, csrf))
        after_logout = await client.get("/v1/conversations", headers=_browser(session_id))

        session_id, _csrf = await harness.login(client)
        harness.clock.now += SESSION_IDLE_SECONDS + 1
        idle = await client.get("/v1/conversations", headers=_browser(session_id))
    assert ok.status_code == 200
    assert out.status_code == 200 and out.json() == {"logged_out": True}
    _assert_rejected(after_logout, "origin")
    _assert_rejected(idle, "origin")


# CSRF


@pytest.mark.asyncio
async def test_csrf_is_required_for_state_changing_methods(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        created = await client.post(
            "/v1/conversations", json={"title": "x"}, headers=_browser(session_id, csrf)
        )
        cid = created.json()["conversation_id"]
        attempts = [
            ("POST", "/v1/conversations", {"title": "y"}),
            ("PATCH", f"/v1/conversations/{cid}", {"title": "renamed"}),
            ("POST", f"/v1/conversations/{cid}/cancel", None),
            ("DELETE", f"/v1/conversations/{cid}", None),
        ]
        for method, path, body in attempts:
            for headers in (
                _browser(session_id),
                _browser(session_id, "wrong-token"),
                _browser(session_id, ""),
            ):
                kwargs = {"json": body} if body is not None else {}
                response = await client.request(method, path, headers=headers, **kwargs)
                _assert_rejected(response, "csrf")
        renamed = await client.patch(
            f"/v1/conversations/{cid}",
            json={"title": "renamed"},
            headers=_browser(session_id, csrf),
        )
        deleted = await client.delete(
            f"/v1/conversations/{cid}", headers=_browser(session_id, csrf)
        )
    assert created.status_code == 200
    assert renamed.status_code == 200 and renamed.json()["title"] == "renamed"
    assert deleted.status_code == 204


@pytest.mark.asyncio
async def test_csrf_token_from_another_session_is_rejected(harness: Harness):
    async with harness.client() as client:
        first, _first_csrf = await harness.login(client)
        _second, second_csrf = await harness.login(client)
        response = await client.post(
            "/v1/conversations", json={}, headers=_browser(first, second_csrf)
        )
    _assert_rejected(response, "csrf")


# Origin rules


@pytest.mark.asyncio
async def test_own_origin_without_session_is_rejected(harness: Harness):
    async with harness.client() as client:
        for headers in (_browser(None), _browser("forged-session-id")):
            _assert_rejected(await client.get("/v1/conversations", headers=headers), "origin")
            _assert_rejected(
                await client.post("/v1/conversations", json={}, headers=headers), "origin"
            )


@pytest.mark.asyncio
async def test_own_origin_with_session_works(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        listed = await client.get("/v1/conversations", headers=_browser(session_id))
        models = await client.get("/v1/models", headers=_browser(session_id))
        created = await client.post(
            "/v1/conversations", json={}, headers=_browser(session_id, csrf)
        )
    assert listed.status_code == 200
    assert models.status_code == 200
    assert created.status_code == 200


@pytest.mark.asyncio
async def test_localhost_and_ipv6_own_origins_match_their_host(harness: Harness):
    async with harness.client() as client:
        for host in ("localhost:8090", "[::1]:8090"):
            token = harness.webui.sessions.mint_login_token()
            login = await client.get(f"/ui/?token={token}", headers={**NAVIGATION, "host": host})
            session_id = _set_cookie(login)[COOKIE]
            headers = {**_browser(session_id), "host": host, "origin": f"http://{host}"}
            assert (await client.get("/v1/conversations", headers=headers)).status_code == 200
            # The 127.0.0.1 origin does not match a localhost Host.
            mismatched = {**headers, "origin": OWN_ORIGIN}
            _assert_rejected(await client.get("/v1/conversations", headers=mismatched), "origin")


@pytest.mark.asyncio
async def test_foreign_origin_is_rejected_even_with_session(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        for origin in (
            "https://attacker.example",
            "http://127.0.0.1:5173",  # another local app on the same loopback host
            "http://localhost:8090",  # loopback, but not this request's Host
            "null",
        ):
            headers = _browser(session_id, csrf, origin=origin)
            _assert_rejected(await client.get("/v1/conversations", headers=headers), "origin")
            _assert_rejected(
                await client.post("/v1/conversations", json={}, headers=headers), "origin"
            )


@pytest.mark.asyncio
async def test_same_site_requests_from_other_local_ports_are_rejected(harness: Harness):
    """Every port on 127.0.0.1 is the same site, so SameSite=Strict still sends the cookie."""
    async with harness.client() as client:
        session_id, _csrf = await harness.login(client)
        same_site = {
            "sec-fetch-site": "same-site",
            "sec-fetch-mode": "no-cors",
            "cookie": f"{COOKIE}={session_id}",
        }
        _assert_rejected(await client.get("/v1/conversations", headers=same_site), "fetch_site")
        _assert_rejected(await client.get("/ui/api/session", headers=same_site), "fetch_site")
        # A link from another local dashboard may still open the page itself.
        page = await client.get("/ui/", headers={**NAVIGATION, "sec-fetch-site": "same-site"})
    assert page.status_code == 200


@pytest.mark.asyncio
async def test_allowlisted_origin_needs_no_session(harness: Harness):
    harness.settings.api.allowed_origins = ["https://ui.example"]
    async with harness.client() as client:
        response = await client.get(
            "/v1/workspaces",
            headers={
                "origin": "https://ui.example",
                "sec-fetch-site": "cross-site",
                "sec-fetch-mode": "cors",
            },
        )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_unlisted_cross_site_origin_is_still_rejected(harness: Harness):
    harness.settings.api.allowed_origins = ["https://ui.example"]
    async with harness.client() as client:
        response = await client.get(
            "/v1/workspaces",
            headers={
                "origin": "https://evil.example",
                "sec-fetch-site": "cross-site",
                "sec-fetch-mode": "cors",
            },
        )
    _assert_rejected(response, "fetch_site")


@pytest.mark.asyncio
async def test_cross_site_navigation_to_ui_is_rejected_even_with_an_allowlisted_origin(
    harness: Harness,
):
    harness.settings.api.allowed_origins = ["https://ui.example"]
    cross_site = {**NAVIGATION, "sec-fetch-site": "cross-site"}
    token = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        for path in (f"/ui/?token={token}", "/ui/"):
            _assert_rejected(await client.get(path, headers=cross_site), "fetch_site")
        later = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
    assert COOKIE in _set_cookie(later)


@pytest.mark.asyncio
async def test_same_origin_page_behind_allowlisted_proxy_needs_no_session(harness: Harness):
    harness.settings.api.allowed_hosts = ["einheri.internal:8443"]
    harness.settings.api.allowed_origins = ["https://einheri.internal:8443"]
    async with harness.client() as client:
        response = await client.get(
            "/v1/workspaces", headers={**SAME_ORIGIN_GET, "host": "einheri.internal:8443"}
        )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_proxy_allowlist_needs_sec_fetch_site_same_origin(harness: Harness):
    harness.settings.api.allowed_hosts = ["einheri.internal:8443"]
    harness.settings.api.allowed_origins = ["https://einheri.internal:8443"]
    async with harness.client() as client:
        response = await client.get(
            "/v1/workspaces",
            headers={
                **SAME_ORIGIN_GET,
                "sec-fetch-site": "same-site",
                "host": "einheri.internal:8443",
            },
        )
    _assert_rejected(response, "fetch_site")


# Browser classification (Origin or any Sec-Fetch-* header)


@pytest.mark.asyncio
async def test_same_origin_get_without_origin_header_needs_a_session(harness: Harness):
    async with harness.client() as client:
        for path in ("/v1/conversations", "/v1/models", "/ui/api/session", "/health"):
            _assert_rejected(await client.get(path, headers=SAME_ORIGIN_GET), "session")
        # Any single Sec-Fetch-* header marks a browser.
        _assert_rejected(
            await client.get("/v1/conversations", headers={"sec-fetch-mode": "cors"}), "session"
        )


@pytest.mark.asyncio
async def test_session_cannot_reach_routes_outside_browser_scope(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        cookie = {"cookie": f"{COOKIE}={session_id}"}
        for path in (
            "/v1/workspaces",
            "/v1/knowledge/collections",
            "/metrics",
            "/v1/tools",
            "/openapi.json",
            "/docs",
        ):
            _assert_rejected(
                await client.get(path, headers={**SAME_ORIGIN_GET, **cookie}), "browser_scope"
            )
            _assert_rejected(await client.get(path, headers=_browser(session_id)), "browser_scope")
        for method, path in (
            ("POST", "/v1/chat"),
            ("POST", "/v1/chat/completions"),
            ("POST", "/v1/workspaces"),
            ("DELETE", "/v1/conversations"),
            ("POST", "/v1/conversations/abc/regenerate"),
            ("POST", "/v1/conversations/abc/messages/m1/regenerate"),
            ("POST", "/v1/conversations/abc/cloud-preview"),
            ("GET", "/v1/conversations/abc/export"),
            ("POST", "/ui/api/login-token"),
        ):
            response = await client.request(
                method, path, json={}, headers=_browser(session_id, csrf)
            )
            _assert_rejected(response, "browser_scope")
    assert harness.nothing_changed()


@pytest.mark.asyncio
async def test_session_can_list_conversations_with_plain_get(harness: Harness):
    async with harness.client() as client:
        session_id, _csrf = await harness.login(client)
        response = await client.get(
            "/v1/conversations", headers={**SAME_ORIGIN_GET, "cookie": f"{COOKIE}={session_id}"}
        )
    assert response.status_code == 200
    assert response.json()["conversations"] == []


@pytest.mark.asyncio
async def test_assets_and_page_load_without_session(harness: Harness):
    script = {"sec-fetch-site": "same-origin", "sec-fetch-mode": "cors", "sec-fetch-dest": "script"}
    async with harness.client() as client:
        asset = await client.get("/ui/assets/index-Fixture1.js", headers=script)
        with_origin = await client.get(
            "/ui/assets/index-Fixture2.css", headers={**script, "origin": OWN_ORIGIN}
        )
        page = await client.get("/ui/", headers=NAVIGATION)
    assert asset.status_code == 200
    assert asset.headers["content-type"].startswith("text/javascript")
    assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert with_origin.status_code == 200
    assert page.status_code == 200


@pytest.mark.asyncio
async def test_cli_and_sdk_requests_are_unchanged(harness: Harness):
    """No Origin and no Sec-Fetch-*: no session, no CSRF, no browser scope."""
    async with harness.client() as client:
        for path in (
            "/v1/workspaces",
            "/v1/knowledge/collections",
            "/metrics",
            "/v1/conversations",
        ):
            assert (await client.get(path)).status_code == 200, path
        created = await client.post("/v1/conversations", json={})
        cid = created.json()["conversation_id"]
        cancel = await client.post(f"/v1/conversations/{cid}/cancel")
        delete_all = await client.delete("/v1/conversations", params={"confirm": "delete-all"})
    assert created.status_code == 200
    assert cancel.status_code == 200
    assert delete_all.status_code == 200


def test_route_free_boundary_check_still_rejects_loopback_origin(settings: Settings):
    """The session-less helper keeps the pre-8B behavior for own origins."""
    violation = boundary_violation("GET", {"host": HOST, "origin": OWN_ORIGIN}, settings)
    assert violation is not None and violation.details == {"check": "origin"}
    assert boundary_violation("GET", {"host": HOST}, settings) is None


# Browser scope on request bodies


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field",
    [
        {"tools_enabled": True},
        {"allow_mutations": True},
        {"allow_cloud": True},
        {"allow_knowledge_cloud": True},
        {"execution_mode": "cloud_direct"},
        {"knowledge": {"collections": ["docs"]}},
    ],
    ids=lambda field: next(iter(field)),
)
async def test_session_cannot_set_authority_fields(harness: Harness, field: dict):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        created = await client.post(
            "/v1/conversations", json={}, headers=_browser(session_id, csrf)
        )
        cid = created.json()["conversation_id"]
        response = await client.post(
            f"/v1/conversations/{cid}/messages",
            json={"content": "hi", **field},
            headers=_browser(session_id, csrf),
        )
        messages = await client.get(f"/v1/conversations/{cid}/messages")
    _assert_rejected(response, "browser_scope")
    assert response.json()["error"]["details"]["field"] == next(iter(field))
    assert messages.json()["messages"] == []
    assert harness.provider.requests == []


@pytest.mark.asyncio
async def test_session_can_stream_a_local_turn(harness: Harness):
    async with harness.client() as client:
        session_id, csrf = await harness.login(client)
        created = await client.post(
            "/v1/conversations", json={}, headers=_browser(session_id, csrf)
        )
        cid = created.json()["conversation_id"]
        events = []
        async with client.stream(
            "POST",
            f"/v1/conversations/{cid}/messages",
            json={"content": "hello", "model": "local-fast"},
            headers=_browser(session_id, csrf),
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))
    assert events[0]["event"] == "conversation.turn.started"
    assert events[-1]["event"] == "conversation.turn.completed"
    assert events[-1]["message"]["content"]


# Response headers and routing


@pytest.mark.asyncio
async def test_ui_responses_carry_security_headers(harness: Harness):
    async with harness.client() as client:
        session_id, _csrf = await harness.login(client)
        responses = {
            "page": await client.get("/ui/", headers=NAVIGATION),
            "asset": await client.get("/ui/assets/index-Fixture1.js", headers=SAME_ORIGIN_GET),
            "session": await client.get(
                "/ui/api/session", headers={**SAME_ORIGIN_GET, "cookie": f"{COOKIE}={session_id}"}
            ),
            "login": await client.get("/ui/?token=x", headers=NAVIGATION),
            "missing": await client.get("/ui/assets/nope.js", headers=SAME_ORIGIN_GET),
            "rejected": await client.get("/ui/", headers={"sec-fetch-site": "cross-site"}),
        }
    for name, response in responses.items():
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY, name
        assert response.headers["cross-origin-opener-policy"] == "same-origin", name
        assert response.headers["referrer-policy"] == "no-referrer", name
        assert response.headers["x-content-type-options"] == "nosniff", name
    assert responses["page"].headers["cache-control"] == "no-store"
    assert responses["session"].headers["cache-control"] == "no-store"
    assert CONTENT_SECURITY_POLICY == (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; "
        "object-src 'none'"
    )


@pytest.mark.asyncio
async def test_api_responses_get_nosniff_but_not_the_ui_csp(harness: Harness):
    async with harness.client() as client:
        response = await client.get("/v1/models")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "content-security-policy" not in response.headers


@pytest.mark.asyncio
async def test_root_redirects_to_ui(harness: Harness):
    async with harness.client() as client:
        root = await client.get("/", headers=NAVIGATION)
        bare = await client.get("/ui")
    assert root.status_code == 307 and root.headers["location"] == "/ui/"
    assert bare.status_code == 307 and bare.headers["location"] == "/ui/"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/", 307),
        ("/ui", 307),
        ("/ui/", 200),
        ("/ui/?token=not-a-real-token", 303),
        ("/ui/assets/index-Fixture1.js", 200),
        ("/ui/assets/index-Fixture2.css", 200),
    ],
)
async def test_head_matches_get_without_a_body(harness: Harness, path: str, status: int):
    async with harness.client() as client:
        for headers in (NAVIGATION, {}):
            get = await client.get(path, headers=headers)
            head = await client.head(path, headers=headers)
            assert get.status_code == head.status_code == status
            assert dict(head.headers) == dict(get.headers)
            assert head.content == b""


@pytest.mark.asyncio
async def test_head_does_not_consume_the_login_token(harness: Harness):
    token = harness.webui.sessions.mint_login_token()
    async with harness.client() as client:
        head = await client.head(f"/ui/?token={token}", headers=NAVIGATION)
        login = await client.get(f"/ui/?token={token}", headers=NAVIGATION)
    assert head.status_code == 303
    assert head.headers["location"] == "/ui/"
    assert "set-cookie" not in head.headers
    assert COOKIE in _set_cookie(login)


@pytest.mark.asyncio
async def test_asset_paths_cannot_escape_the_assets_directory(harness: Harness):
    async with harness.client() as client:
        for path in (
            "/ui/assets/../index.html",
            "/ui/assets/%2e%2e/index.html",
            "/ui/assets/..%2fTHIRD_PARTY_LICENSES.md",
            "/ui/assets/index-Fixture1.js.map",
        ):
            response = await client.get(path)
            assert response.status_code == 404, path


@pytest.mark.asyncio
async def test_ui_is_served_from_the_package_static_layout(harness: Harness):
    """The wheel layout: einheri/webui/static/{index.html, assets/*}."""
    async with harness.client() as client:
        page = await client.get("/ui/")
        refs = re.findall(r'(?:src|href)="(/ui/[^"]+)"', page.text)
        loaded = {ref: (await client.get(ref)).status_code for ref in refs}
    assert page.headers["content-type"].startswith("text/html")
    assert loaded == {
        "/ui/assets/index-Fixture1.js": 200,
        "/ui/assets/index-Fixture2.css": 200,
    }
    # Production reads the same layout from the installed package.
    static = default_static_dir()
    assert static.parts[-3:] == ("einheri", "webui", "static")
    assert static.parent == Path(einheri.webui.__file__).parent


@pytest.mark.asyncio
async def test_missing_assets_answer_503(settings: Settings, tmp_path: Path):
    harness = Harness(settings, static_dir=tmp_path / "empty")
    async with harness.client() as client:
        response = await client.get("/ui/")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "WEBUI_NOT_BUILT"


@pytest.mark.asyncio
async def test_disabled_webui_has_no_routes_and_no_sessions(settings: Settings):
    settings.webui.enabled = False
    app = create_test_app(settings, FakeProvider())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"http://{HOST}"
    ) as client:
        assert (await client.get("/ui/")).status_code == 404
        assert (await client.get("/")).status_code == 404
        assert (await client.post("/ui/api/login-token")).status_code == 404
        _assert_rejected(
            await client.get("/v1/conversations", headers=_browser("anything")), "origin"
        )
        _assert_rejected(await client.get("/health", headers=SAME_ORIGIN_GET), "session")
        assert (await client.get("/health")).status_code == 200


def test_webui_enabled_setting_is_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EINHERI_DATABASE_PATH", str(tmp_path / "ai.db"))
    assert load_settings().webui.enabled is True
    monkeypatch.setenv("EINHERI_WEBUI_ENABLED", "false")
    assert load_settings().webui.enabled is False


# `ein ui` login-token endpoint


@pytest.mark.asyncio
async def test_login_token_endpoint_mints_a_working_link(harness: Harness):
    async with harness.client() as client:
        minted = await client.post(
            "/ui/api/login-token", headers={"authorization": f"Bearer {SECRET}"}
        )
        url = minted.json()["login_url"]
        assert url.startswith(f"http://{HOST}/ui/?token=")
        login = await client.get(url.removeprefix(f"http://{HOST}"), headers=NAVIGATION)
    assert minted.status_code == 200
    assert minted.json()["expires_in"] == LOGIN_TOKEN_TTL_SECONDS
    assert COOKIE in _set_cookie(login)


@pytest.mark.asyncio
async def test_login_token_endpoint_rejects_bad_secrets_and_browsers(harness: Harness):
    async with harness.client() as client:
        for headers in ({}, {"authorization": "Bearer wrong"}, {"authorization": SECRET}):
            response = await client.post("/ui/api/login-token", headers=headers)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "WEBUI_UNAUTHORIZED"
        bearer = {"authorization": f"Bearer {SECRET}"}
        for browser in ({"origin": OWN_ORIGIN}, {"sec-fetch-site": "none"}):
            response = await client.post("/ui/api/login-token", headers={**bearer, **browser})
            assert response.status_code == 403


@pytest.mark.asyncio
async def test_login_token_endpoint_is_off_without_a_secret(settings: Settings):
    app = create_test_app(settings, FakeProvider(), webui=WebUIState(static_dir=FIXTURE_STATIC))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=f"http://{HOST}"
    ) as client:
        response = await client.post("/ui/api/login-token", headers={"authorization": "Bearer "})
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_session_endpoint_without_session_is_401_for_non_browsers(harness: Harness):
    async with harness.client() as client:
        response = await client.get("/ui/api/session")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "WEBUI_UNAUTHORIZED"
