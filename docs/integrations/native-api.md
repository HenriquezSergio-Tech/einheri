# Native API

Default local base URL:

```text
http://127.0.0.1:8090
```

Start the server:

```bash
ein serve --host 127.0.0.1 --port 8090
```

## Request Requirements

Every route, including `/health` and `/ready`, checks these request properties before it
runs:

- **Host.** The `Host` header must be a loopback name (`127.0.0.1`, `localhost` or
  `[::1]`, on any port) or be listed in `EINHERI_API_ALLOWED_HOSTS`.
- **Cross-site.** A request with `Sec-Fetch-Site: cross-site` is rejected, top-level
  navigations included, unless its `Origin` exactly matches an entry in
  `EINHERI_API_ALLOWED_ORIGINS`. A browser app on an allowlisted origin can call the API
  as before; a link from another website to `/ui/` cannot, because navigations carry no
  `Origin`.
- **Origin.** A request that carries an `Origin` header is accepted only if that origin
  is listed in `EINHERI_API_ALLOWED_ORIGINS`, or if it is Einheri's own origin (exactly
  `http://` plus the request's loopback `Host`, such as `http://127.0.0.1:8090`) and the
  request carries a valid [WebUI session](#browser-requests-and-the-webui). No origin is
  allowlisted by default. Requests without an `Origin` header, such as those from `curl`,
  the `ein` CLI, the Python SDK or other server-side clients, are unaffected.
- **Content type.** A `POST`, `PUT` or `PATCH` request that has a body must send
  `Content-Type: application/json` (parameters such as `charset` and `+json` subtypes
  are accepted). A `POST` without a body, such as `POST /v1/workspaces/{workspace}/index`,
  needs no content type.

A rejected request receives `403` with error code `REQUEST_BOUNDARY_REJECTED`, and
`details.check` names the failed check (`host`, `fetch_site`, `origin`, `session`,
`csrf`, `browser_scope` or `content_type`):

```json
{
  "error": {
    "code": "REQUEST_BOUNDARY_REJECTED",
    "message": "Request Host is not allowed.",
    "request_id": "...",
    "details": {"check": "host"}
  }
}
```

Both settings take comma-separated lists. They can also be set in a YAML config file as
`api.allowed_hosts` and `api.allowed_origins`.

| Setting | Entry format | Example |
| --- | --- | --- |
| `EINHERI_API_ALLOWED_HOSTS` | `host` (any port), `host:port` (that port only) or `host:*` (any port) | `host.containers.internal,einheri.internal:8443` |
| `EINHERI_API_ALLOWED_ORIGINS` | exact `scheme://host[:port]`; a trailing `/` is ignored | `https://einheri.internal:8443` |

Host names are compared without regard to case. List a host name only if you control
how it resolves.

Clients that reach the API by a name other than loopback must have that name listed:

- A container reaching a server on the host through an alias such as
  `http://host.containers.internal:8090` (Podman) or `http://host.docker.internal:8090`
  (Docker): list the alias it uses, for example
  `EINHERI_API_ALLOWED_HOSTS=host.containers.internal`.
- A reverse proxy that forwards the public `Host` header: list the public name, and list
  the public origin in `EINHERI_API_ALLOWED_ORIGINS` if browsers call the API through it.
  A proxy that rewrites `Host` to `127.0.0.1:8090` needs no host entry.
- Publishing a container port on the host (`-p 127.0.0.1:8090:8090`) needs no setting,
  because clients on the host send `Host: 127.0.0.1:8090`.

### Browser requests and the WebUI

A request that carries `Origin` or any `Sec-Fetch-*` header is treated as coming from a
browser. Unless its origin is in `EINHERI_API_ALLOWED_ORIGINS` (or it is a request with
`Sec-Fetch-Site: same-origin` and no `Origin` to an allowlisted public name, such as a
page behind a reverse proxy), a browser request must:

- have a valid WebUI session cookie (`einheri_session_<port>`), for every method
  (`session`; `origin` when the request carries Einheri's own origin but no session),
- not be `Sec-Fetch-Site: same-site`, which is how browsers label a page served on
  another port of the same loopback host (`fetch_site`),
- send the session's CSRF token as `X-Einheri-CSRF` on `POST`, `PUT`, `PATCH` and
  `DELETE` (`csrf`),
- stay inside the WebUI browser scope (`browser_scope`): `GET /health`, `GET /ready`,
  `GET /v1/models`, `GET /ui/api/session`, `POST /ui/api/logout`, and on
  `/v1/conversations` list, create, get, `PATCH`, delete one, list messages, send a
  message and cancel. A message sent this way may not set `execution_mode` (other than
  `local_only`), `allow_cloud`, `allow_knowledge_cloud`, `tools_enabled`,
  `allow_mutations` or `knowledge`.

`GET /`, `GET /ui/` (including the `?token=` login link) and `GET /ui/assets/*` are
exempt, so the page loads and the sign-in screen can show. Requests without `Origin` or
`Sec-Fetch-*` headers are unchanged.

WebUI routes:

| Route | Use |
| --- | --- |
| `GET /` | Redirects (`307`) to `/ui/` |
| `GET /ui/?token=...` | Exchanges a one-time login token for the session cookie, then `303` to `/ui/` |
| `GET /ui/`, `GET /ui/assets/*` | The page and its content-hashed assets |
| `GET /ui/api/session` | `{authenticated, csrf_token, conversations_enabled, version}`; `401 WEBUI_UNAUTHORIZED` without a session |
| `POST /ui/api/logout` | Ends the session and clears the cookie |
| `POST /ui/api/login-token` | Used by `ein ui`: `Authorization: Bearer <secret from the runtime file>`; never reachable from a browser |

With `EINHERI_WEBUI_ENABLED=false` these routes return `404` and no session can exist, so
every browser request that is not from an allowlisted origin is rejected.

## Health

```bash
curl -s http://127.0.0.1:8090/health
```

## Readiness

```bash
curl -s http://127.0.0.1:8090/ready
```

## Models

```bash
curl -s http://127.0.0.1:8090/v1/models
```

## Chat

```bash
curl -s http://127.0.0.1:8090/v1/chat \
  -H 'content-type: application/json' \
  -d '{
    "messages": [
      {"role": "user", "content": "Explain Einheri in one sentence."}
    ],
    "force_model": "local-fast"
  }'
```

## Streaming Chat

```bash
curl -N http://127.0.0.1:8090/v1/chat/stream \
  -H 'content-type: application/json' \
  -d '{
    "messages": [
      {"role": "user", "content": "Give three concise adoption tips."}
    ],
    "force_model": "local-fast"
  }'
```

Native streaming emits server-sent events such as `response.started`,
`response.delta`, and `response.completed`.

## Conversations

Conversations keep history on the server. Each turn sends only the new message; Einheri
replays the active branch, oldest turns dropped first to fit the model's context budget.
History is stored by default. Set `EINHERI_CONVERSATIONS_ENABLED=false` to turn it off, in
which case these routes return `403 CONVERSATIONS_DISABLED`.

These routes follow the same [request requirements](#request-requirements) as every
other route. `POST /v1/conversations/{id}/cancel` takes no body.

Create a conversation:

```bash
curl -s http://127.0.0.1:8090/v1/conversations \
  -H 'content-type: application/json' \
  -d '{"title": "Release notes", "model_alias": "local-fast"}'
```

Send a message and stream the reply:

```bash
curl -N http://127.0.0.1:8090/v1/conversations/$ID/messages \
  -H 'content-type: application/json' \
  -d '{"content": "Draft a two-line summary."}'
```

The stream starts with `conversation.turn.started` (message ids and history counts). The
usual `response.started`, `knowledge.status`, `tool.completed`, `response.delta`, and
`response.completed` events follow. It ends with `conversation.turn.completed`,
`conversation.turn.cancelled`, or `conversation.turn.failed`, which carries the stored
assistant message. A failure also emits `response.error`.

Turn options apply to that turn only and are never stored: `model`, `execution_mode`,
`allow_cloud`, `allow_knowledge_cloud`, `sensitivity`, `knowledge`, `tools_enabled`,
`allow_mutations`, `temperature`, `max_tokens`, `task_type`. A conversation never
remembers that an earlier turn allowed cloud use.

| Method and path | Purpose |
| --- | --- |
| `POST /v1/conversations` | Create. Optional `title`, `workspace` (id, name, or root), `model_alias` |
| `GET /v1/conversations?limit=20&cursor=&archived=false` | List, pinned first. Follow `next_cursor` |
| `GET /v1/conversations/{id}` | Get one, including `busy` |
| `PATCH /v1/conversations/{id}` | `title`, `pinned`, `archived`, `model_alias`, `active_leaf_id` |
| `DELETE /v1/conversations/{id}` | Hard delete |
| `DELETE /v1/conversations?confirm=delete-all` | Hard delete every conversation |
| `GET /v1/conversations/{id}/messages` | Active branch, root first. Each message has `sibling_ids` |
| `POST /v1/conversations/{id}/messages` | `content`, optional `edit_of` (a user message id), turn options. SSE |
| `POST /v1/conversations/{id}/messages/{message_id}/regenerate` | Turn options. SSE |
| `POST /v1/conversations/{id}/cancel` | Stop the in-flight turn |
| `POST /v1/conversations/{id}/cloud-preview` | Redacted cloud preview, history included |
| `GET /v1/conversations/{id}/export?format=json` | Whole tree. `format=markdown` gives the active branch |

Edits and regenerations create branches: the earlier message stays and becomes a
sibling. Switch branches with `PATCH active_leaf_id`. One turn runs at a time per
conversation. A second turn gets `409 CONVERSATION_BUSY`.

Cancelling, or disconnecting during a local streaming turn, keeps the text streamed so
far with status `cancelled`. Cloud and tool turns finish their in-flight call first, so
the budget settles and tool records close, then store the result as `cancelled`.

The OpenAI-compatible endpoint stays stateless. See
[OpenAI-compatible API](openai-compatible.md).
