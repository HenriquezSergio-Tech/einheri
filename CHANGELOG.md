# Changelog

## Unreleased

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

### Security

- Conversation text never enters telemetry or audit records, even with
  `storage.log_content` enabled. History replayed to a model is untrusted. Cloud,
  sensitivity, tool, and mutation authority come only from the current turn.

### Changed

- Backups record `conversation_count` and `conversation_message_count`.
  `ein backup inspect` warns that the backup contains conversation text.
- A local stream that is interrupted is recorded in telemetry as `cancelled` instead of
  `success`.
- `EinheriClient.chat_stream` raises `EinheriAPIError` for HTTP error responses. It
  previously failed with an unread-response error.

### Upgrade notes

- Startup migrates the database to schema version 2. Einheri 0.1.1 refuses a version 2
  database and a version 2 backup. To downgrade, restore a backup taken before the
  upgrade.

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
