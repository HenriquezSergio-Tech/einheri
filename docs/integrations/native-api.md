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

Every route, including `/health` and `/ready`, checks three request properties before it
runs:

- **Host.** The `Host` header must be a loopback name (`127.0.0.1`, `localhost` or
  `[::1]`, on any port) or be listed in `EINHERI_API_ALLOWED_HOSTS`.
- **Origin.** A request that carries an `Origin` header is accepted only if that origin
  is listed in `EINHERI_API_ALLOWED_ORIGINS`. No origin is accepted by default, including
  loopback origins. Requests without an `Origin` header, such as those from `curl`, the
  `ein` CLI, the Python SDK or other server-side clients, are unaffected.
- **Content type.** A `POST`, `PUT` or `PATCH` request that has a body must send
  `Content-Type: application/json` (parameters such as `charset` and `+json` subtypes
  are accepted). A `POST` without a body, such as `POST /v1/workspaces/{workspace}/index`,
  needs no content type.

A rejected request receives `403` with error code `REQUEST_BOUNDARY_REJECTED`, and
`details.check` names the failed check (`host`, `origin` or `content_type`):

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
