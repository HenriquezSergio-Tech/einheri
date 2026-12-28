# Changelog

## Unreleased

## 0.2.0 - 2026-12-28

### Added

- Phase 8A conversation history. Schema migration 2 adds `conversations` and
  `conversation_messages`. A message tree with an active-leaf pointer means edit and
  regenerate create branches instead of overwriting.
- Native API under `/v1/conversations`: create, list (keyset-paginated), get,
  rename/pin/archive, hard delete, delete-all, active-branch messages, SSE turns with
  edit and regenerate, cancel, cloud preview with history, and JSON or Markdown export.
- `ein chat` (interactive, `--new`, `--resume ID|last`, `/retry`, `/edit`, Ctrl-C to stop
  a reply) and `ein conversations list|show|rename|delete|export`. `ein ask` stays one-shot
  and stateless.
- `ein cloud-preview --conversation ID` and `ein benchmark --turns N`.
- Python SDK conversation methods on `EinheriClient`.
- Settings: `EINHERI_CONVERSATIONS_ENABLED` (default `true`) and
  `EINHERI_CONVERSATION_CONTEXT_TOKENS_<ALIAS>`.
- Phase 8B WebUI: `ein serve` serves a browser chat UI at `/ui/` (conversation sidebar
  with pagination, rename and delete; streaming replies; stop; local model picker;
  markdown with code highlighting and copy; light and dark themes). `GET /` redirects to
  `/ui/`. The built assets ship in the wheel and sdist; installing needs no Node.
- `ein serve` prints a one-time WebUI login link. `ein ui` prints a fresh one for a
  running server.
- Setting: `EINHERI_WEBUI_ENABLED` (default `true`).
- WebUI routes: `/ui/api/session`, `/ui/api/logout`, and `/ui/api/login-token` (for
  `ein ui` only). New error codes `WEBUI_UNAUTHORIZED` (401) and `WEBUI_NOT_BUILT` (503).

### Security

- Conversation text never enters telemetry or audit records, even with
  `storage.log_content` enabled. History replayed to a model is untrusted. Cloud,
  sensitivity, tool, and mutation authority come only from the current turn.
- WebUI sessions: a single-use login token (10 minutes, stored only as a digest, redacted
  from access logs) is exchanged for an `HttpOnly`, `SameSite=Strict` cookie. A per-session
  CSRF token is required on `POST`, `PUT`, `PATCH` and `DELETE`. Sessions live in memory.
- A browser session is limited to health, models and the basic conversation routes, and
  cannot set cloud, tools, mutations, knowledge or a non-local execution mode on a turn.
- `/ui/` responses carry a strict Content-Security-Policy (no inline code, no remote
  images), `Cross-Origin-Opener-Policy`, `Referrer-Policy: no-referrer` and `nosniff`.
  Assistant output is rendered with raw HTML disabled and sanitized with DOMPurify;
  markdown images are shown as text, never loaded.
- The release SBOM lists the npm packages bundled into the WebUI.

### Changed

- Backups record `conversation_count` and `conversation_message_count`.
  `ein backup inspect` warns that the backup contains conversation text.
- A local stream that is interrupted is recorded in telemetry as `cancelled` instead of
  `success`.
- `EinheriClient.chat_stream` raises `EinheriAPIError` for HTTP error responses. It
  previously failed with an unread-response error.
- The request boundary now treats any request with an `Origin` or `Sec-Fetch-*` header as
  a browser request. Unless its origin is in `EINHERI_API_ALLOWED_ORIGINS`, it needs a
  WebUI session (and CSRF on state-changing methods) and stays within the WebUI's routes;
  only `/`, `/ui/` and `/ui/assets/*` are exempt. Opening `/metrics` or `/docs` in a
  browser tab is now rejected, and so is `/health` without a WebUI session; use `curl`.
  `Sec-Fetch-Site: cross-site` is rejected on every route unless the request's `Origin` is
  allowlisted (so browser apps on allowlisted origins work as in 0.1.2, but links to
  `/ui/` from other websites do not), and `same-site` on API routes. A request without
  `Origin` counts as allowlisted through its `Host` (a reverse proxy) only with
  `Sec-Fetch-Site: same-origin`. Requests without these headers (CLI, SDK, `curl`,
  server-to-server) are unchanged.
- The MCP server's HTTP transport, when bound to loopback, now allows only browser
  origins on its exact bound port (`http://127.0.0.1:<port>`, `http://localhost:<port>`,
  `http://[::1]:<port>`) instead of any port. List other origins in
  `EINHERI_MCP_SERVER_ALLOWED_ORIGINS`.
- `ein serve` waits at most 10 seconds for open requests when it is stopped, then cancels
  them. It previously waited without a limit, so a reply still streaming at that point is
  now cut off.
- Building a release (`scripts/release-check.sh`, CI, `release.yml`, the container image)
  now builds the WebUI first and needs Node LTS (`webui/.nvmrc`).

### Upgrade notes

- Back up before upgrading (`ein backup create`). The first start migrates the database to
  schema version 2. Einheri 0.1.x refuses a version 2 database and a version 2 backup, so
  downgrading requires restoring a backup taken before the upgrade.
