# External Consumer Acceptance Plan

Codex does not run this Phase 6F manual gate. Run it after implementation review.

```bash
rm -rf /tmp/einheri-consumer
mkdir -p /tmp/einheri-consumer
cp -R examples/python-client /tmp/einheri-consumer/python-client
cp -R examples/openai-compatible /tmp/einheri-consumer/openai-compatible
cp -R examples/reference-consumer /tmp/einheri-consumer/reference-consumer
cp -R examples/mcp-tool /tmp/einheri-consumer/mcp-tool
```

Install Einheri into an external virtual environment:

```bash
python -m venv /tmp/einheri-consumer/venv
/tmp/einheri-consumer/venv/bin/python -m pip install dist/einheri-0.1.2-py3-none-any.whl
/tmp/einheri-consumer/venv/bin/ein --version
```

Start Einheri:

```bash
XDG_DATA_HOME=/tmp/einheri-consumer/xdg/data \
XDG_CONFIG_HOME=/tmp/einheri-consumer/xdg/config \
XDG_CACHE_HOME=/tmp/einheri-consumer/xdg/cache \
/tmp/einheri-consumer/venv/bin/ein serve --host 127.0.0.1 --port 8090
```

Run the Python SDK example:

```bash
cd /tmp/einheri-consumer/python-client
EINHERI_BASE_URL=http://127.0.0.1:8090 \
/tmp/einheri-consumer/venv/bin/python app.py
```

Run the OpenAI-compatible example:

```bash
cd /tmp/einheri-consumer/openai-compatible
EINHERI_BASE_URL=http://127.0.0.1:8090 \
/tmp/einheri-consumer/venv/bin/python raw_http.py
```

Run the reference consumer:

```bash
cd /tmp/einheri-consumer/reference-consumer
EINHERI_BASE_URL=http://127.0.0.1:8090 \
/tmp/einheri-consumer/venv/bin/python consumer.py
```

Configure the MCP example:

```bash
/tmp/einheri-consumer/venv/bin/ein mcp remove demo-add --yes || true
/tmp/einheri-consumer/venv/bin/ein mcp add demo-add \
  --command /tmp/einheri-consumer/venv/bin/python \
  --arg /tmp/einheri-consumer/mcp-tool/server.py \
  --cwd /tmp/einheri-consumer/mcp-tool
/tmp/einheri-consumer/venv/bin/ein mcp refresh demo-add
/tmp/einheri-consumer/venv/bin/ein mcp tools demo-add
/tmp/einheri-consumer/venv/bin/ein tools run mcp.demo-add.add '{"a":37,"b":58}' --json
/tmp/einheri-consumer/venv/bin/ein mcp allow-tool demo-add add
/tmp/einheri-consumer/venv/bin/ein mcp enable demo-add
/tmp/einheri-consumer/venv/bin/ein mcp tools demo-add
/tmp/einheri-consumer/venv/bin/ein tools run mcp.demo-add.add '{"a":37,"b":58}' --json
/tmp/einheri-consumer/venv/bin/ein tools run mcp.demo-add.echo '{"text":"hello"}' --json
```

Acceptance requires no `PYTHONPATH`, no source checkout imports, and no files read from the
Einheri repository except copied examples and the release wheel.

## Phase 6F Observed Acceptance

Manual Phase 6F adoption acceptance proved:

- external wheel install worked outside the source tree
- Einheri imported from disposable site-packages
- installed CLI, `ein doctor`, local inference, and `ein serve` worked
- `/health`, `/v1/models`, native `/v1/chat`, OpenAI-compatible non-streaming, and
  OpenAI-compatible streaming worked
- Python SDK external example passed with `PYTHONPATH` unset
- OpenAI-compatible external example passed with `PYTHONPATH` unset
- reference consumer passed after the bounded prompt/token repair
- MCP external example passed without adding Trio as a production dependency
- discovery did not grant authority
- before grant, `mcp.demo-add.add` was denied with `TOOL_NOT_FOUND`
- after explicit `allow-tool` and `enable`, only `mcp.demo-add.add` was invokable
- `add(37,58)` returned `95`
- ungranted `mcp.demo-add.echo` remained denied

Before grant, the imported MCP tool is not exposed in the executable host-tool registry and
direct invocation is denied with `TOOL_NOT_FOUND`. After explicit `allow-tool` and `enable`,
only the granted `mcp.demo-add.add` tool is invokable.

`mcp_reuse_enabled=false` is non-blocking for Phase 6F adoption because connection reuse is
an operational optimization already covered by Phase 6D lifecycle and operations work.
