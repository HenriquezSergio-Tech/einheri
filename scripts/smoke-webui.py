"""Smoke-test the WebUI served from an installed Einheri wheel.

Usage: python scripts/smoke-webui.py   (run with the interpreter of the installed wheel)

Needs no Node, no Ollama and no network: the app runs in-process. Checks that the
packaged page and every asset it references are served with the WebUI security headers.
"""

from __future__ import annotations

import logging
import re
import sys

from starlette.testclient import TestClient

from einheri.main import create_app
from einheri.webui import CONTENT_SECURITY_POLICY, WebUIState


def main() -> int:
    webui = WebUIState.for_serve()
    if not webui.built:
        print(f"smoke-webui: no built assets in {webui.static_dir}", file=sys.stderr)
        return 1
    with TestClient(create_app(webui=webui), base_url="http://127.0.0.1:8090") as client:
        # The HTTP client logs full URLs at INFO; keep login tokens out of CI logs.
        for name in ("httpx", "httpx2"):
            logging.getLogger(name).setLevel(logging.WARNING)
        page = client.get("/ui/")
        if page.status_code != 200:
            print(f"smoke-webui: /ui/ returned {page.status_code}", file=sys.stderr)
            return 1
        if page.headers.get("content-security-policy") != CONTENT_SECURITY_POLICY:
            print("smoke-webui: /ui/ is missing its Content-Security-Policy", file=sys.stderr)
            return 1
        references = re.findall(r'(?:src|href)="(/ui/[^"]+)"', page.text)
        if not references:
            print("smoke-webui: index.html references no assets", file=sys.stderr)
            return 1
        for reference in references:
            response = client.get(reference)
            if response.status_code != 200:
                print(f"smoke-webui: {reference} returned {response.status_code}", file=sys.stderr)
                return 1
        login = client.get(f"/ui/?token={webui.sessions.mint_login_token()}")
        if login.status_code != 200 or not login.history or login.history[0].status_code != 303:
            print("smoke-webui: login link did not redirect to /ui/", file=sys.stderr)
            return 1
    print(f"smoke-webui: OK ({len(references)} assets from {webui.static_dir})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
