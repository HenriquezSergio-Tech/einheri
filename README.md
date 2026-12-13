# Einheri

[![CI](https://github.com/henriquezsergio728-tech/einheri/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/henriquezsergio728-tech/einheri/actions/workflows/ci.yml)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-technical%20beta-orange)](docs/release/beta-readiness.md)

Einheri is a governed, local-first AI runtime for applications and engineering
environments.

The model proposes actions. Einheri's host policy determines authority.

## What Problem It Solves

Applications increasingly want an AI model that can read local documents, call tools, and
talk to other systems. The usual approach gives the model's output a direct path to those
capabilities. Then a prompt, a retrieved document, or a tool result can steer the system
into doing things nobody authorized.

Einheri sits between your applications and your models, and keeps those decisions with the
host:

- **Local first.** Inference runs on your machine through Ollama by default. Workspace
  knowledge is indexed and stored locally in SQLite. Nothing leaves the machine unless
  policy explicitly allows it.
- **Governed.** Tools, MCP servers, cloud models, and workspace access are host-controlled
  capabilities. A model can ask for them. It cannot grant them to itself.
- **One runtime, many clients.** The same policy applies whether a request comes from the
  `ein` CLI, the native HTTP API, the OpenAI-compatible subset, the Python SDK, or MCP.

## Trust Model

```text
MODEL PROPOSES      text, tool calls, mutation requests
HOST AUTHORIZES     deterministic policy, grants, workspace roots, cloud consent, approvals
EXECUTOR ACTS       only host-authorized operations, through named bounded capabilities
AUDIT RECORDS       decision metadata, without prompt text or secrets
```

Core authority rules:

- model selection is not authority selection
- authentication is not authorization
- prompt text cannot grant itself new authority
- tool output and retrieved knowledge cannot grant new authority
- compatibility endpoints do not bypass host policy
- mutating tools need explicit exposure plus a one-time, precondition-bound approval

Read the approachable [security model](docs/security/security-model.md) or the formal
[trust invariants](docs/security/trust-invariants.md).

## Architecture

```text
 ein CLI · native HTTP/SSE API · OpenAI-compatible subset · Python SDK · MCP clients
                                   │
                                   ▼
 ┌───────────────────────────────── Einheri ─────────────────────────────────┐
 │ host policy · client grants · workspace confinement · approvals · budgets │
 │ orchestration · knowledge retrieval · tool executor · audit (SQLite)      │
 └───────┬──────────────────────┬──────────────────────┬─────────────────────┘
         ▼                      ▼                      ▼
  Ollama (local)     LiteLLM gateway (cloud,   native tools · imported
                     opt-in, budgeted)         stdio MCP servers
```

More detail: [concepts](docs/getting-started/concepts.md) and
[architecture notes](docs/README.md#architecture).

## Capabilities

Implemented in `0.1.2`:

- local-first inference through Ollama
- optional governed cloud escalation through a local LiteLLM gateway, disabled by default,
  with per-request and daily budgets
- workspace knowledge indexed from local text, code, and configuration files, with grounded
  answers that cite evidence
- governed native tools, with approval required for mutation
- governed MCP import (local stdio servers) and MCP server export
- native HTTP API with SSE streaming
- an OpenAI-compatible chat completions subset
- a small Python HTTP client (SDK)
- persistent SQLite state with schema migrations, plus backup and restore
- deployment as a foreground server, a user systemd service, or a container

Einheri does not bundle Ollama or model weights. Install and manage local model providers
separately.

## Requirements

- Linux. This is the validated platform. Others are untested; see [TODO.md](TODO.md) `P1-04`.
- Python 3.12 or newer
- [uv](https://docs.astral.sh/uv/) (recommended) or another pip-compatible installer
- [Ollama](https://ollama.com/) with the default local models:
  `qwen3:4b-instruct`, `qwen3:8b`, `qwen3-embedding:0.6b`

## Quick Start

Start with the copy/paste guide:

- [Five-Minute Quickstart](docs/getting-started/quickstart.md)
- [Installation](docs/getting-started/installation.md)
- [Troubleshooting](docs/getting-started/troubleshooting.md)

Install from a release wheel. Download it with `SHA256SUMS` from
[GitHub Releases](https://github.com/henriquezsergio728-tech/einheri/releases), then:

```bash
sha256sum -c SHA256SUMS --ignore-missing
uv tool install ./einheri-0.1.2-py3-none-any.whl
```

After installing Einheri and the Ollama models, a plain local prompt looks like this:

```bash
ein doctor
ein ask "Explain what Einheri does in two short sentences." --model local-fast --no-knowledge
```

To run the HTTP API:

```bash
ein serve --host 127.0.0.1 --port 8090
curl -s http://127.0.0.1:8090/health
```

## WebUI

Not in a release yet: the WebUI is on `main` and ships in the next release.

`ein serve` also serves a browser chat UI at `/ui/`, with a conversation sidebar,
streaming replies, stop, a model picker, and light and dark themes. Replies run on your
local models, and conversations are saved locally (`EINHERI_CONVERSATIONS_ENABLED`).

```bash
ein serve
# webui: http://127.0.0.1:8090/ui/?token=...   <- open this link
```

The printed link signs this browser in once and expires after 10 minutes. For a new link
while the server runs, use `ein ui`. Links to Einheri from other websites are rejected by
design. Cloud use, tools, approvals and knowledge are not available from the browser yet.
Set `EINHERI_WEBUI_ENABLED=false` to turn the UI off. See
[docs/architecture/webui.md](docs/architecture/webui.md) for how sessions and the browser
boundary work.

## Knowledge

Register any local directory as a workspace and index knowledge from local files:

```bash
cd /path/to/your/workspace
ein init --name my-workspace
ein ask "What is this workspace about?" --model local-fast
```

Git is optional. Einheri can index ordinary directories, notes, docs, and projects.
Retrieved content is treated as untrusted reference data.

## Integration

### Native API

See [Native API docs](docs/integrations/native-api.md) for health, readiness, models,
chat, and SSE streaming endpoints.

### Python SDK

Einheri includes a small HTTP client. It connects to a running Einheri server and does not
import server internals.

```python
from einheri import EinheriClient

with EinheriClient("http://127.0.0.1:8090") as client:
    print(client.health())
    print(client.chat("Say hello in one sentence.", model="local-fast")["content"])
```

See [Python SDK docs](docs/integrations/python-sdk.md) and
[examples/python-client](examples/python-client/).

### OpenAI-Compatible API

Einheri implements an OpenAI-compatible chat completions subset for generic consumers:

```bash
curl -s http://127.0.0.1:8090/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model":"local-fast","messages":[{"role":"user","content":"Hello"}]}'
```

Only the documented subset is supported. It is not a full OpenAI API implementation. See
[OpenAI-compatible docs](docs/integrations/openai-compatible.md) and
[examples/openai-compatible](examples/openai-compatible/).

### Tools & MCP

Einheri can expose governed native tools and import local stdio MCP servers. Importing an
MCP server does not grant authority by itself; the host policy must still allow individual
tools. Einheri can also export governed tools as an MCP server, where unknown clients have
zero authority until granted.

Start with [MCP integration docs](docs/integrations/mcp.md) and
[examples/mcp-tool](examples/mcp-tool/).

## Running as a Service

Einheri can run as a foreground server, user systemd service, or container:

- [systemd operations](docs/operations/systemd.md)
- [container operations](docs/operations/container.md)
- [backup and restore](docs/operations/backup-restore.md)

Keep the API bound to loopback unless you have configured authentication and understand
the exposure.

## Security Limitations

Einheri governs what model output can *cause*. It does not make models trustworthy.

- **Model output can still be wrong or manipulated.** Prompt injection can change what a
  model *says*. The trust model prevents it from gaining authority, but answers still need
  human judgment.
- **Imported MCP servers are local processes.** Einheri governs which of their tools may be
  called. The server process itself runs with the operating-system privileges of the user
  running Einheri. Only import servers you trust.
- **Cloud use sends data off the machine.** When you enable cloud routing, permitted content
  goes to your configured provider through LiteLLM. Redaction reduces, but cannot eliminate,
  exposure.
- **Network exposure is the operator's responsibility.** Defaults bind to `127.0.0.1`.
- **Beta software.** No independent security audit has been published.

Report vulnerabilities privately. See [SECURITY.md](SECURITY.md).

## Project Status

Einheri `0.1.2` is a **technical beta**. The technical beta checklist is complete (see
[beta readiness](docs/release/beta-readiness.md)). It is not GA, carries no production
certification, and is not published on PyPI. APIs and configuration may change before 1.0.
Release-significant changes are recorded in [CHANGELOG.md](CHANGELOG.md).

Einheri began as a history-preserving extraction of the governed AI service in the
Valhalla project and is now developed independently. Valhalla integrates with it only
through public HTTP, MCP, SDK, and workspace interfaces. See [provenance](docs/provenance.md)
and the [Valhalla consumer contract](docs/integrations/valhalla.md).

## Documentation

Use [docs/README.md](docs/README.md) as the documentation map.

Key guides:

- [Concepts](docs/getting-started/concepts.md)
- [Native API](docs/integrations/native-api.md)
- [Python SDK](docs/integrations/python-sdk.md)
- [OpenAI-compatible API](docs/integrations/openai-compatible.md)
- [Beta readiness](docs/release/beta-readiness.md)

## Contributing

Contributions are welcome. Einheri is MIT licensed. Contributions require Developer
Certificate of Origin sign-off (`git commit -s`) and do not require a Contributor License
Agreement.

- [CONTRIBUTING.md](CONTRIBUTING.md): setup, local gates, DCO, and review process
- [TODO.md](TODO.md): prioritized backlog, with Priority 1 items scoped for external
  contributors
- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- [SECURITY.md](SECURITY.md)

## License

MIT. See [LICENSE](LICENSE).
