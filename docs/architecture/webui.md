# WebUI (Phase 8B)

Status: implemented in 8B. Decisions D1 to D8 were approved with amendments A to D, which
are folded in below.

`ein serve` serves a browser chat client. Its features:

- a sidebar of conversations
- streaming replies, with stop
- a model picker
- markdown with highlighted code blocks
- light and dark themes

It talks only to the native API that the CLI and SDK already use. It adds no authority:
the browser gets less than `ein chat`, behind a session, a CSRF token and a route scope.

Out of scope for 8B:

- 8C: governed UX (citations, tool events, approval cards, cloud consent).
- 8D: edit and regenerate buttons, search, export UI, and the Spanish UI.

8B has no control that mutates workspaces, approves tools or sends data to the cloud.

Related: [conversations.md](conversations.md) section 7 (the browser exposure items this
design closes), [native API request requirements](../integrations/native-api.md#request-requirements)
and [security model](../security/security-model.md#webui).

## 1. Stack

Two options were scaffolded and built with production settings before deciding:

- A: TypeScript SPA (Vite 8, Preact 11, markdown-it 15, DOMPurify 3, highlight.js 11).
- B: server-rendered fragments with htmx 2.

| | A: Vite + Preact (prototype) | B: htmx (prototype) | A as shipped |
| --- | --- | --- | --- |
| Initial JS (gzip) | 62.9 KB | 73.9 KB | **67.3 KB** |
| highlight.js core and 15 languages, loaded on first code block (gzip) | 25.8 KB | 26.0 KB | 25.9 KB |
| CSS (gzip) | 0.75 KB | 0.75 KB | 2.9 KB |
| Python runtime dependencies added | none | Jinja2 or hand-written templates | none |

Per-library weight (esbuild-minified, gzip -9):

| Library | Size (gzip) |
| --- | --- |
| markdown-it | 41.6 KB |
| htmx | 18.4 KB |
| DOMPurify | 12.8 KB |
| preact with hooks | 5.9 KB |

htmx does not remove the heavy parts. Rendering untrusted model output still needs a
client-side markdown renderer and sanitizer. Token streaming over POST needs custom JS,
because `EventSource` cannot POST. **A was chosen (D1).**

### Dependencies

Bundled into the shipped assets, listed in `THIRD_PARTY_LICENSES.md` and the release
SBOM:

| Package | Why |
| --- | --- |
| `preact` | Components and state. 6 KB. |
| `markdown-it` | CommonMark rendering with `html: false`. It brings `linkify-it`, `mdurl`, `uc.micro`, `entities` and `punycode.js`. |
| `dompurify` | Second line of defense over the rendered HTML. |
| `highlight.js` | `lib/core` and 15 languages, in a lazily loaded chunk. |

Dev and CI only:

| Package | Why |
| --- | --- |
| `vite` | Bundle, content-hashed names, `build.license` |
| `typescript` 6.0.x | Strict typecheck. `typescript-eslint` supports only `<6.1`. |
| `vitest` + `jsdom` | Unit tests |
| `eslint`, `@eslint/js`, `typescript-eslint` | Lint |

- `@preact/preset-vite` is not used: it requires Babel, and Vite's built-in JSX transform
  produces the same output.
- `@types/markdown-it` was dropped, because markdown-it 15 ships its own types.
- Every install uses `npm ci --ignore-scripts`. No package in the tree has an install
  script.

The lint config forbids raw-HTML sinks (`innerHTML`, `outerHTML`,
`insertAdjacentHTML`, `document.write`, `eval`, `dangerouslySetInnerHTML`) everywhere
except `components/Markdown.tsx`, which only receives sanitized HTML.

## 2. Layout and packaging

```text
webui/                         source (in the sdist, not the wheel)
  .nvmrc                       24 (Node LTS)
  package.json, package-lock.json, tsconfig.json, vite.config.ts, eslint.config.js
  index.html
  src/                         *.ts, *.tsx, styles.css; tests as src/*.test.ts
src/einheri/webui/
  __init__.py                  WebUIState, static dir, CSP constant
  session.py                   login tokens, sessions, CSRF (in memory)
  runtime.py                   serve-<port>.json for `ein ui`
  routes.py                    /, /ui/, /ui/assets/*, /ui/api/*
  static/                      build output, gitignored, shipped through hatch `artifacts`
```

- `vite build` writes `static/` with `base: "/ui/"`, no source maps and no module-preload
  polyfill, so `index.html` holds only `<script src>` and `<link href>`.
- The sdist ships the built assets and the `webui/` source, without `node_modules`
  (D2). Building a wheel from the sdist needs no Node.
- A wheel built from git without `npm run build` has no UI. `scripts/verify-dist.py`
  fails such a wheel, and `/ui/` on such an install answers `503 WEBUI_NOT_BUILT`.
- `EINHERI_WEBUI_ENABLED` (default `true`; YAML `webui.enabled`). When `false`:
  - `/` and `/ui/*` return 404
  - `ein serve` prints no login link
  - no session can exist, so every browser request that is not from an allowlisted
    origin is rejected
- Python tests never need Node. They point the app at `tests/fixtures/webui_static/`.
- The container image builds the UI in a `node:24-slim` stage pinned by digest (D8).
  Node is not in the final image.

**Sizes** (0.1.2 version string; *before* is the current `main` HEAD):

| Artifact | Before | After | Change |
| --- | --- | --- | --- |
| wheel | 179,770 B | 292,411 B | +112,641 B (+63%) |
| sdist | 271,766 B | 442,846 B | +171,080 B (UI build plus `webui/` source and lockfile) |

## 3. Sessions and request rules

### Login

1. `ein serve` mints a login token before it starts and prints, on stderr:

   ```text
   webui: http://127.0.0.1:8090/ui/?token=<43 url-safe chars>
   ```

   `ein serve` still launches uvicorn with the `einheri.main:create_app` factory. It hands
   its WebUI state (session store and `ein ui` secret) to the factory in-process through
   `einheri.main.use_webui_for_serve`. Other launchers, such as
   `uvicorn einheri.main:app`, get a WebUI without `ein ui` support.
2. Login tokens:
   - 32 random bytes, kept only as SHA-256 digests in memory
   - single use, expire after 10 minutes
   - at most 8 outstanding; minting a ninth drops the oldest
3. `GET /ui/?token=...`:
   - With a valid token, the token is consumed, a session is created, the cookie is set,
     and the server answers `303` to `/ui/`.
   - An invalid, used or expired token gets the same `303` without a cookie, and the
     page shows the sign-in screen.
   - The access log shows the query as `token=[redacted]`.
4. Cookie: `einheri_session_<port>=<id>; HttpOnly; SameSite=Strict; Path=/`.
   - The port comes from the `Host` header.
   - There is no `Domain`, no `Max-Age` and no `Secure`, because the server speaks plain
     HTTP on loopback.
5. Sessions:
   - held in memory, so they end on restart
   - also end after 12 hours idle, after 7 days, or on `POST /ui/api/logout`
   - at most 16; the least recently used is evicted
   - UI use requires a single server process, as `ein serve` runs.

**Links from other websites are rejected by design.** Every request with
`Sec-Fetch-Site: cross-site` is rejected, including top-level navigations to `/ui/` and to
the login link (amendment C). The one exception is a request whose `Origin` exactly
matches an entry in `EINHERI_API_ALLOWED_ORIGINS`: that is the 0.1.2 cross-origin API
setup, which keeps working. Navigations carry no `Origin`, so a link to `/ui/` from
another website is rejected even when origins are allowlisted. A cross-site attempt is rejected before the route runs, so
it does not consume the token. Open the URL printed by `ein serve` or `ein ui`. Browsers
send `Sec-Fetch-Site: none` for a link opened from a terminal or typed into the address
bar, and that works.

### `ein ui`

`ein ui [--host H] [--port N]` prints a fresh login link for a running server.

- At startup, `ein serve` writes `serve-<port>.json` holding `{pid, port, secret}`. The
  secret is 32 random bytes.
  - The file is created with `O_EXCL | O_NOFOLLOW` and mode `0600`.
  - It lives in `$XDG_RUNTIME_DIR/einheri/` (mode `0700`). If `XDG_RUNTIME_DIR` is unset,
    it goes in the data directory's `run/`.
  - `ein serve` removes it on shutdown, but only if it still names this process.
- If the file already exists at startup (amendment B):
  - If its pid is dead, or the file is unreadable or a symlink, it is replaced. Unlinking
    removes the entry, never a link target. The new file is still `O_NOFOLLOW` and
    `0600`.
  - If its pid is alive, `ein serve` exits with an error that names the port and pid.
- `ein ui` reads the file and refuses it unless it is owned by the user with mode `0600`.
  It then calls `POST /ui/api/login-token` with `Authorization: Bearer <secret>`. The
  server compares the secret in constant time.
- That endpoint is outside the browser scope, and it also refuses any request carrying
  `Origin` or `Sec-Fetch-*` itself.

What the secret protects, stated honestly: the native API has no authentication for
non-browser clients on loopback, so a local process running as the same user can already
do everything the UI can. The secret means only someone who can read the server's private
runtime file can mint a browser session.

### CSRF

`GET /ui/api/session` returns `{authenticated, csrf_token, conversations_enabled,
version}`. The UI keeps the token in memory and sends it as `X-Einheri-CSRF` on `POST`,
`PUT`, `PATCH` and `DELETE`. The server compares it in constant time with the session's
token. A token from another session is rejected.

### Browser classification and the boundary (`einheri.api.boundary`)

A request is a **browser request** if it carries `Origin` or any `Sec-Fetch-*` header
(amendment A). Requests with neither (CLI, SDK, `curl`) are unchanged.

The middleware checks, in this order:

| # | Check | Rule |
| --- | --- | --- |
| 1 | `host` | Loopback or in `EINHERI_API_ALLOWED_HOSTS` (unchanged). |
| 2 | `fetch_site` | `Sec-Fetch-Site: cross-site` is rejected on every route, unless `Origin` exactly matches an entry in `EINHERI_API_ALLOWED_ORIGINS`. Requests without `Origin` (top-level navigations, including `/ui/` and the login link) and unlisted origins are always rejected. |
| 3 | `origin` | No `Origin`, `Sec-Fetch-Site: same-origin`, and `http(s)://` + `Host` in `EINHERI_API_ALLOWED_ORIGINS` (a reverse proxy): allowlisted; skip 4. |
| | | Any other request without `Origin`: continue to 4. |
| | | `Origin` in `EINHERI_API_ALLOWED_ORIGINS`: allowlisted; skip 4. |
| | | `Origin` exactly `http://` + `Host` with a loopback host: continue to 4 only with a valid session, or on an exempt path. |
| | | Anything else, including `Origin: null`: rejected. |
| 4 | browser rules | Applies to browser requests that are not allowlisted and not exempt. `Sec-Fetch-Site: same-site` is rejected (`fetch_site`, D5). A valid session is required for every method, GET included (`session`). A valid `X-Einheri-CSRF` is required on POST/PUT/PATCH/DELETE (`csrf`). The method and path must be in the browser scope (`browser_scope`). |
| 5 | `content_type` | JSON body rule (unchanged). |

- **Exempt** (no session needed): `GET`/`HEAD` of `/`, `/ui`, `/ui/` (including
  `?token=`) and `/ui/assets/*`.
  - `/` was added to the amendment's list because it only redirects to `/ui/`.
  - Cross-site and foreign-origin checks still apply to exempt paths.
- **Einheri's own origin without a session reports `origin`, not `session`.** The 0.1.2
  test that loopback origins are not implicitly trusted stays unchanged and green. A
  no-Origin browser request without a session reports `session`.
- **A proxied page is allowlisted.** This covers a same-origin page served through an
  allowlisted public name, for example a reverse proxy at `https://einheri.internal`
  listed in `EINHERI_API_ALLOWED_ORIGINS`. Its same-origin `GET`s carry
  `Sec-Fetch-Site: same-origin` but no `Origin`, so this keeps the 0.1.2 proxy setup
  working. Only `same-origin` qualifies: a no-`Origin` request with `same-site`, `none`
  or no `Sec-Fetch-Site` takes the browser rules (check 4), so a sibling subdomain of the
  proxy gets `fetch_site`.
- **SameSite alone is not enough.** Browsers treat every port on `127.0.0.1` as one
  *site*, and cookies ignore ports. A page on another local port receives the Einheri
  cookie, and its requests are `same-site`, not `cross-site`. Checks 3 and 4 stop it: it
  carries its own origin, its no-cors requests are `same-site`, and it cannot read the
  CSRF token.

Every 0.1.2 boundary test passes unedited. All rejections are
`403 REQUEST_BOUNDARY_REJECTED` with `details.check` naming the check.

### Browser scope (D3)

Enforced for browser sessions on every method, GET included:

| Area | Routes |
| --- | --- |
| Health and models | `GET /health`, `GET /ready`, `GET /v1/models` |
| UI session | `GET /ui/api/session`, `POST /ui/api/logout` |
| Conversations | `GET` list, `POST` create, `GET`/`PATCH`/`DELETE` one, `GET` messages, `POST` messages, `POST` cancel |

- A message posted by a browser session must leave these fields at their defaults:
  `execution_mode` (`local_only`), `allow_cloud`, `allow_knowledge_cloud`,
  `tools_enabled`, `allow_mutations` and `knowledge`.
- `routes_conversations` enforces this: the middleware marks the request with its
  session, and the route rejects non-default values with `browser_scope` and
  `details.field`. Nothing is stored and no model is called.
- Everything else is out of scope: delete-all, regenerate, export, cloud preview, chat,
  OpenAI-compatible, tools, approvals, workspaces, knowledge, MCP, metrics and the
  OpenAPI pages.
- The model picker lists local (`ollama`) aliases only.

## 4. Response headers

On every `/` and `/ui/...` response, including redirects, errors and rejections:

```text
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'
Cross-Origin-Opener-Policy: same-origin
Referrer-Policy: no-referrer
X-Content-Type-Options: nosniff
Cache-Control: no-store                                (page, login, /ui/api/*)
Cache-Control: public, max-age=31536000, immutable     (hashed /ui/assets/*)
```

- Every API response also gets `nosniff` and `Referrer-Policy: no-referrer`. They don't
  get the CSP, because FastAPI's `/docs` page loads from a CDN.
- There are no inline scripts, inline styles or `style=` attributes anywhere.
  - Theme switching sets `data-theme` on `<html>`.
  - The textarea auto-height uses CSSOM, which CSP permits.
  - The favicon is `data:,`.
- `verify-dist.py` fails a build whose `index.html` has inline script, style, `style=` or
  `on*=` attributes, or references anything outside `/ui/`.

## 5. Rendering untrusted output

- **User text** renders as text.
- **Assistant text** is rendered by `markdown-it` with `html: false` and `linkify`, then
  by `DOMPurify`.
  - The sanitizer forbids `img`, `style`, forms, `iframe`, `svg` and `math`, plus every
    `on*` and `style` attribute.
  - It keeps `http:`, `https:`, `mailto:` and `#` links only.
  - A hook adds `rel="noopener noreferrer"` and `target="_blank"` to links.
- **Markdown images are never rendered as `<img>` (D6).** They become the text
  `[image: alt] url`.
  - `img-src 'self' data:` blocks remote images even if one slipped through.
  - This is the defense against prompt-injection exfiltration through image URLs.
- **While streaming**, the full text is re-rendered at most once per animation frame.
  Partial markdown is safe because every render is sanitized.
- **Code blocks** get a copy button and are highlighted once the reply ends.

## 6. MCP server default origins

For a loopback bind, `_default_allowed_origins(host, port)` in `mcp_server/server.py`
changed:

- from: `http://127.0.0.1:*`, `http://localhost:*`, `http://[::1]:*`
- to: `http://127.0.0.1:<port>`, `http://localhost:<port>`, `http://[::1]:<port>`

Configured origins are unaffected. This is a behavior change and is listed under
"Changed" in the CHANGELOG. The default allowed *hosts* are not part of it.

## 7. CI and release

- **CI job `webui`, check name `WebUI`**
  - `actions/setup-node` v7.2.0, pinned by SHA, with `node-version-file: webui/.nvmrc` and
    an npm cache.
  - Steps: `npm ci --ignore-scripts`, `typecheck`, `lint`, `test`, `build`.
  - It then checks the build output and that the tree is clean.
  - **Add `WebUI` to the main ruleset's required checks.**
- **CI `build` job**
  - Builds the UI before `uv build`.
  - After `verify-dist.py`, installs the wheel into a clean venv and runs
    `scripts/smoke-webui.py`. The script serves `/ui/` and every referenced asset from the
    installed package and checks the CSP and the login redirect.
- **`release.yml`**: builds the UI before `uv build`, with no npm cache.
- **`scripts/release-check.sh`**: runs the UI's typecheck, lint, tests and build before
  `uv build`. It fails if npm is missing.
- **`scripts/verify-dist.py`**, for both wheel and sdist:
  - requires `index.html`, `THIRD_PARTY_LICENSES.md`, and content-hashed `.js` and `.css`
    assets
  - requires every `index.html` reference to exist in the artifact
  - forbids inline code and `node_modules`
  - in the wheel only, also forbids `.map`, `.ts` and `.tsx` files
  - in the sdist, also requires `webui/package.json`, `webui/package-lock.json` and
    `webui/.nvmrc`
- **SBOM**: `einheri.release` adds every package named in `THIRD_PARTY_LICENSES.md` (what
  Vite actually bundled) as a `pkg:npm/...` component, with its license and an
  `einheri:bundled-in` property.
- **Dependabot**: `npm` in `/webui`, monthly, grouped into production and development,
  commit prefix `webui`.

## 8. UI behavior

- **Sidebar**: cursor-paginated list with "Load more", new chat, inline rename (Enter
  saves, Esc cancels) and delete through a `<dialog>` confirmation that focuses Cancel
  first.
  - On narrow screens the sidebar is a drawer.
  - Opening it focuses "New chat". Esc or a click on the scrim closes it and returns
    focus to the menu button.
- **Chat**:
  - `fetch` POST to `/messages`; the body is read through an SSE parser
  - The parser handles chunks split anywhere (including CRLF pairs and UTF-8 sequences),
    multi-line `data:`, comments, and a final lone CR.
- **Stop** (button or Esc):
  - `POST /cancel`, then the UI keeps reading to the server's terminal event
  - The partial reply shows "Stopped. The partial reply was kept." It is stored as
    `cancelled` and still shows that way after a reload.
  - If the cancel call fails, the fetch is aborted, and the server cancels on disconnect.
    After 10 s without a terminal event, the fetch is also aborted.
- **One reply at a time.** Switching conversations while a reply streams leaves it
  running; its result is stored.
- **Model picker**:
  - fed by `GET /v1/models` (local aliases; "not pulled" marks unavailable ones)
  - "Automatic" lets the router decide
  - a change is saved as the conversation's `model_alias`
- **Keys**: Enter sends (not during IME composition), Shift+Enter adds a newline, Esc
  stops.
- **Themes**: `prefers-color-scheme`, plus a toggle stored in `localStorage`.
- **Error states**:
  - `CONVERSATIONS_DISABLED`: a banner, the composer is disabled and there is no sidebar
  - session missing or ended (`session`, `csrf`, `origin`, `WEBUI_UNAUTHORIZED`): a
    sign-in screen that says to run `ein ui` and that links from other websites are
    rejected
  - other rejections and failures: a dismissible banner with the request id
  - server unreachable: its own screen
- **Accessibility**:
  - a skip link to the message box, labelled controls and visible focus rings
  - a `role="log"` message list with `aria-busy` while streaming
  - a polite live region announcing "replying", "finished" and "stopped"
  - focus returns to the composer after a send or stop
  - motion is reduced under `prefers-reduced-motion`
- **Strings**: every user-facing string is in `webui/src/strings.ts`, typed, ready for an
  `es` table in 8D.

## 9. Tests

- **Python** (`tests/api/test_webui.py`, `tests/unit/test_webui_session.py`)
  - Login and cookies: token single use and expiry; cookie flags; 303 to a clean URL; no
    cookie for a bad token.
  - Navigation (amendment C): a terminal (`none`) navigation logs in; a `cross-site` one
    is rejected everywhere without consuming the token.
  - CSRF on POST, PATCH, DELETE and cancel, including a token from another session.
  - Origins:
    - own origin without a session is rejected; with one it works
    - `localhost` and `[::1]` own origins match their Host
    - foreign, other-port and `null` origins are rejected even with a session
    - `same-site` is rejected
    - an allowlisted origin works with real cross-site CORS headers
      (`cross-site`, `cors`); an unlisted cross-site origin gets `fetch_site`
    - a cross-site navigation to `/ui/` and the login link is rejected even with an
      allowlisted origin, without consuming the token
    - a proxied same-origin request works; the same request with `same-site` gets
      `fetch_site`
  - Amendment A:
    - a same-origin GET without `Origin` needs a session
    - with a session, `/v1/workspaces`, `/v1/knowledge/collections` and `/metrics` (and
      more) give `browser_scope`
    - with a session, `GET /v1/conversations` works
    - assets load without a session
    - CLI-style requests are unchanged
  - Browser scope on bodies (each authority field) and a full streamed turn through a
    session.
  - Routing and serving:
    - headers on the page, assets, login, missing files and rejections
    - no CSP on the API
    - `/` and `/ui` redirect
    - asset path traversal returns 404
    - the page and its assets are served from the package layout
    - 503 when assets are missing
    - `EINHERI_WEBUI_ENABLED=false`
  - `ein ui` and its endpoint: wrong or missing secret, browsers refused, endpoint off
    without a secret.
  - Session store: digests only, idle and absolute expiry, caps.
  - Runtime file (amendment B), also through `ein serve`:
    - permissions
    - a dead pid is replaced; a live pid is an error naming the port
    - a symlink is replaced without touching its target
    - a loose mode is refused
    - only the owner removes it
  - Other: access-log redaction, MCP default origins, SBOM npm components.
  - `tests/conftest.py` points `XDG_RUNTIME_DIR` at a temporary directory for every test.
- **Vitest**:
  - the SSE parser: every split position, CRLF, CR, multi-line data, comments, UTF-8
    split by byte
  - sanitization: script, `on*`, `javascript:`/`data:`/`vbscript:` links, raw HTML,
    images, styles, forms, iframes, svg
  - the stop flow: cancel is a bodyless POST with CSRF; the partial reply is cancelled;
    a failed cancel aborts; stop after finish is ignored
- **Manual**, against `ein serve` with local Ollama and headless Chromium:
  - login link → 303 → HttpOnly/Strict cookie (invisible to `document.cookie`) → clean
    URL
  - streaming, highlighted code and copy
  - Esc stop, kept after a reload
  - injected image, HTML and `javascript:` links stay inert, with no off-origin requests
  - theme, rename and delete, the narrow drawer, and the disabled banner
  - no CSP violations and an empty console when signed in. The signed-out page logs the
    expected `403` for `/ui/api/session`.

## 10. Risks

- **XSS in the UI acts with the session.**
  - Mitigations: `html: false` with DOMPurify, a lint ban on HTML sinks, a strict CSP,
    and the server-enforced browser scope.
  - **The CSP does not restrict top-level navigation.** Script running in the page could
    still send data out by navigating the tab (amendment D). That is why the scope is
    enforced on the server, for GET as well (amendment A): an XSS can read and act only
    within the 8B scope.
- **Loopback ports share cookies and count as one site.** The exact-origin check, the
  `same-site` rejection and CSRF do the work, not `SameSite`.
- **The login token shows in the terminal and browser history.** It is single use, lasts
  10 minutes and is redacted from access logs. Link-preview bots could burn it; `ein ui`
  mints another.
- **Browser tabs on API routes now get 403.** `/metrics` and `/docs` opened in a tab are
  always rejected; `/health` and `/v1/models` are in the browser scope, so they are
  rejected unless that browser is signed in to the WebUI. This is in the CHANGELOG; use
  `curl`.
- **npm supply chain**:
  - a committed lockfile and `npm ci --ignore-scripts`
  - four direct runtime packages
  - Dependabot updates reviewed as security-relevant
  - bundled packages in the SBOM and `THIRD_PARTY_LICENSES.md`
- **A wheel built from git without the UI step.** `verify-dist.py` fails it, and the
  server answers 503.
- **In-memory sessions and the single process.** Sessions end on restart, and
  multi-worker deployments are unsupported for the UI.
- **The MCP default-origin change** can break a local browser client of the MCP HTTP
  transport that relied on the wildcard. The CHANGELOG names the setting that restores
  it.
- **Node is a release prerequisite** for CI, `release-check.sh` and the container build.
  It is not needed to install the package.

## Decisions

- D1 (approved): Vite + Preact + markdown-it + DOMPurify + lazy highlight.js; TypeScript
  6.0.x; Node 24 LTS.
- D2 (approved): The sdist ships the built assets and the `webui/` source.
- D3 (approved): The 8B browser scope, enforced on every method (amendment A).
- D4 (approved): `ein ui` uses a `0600` runtime file. A stale file is replaced, and a live
  one is an error (amendment B).
- D5 (approved): `same-site` is rejected on every non-exempt path for browser requests.
- D6 (approved): Markdown images are rendered as text; CSP is the backstop.
- D7 (approved): Sessions last 12 hours idle or 7 days, at most 16, with a browser-session
  cookie.
- D8 (approved): The container image has a Node build stage pinned by digest.
- Amendment C: `cross-site` is rejected everywhere, including `/ui/` navigations,
  except a request whose `Origin` is allowlisted (0.1.2 behaviour).
- Amendment D: the navigation limitation is documented, and `/ui/` sends COOP
  `same-origin`.
