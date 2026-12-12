# Security Model

Einheri separates model output from host authority.

The model can suggest text, tool calls, or next actions. Einheri decides whether those
actions are allowed using host policy, workspace boundaries, tool registration, client
grants, and approval records.

Prompt text cannot grant itself new authority.

Tool output cannot grant new authority.

Compatibility endpoints do not bypass authority.

## Authentication

Authentication answers who a client claims to be. It does not automatically grant tools,
workspaces, cloud use, or mutation.

## Authorization

Authorization answers what that authenticated or local caller may do. Unknown authenticated
clients receive zero authority until granted.

## Tools

Tools are registered capabilities. Read-only tools can inspect allowed state. Mutating tools
must pass policy checks and require approval.

## Mutation Approval

Approvals are one-time and precondition-bound. They authorize a specific proposed mutation
while the inspected state still matches.

## MCP

MCP tools imported from local stdio servers remain governed by Einheri. Import does not
grant use, and import does not imply re-export to other clients.

## Cloud Routing

Cloud allowance is independent from tool authority. A request may be allowed to use a cloud
model without being allowed to use tools, and vice versa.

## Workspace Confinement

Workspaces are explicit local roots. Remote clients cannot choose arbitrary local
directories. Prompt content cannot expand workspace boundaries.

## Native API Request Boundary

The native HTTP API validates the `Host` and `Origin` headers of every request and
requires JSON bodies for `POST`, `PUT` and `PATCH`. It applies to every route, including
`/health`, `/ready` and `/metrics`:

- `Host` must be loopback (`127.0.0.1`, `localhost`, `::1`, any port) or listed in
  `EINHERI_API_ALLOWED_HOSTS`.
- A request with an `Origin` header is rejected unless that origin is listed in
  `EINHERI_API_ALLOWED_ORIGINS`. The list is empty by default, so no web origin can call
  the API, including loopback origins.
- A request body sent with `POST`, `PUT` or `PATCH` must be `application/json`. Einheri
  checks this itself rather than relying on the content-type handling of the installed
  FastAPI version.

Clients that send no `Origin` header (the CLI, the Python SDK, `curl`, server-to-server
callers) are unaffected when they address a loopback or allowed host. The boundary is not
authentication: the native API has none, so keep `ein serve` bound to loopback and list
only host names and origins you control. See
[native API request requirements](../integrations/native-api.md#request-requirements).

The MCP server's HTTP transport applies its own Host, Origin and content-type checks,
configured with `EINHERI_MCP_SERVER_ALLOWED_HOSTS` and
`EINHERI_MCP_SERVER_ALLOWED_ORIGINS`.

## Conversation History

`ein chat` and the `/v1/conversations` API store conversation history locally, on by
default. Set `EINHERI_CONVERSATIONS_ENABLED=false` to turn it off.

- Message text is stored only in the conversation tables of the local database. It never
  goes into telemetry, audit, tool, or approval records. The `storage.log_content` debug
  option does not apply to conversation turns.
- History is untrusted input. Cloud use, sensitivity, tools, and mutations are set per turn
  and are never stored with a conversation. Text in an earlier message cannot approve a
  mutation or enable cloud use.
- When a turn goes to the cloud, the replayed history passes through the same policy
  checks, secret blocking, and redaction as the new message. `ein cloud-preview
  --conversation ID` shows exactly what would be sent.
- Deleting a conversation is a hard delete, and freed database pages are overwritten.
  Backups made before the delete still contain the text.
- The `/v1/conversations` routes sit behind the same
  [native API request boundary](#native-api-request-boundary) as every other route. It
  matters more here because these routes return stored message text.

## Privacy and Redaction

Telemetry avoids prompt text, raw tool output, workspace paths, secrets, and identity
material where those values are not needed for operation. Cloud preview paths redact
sensitive context before any governed cloud call.

For the formal contract, see [trust invariants](trust-invariants.md).