- Browser requests (any request with an `Origin` or `Sec-Fetch-*` header) now need a WebUI
  session. `/health`, `/metrics` and `/docs` opened in a browser tab return `403`; use
  `curl`. In a browser signed in to the WebUI, `/health` does open. Origins listed in
  `EINHERI_API_ALLOWED_ORIGINS` need no session.
- The MCP server's default allowed origins are narrowed to its exact bound port. List any
  other browser origin in `EINHERI_MCP_SERVER_ALLOWED_ORIGINS`.
- `ein serve` now waits at most 10 seconds for open requests when it is stopped.
- Building from a git checkout needs Node LTS (`webui/.nvmrc`). Installing the wheel or
  the sdist does not.
- The repository moved to <https://github.com/HenriquezSergio-Tech/einheri>. Old URLs
  redirect.

## 0.1.2 - 2026-12-12

### Security

- The native HTTP API now validates Host and Origin headers and requires JSON
  request bodies.

### Changed

- Every native API route, including `/health`, `/ready` and `/metrics`, accepts only
  loopback `Host` headers (`127.0.0.1`, `localhost`, `::1`, any port) and hosts listed in
  the new `EINHERI_API_ALLOWED_HOSTS` setting. Other hosts receive `403`
  `REQUEST_BOUNDARY_REJECTED`.
- Requests that carry an `Origin` header are rejected unless the origin is listed in the
  new `EINHERI_API_ALLOWED_ORIGINS` setting. None is listed by default. Requests without
  an `Origin` header (CLI, Python SDK, `curl`, server-to-server) are unaffected.
- `POST`, `PUT` and `PATCH` requests with a body must use `Content-Type:
  application/json`.
- Require `fastapi>=0.141.1`, the version the test suite runs against.

### Upgrade notes

- Deployments reached through a non-loopback host name must list it in
  `EINHERI_API_ALLOWED_HOSTS`. This includes container aliases such as
  `host.containers.internal` and `host.docker.internal`, and reverse proxies that forward
  the public `Host` header. Publishing a container port on loopback
  (`-p 127.0.0.1:8090:8090`) needs no change.
- Browser front ends that call the API must list their origin in
  `EINHERI_API_ALLOWED_ORIGINS`.
- Clients that send form-encoded or `text/plain` bodies must switch to
  `application/json`.
- See [native API request requirements](docs/integrations/native-api.md#request-requirements).

## 0.1.1 - 2026-12-01

### Fixed

- MCP server JWKS verification rejected tokens signed with a rotated key under
  PyJWT >= 2.14, because of PyJWT's new 30-second refresh cooldown for unknown key IDs.
  Installs of 0.1.0 resolve PyJWT 2.15.1, so 0.1.0 users of JWKS mode should upgrade.

### Security

- Require `pyjwt[crypto]>=2.15.1`. `uv.lock` is refreshed for certifi, httpx2, mcp,
  opentelemetry-api, and PyJWT advisories.

### Notes

- JWKS refresh is no longer rate-limited by PyJWT (`cooldown_duration=0`), so each token
  with an unknown key ID triggers one bounded JWKS fetch. See `TODO.md` `P1-14`.

## 0.1.0 - 2026-12-01

- Phase 7A public repository preparation: GitHub Actions CI (Ruff, pytest on Python 3.12
  and 3.13, compile and whitespace checks, wheel/sdist build and verification, DCO check on
  pull requests) and a tag-triggered release workflow that creates a draft GitHub Release
  with checksums, SBOM, and release manifest. Adds `CODE_OF_CONDUCT.md`, `SECURITY.md`,
  issue and pull request templates, Dependabot for GitHub Actions, `TODO.md` contribution
  backlog, and a GitHub publication guide. Expands README and CONTRIBUTING.md, completes
  package metadata, renames `.env.example` variables to the `EINHERI_` prefix, and extends
  `.gitignore` for local state and build output. GitHub is now the primary repository.
- Phase 6F adoption and beta-readiness work: public README restructuring,
  getting-started guides, integration documentation, source-independent examples,
  troubleshooting, security explainer, beta checklist, and consumer acceptance plan.
- Initial standalone release candidate capabilities include local inference, governed cloud
  escalation, workspace knowledge, governed native tools, MCP import/server capabilities,
  streaming, an OpenAI-compatible chat completions subset, Python SDK, backup/migrations,
  and package/container deployment.
- Phase 6E release engineering: distribution contracts, migrations, backup/restore,
  service/container documentation, release metadata, and installed-package validation.

### Phase 6D

- Mixed knowledge and tool orchestration, model pass accounting, bounded concurrency,
  backpressure, metrics, request correlation, MCP reuse, and cancellation closure.

### Phase 6C

- Provider streaming, native SSE, CLI streaming, OpenAI-compatible chat completions, and
  Python SDK support.

### Phase 6B

- Standalone runtime lifecycle, XDG state, readiness, workspace knowledge lifecycle, and
  freshness checks.

### Phase 6A

- Standalone extraction and host independence.
