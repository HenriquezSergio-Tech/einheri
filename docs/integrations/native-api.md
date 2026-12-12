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
