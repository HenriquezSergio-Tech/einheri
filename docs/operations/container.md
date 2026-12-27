# Container

The OCI image definition builds the WebUI in a Node stage (pinned by digest), builds the
Einheri wheel with those assets, and installs the wheel into a slim Python runtime that
runs as a non-root user. Node is not in the final image. The image does not bundle Ollama
or model weights.

Build it with Podman in the Docker image format:

```bash
podman build --format docker -t einheri:local .
```

Podman's default OCI image format has no health check field, so a plain `podman build`
drops the image's `HEALTHCHECK` (with a warning). `--format docker` keeps it.

The container command keeps the native API bound to `127.0.0.1` inside the container. For
local-only Linux operation, prefer host networking when that boundary is desired:

```bash
podman run --rm --network host -v einheri-data:/data einheri:local
```

If using port publishing, publish only to host loopback:

```bash
podman run --rm -p 127.0.0.1:8090:8090 -v einheri-data:/data einheri:local
```

Containerized Einheri reaches Ollama through the configured `EINHERI_OLLAMA_URL`; Ollama
remains an external local provider.

## WebUI

The one-time WebUI login link appears in the container log (`podman logs <name>`). For a
new link while the container runs:

```bash
podman exec <name> ein ui
```

`ein ui` finds the server through `serve-<port>.json` under the data volume
(`/data/einheri/run/`), so it must run inside the same container. Open the link on the
host; with `-p 127.0.0.1:8090:8090` or host networking the browser's origin is
`http://127.0.0.1:8090`, which is the server's own origin.
