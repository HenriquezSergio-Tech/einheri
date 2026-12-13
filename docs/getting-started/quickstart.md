# Five-Minute Quickstart

This guide gets a fresh user to a local response after prerequisites are installed.

## 1. Install Ollama

Einheri does not bundle Ollama or models. Install Ollama from the Ollama project, start the
daemon, then verify it:

```bash
curl -s http://127.0.0.1:11434/api/tags
```

Install the configured local models yourself:

```bash
ollama pull qwen3:4b-instruct
ollama pull qwen3:8b
ollama pull qwen3-embedding:0.6b
```

## 2. Install the `ein` CLI

There are two ways to install. Use **A** to run Einheri and **B** to work on its code.

### A. Install a release wheel (recommended)

Download the wheel and its checksums from the
[v0.1.2 release](https://github.com/henriquezsergio728-tech/einheri/releases/tag/v0.1.2),
then verify the wheel before installing it:

```bash
mkdir -p ~/einheri-release && cd ~/einheri-release
curl -fLO https://github.com/henriquezsergio728-tech/einheri/releases/download/v0.1.2/einheri-0.1.2-py3-none-any.whl
curl -fLO https://github.com/henriquezsergio728-tech/einheri/releases/download/v0.1.2/SHA256SUMS
sha256sum -c SHA256SUMS --ignore-missing
```

Expected output: `einheri-0.1.2-py3-none-any.whl: OK`. Do not install the wheel if the check
fails. `--ignore-missing` skips the sdist and SBOM entries that you did not download.

Install it as an isolated tool and check that it works:

```bash
uv tool install ~/einheri-release/einheri-0.1.2-py3-none-any.whl && ein --version
```

Expected output: `einheri 0.1.2`.

- Einheri releases are currently marked as prereleases, and GitHub's
  `releases/latest/download/...` URLs skip prereleases. Use the versioned URLs above.
- Pass the wheel's **absolute** path. A relative path like `./einheri-...whl` is resolved
  from your current directory and fails with `Distribution not found` elsewhere.
- If the install succeeds but `ein: command not found` appears, `~/.local/bin` isn't on
  your `PATH`. Run `uv tool update-shell` and open a new terminal.
- To upgrade or reinstall: `uv tool install --force <path-to-wheel>`
- To remove it: `uv tool uninstall einheri`

### B. Run from source (development)

```bash
git clone https://github.com/henriquezsergio728-tech/einheri.git ~/einheri && cd ~/einheri && uv sync --extra dev && uv run ein --version
```

`--extra dev` installs the test and lint tools. They are declared as an optional extra in
`pyproject.toml`, so `uv sync --dev` does not install them. Run `uv` commands **inside the
repo**, because `uv` looks for `pyproject.toml` in the current directory or a parent. In
this mode, prefix every command with `uv run` (for example `uv run ein doctor`).

To contribute changes, fork the repository first; see [CONTRIBUTING.md](../../CONTRIBUTING.md).

## 3. Diagnose First Run

```bash
ein doctor
```

Fix any `FAIL` items first. `WARN` items usually name the next command, such as `ein init`
or `ollama pull qwen3:4b-instruct`.

## 4. Ask a Plain Local Question

```bash
ein ask \
  "Explain in two short sentences what authentication and authorization mean." \
  --model local-fast \
  --no-knowledge
```

## 5. Start the API Server

In one terminal:

```bash
ein serve --host 127.0.0.1 --port 8090
```

In another terminal:

```bash
curl -s http://127.0.0.1:8090/health
curl -s http://127.0.0.1:8090/ready
curl -s http://127.0.0.1:8090/v1/models
```

### Open the WebUI

When it starts, `ein serve` prints a one-time login link:

```text
webui: http://127.0.0.1:8090/ui/?token=...
```

Open that link in your browser. It signs this browser in and drops the token from the
address bar. The link works once and expires after 10 minutes; to get a new one while the
server runs, run `ein ui` in another terminal. Sessions end when the server restarts.

Open the link from the terminal, or paste it into the address bar. Links to Einheri from
other websites are rejected by design, so a page elsewhere cannot open or drive your local
Einheri. Opening `/health` or `/v1/models` directly in a browser tab is rejected for the
same reason; use `curl` for those.

The WebUI ships in the next release. On 0.1.2, skip this step.

## 6. Register a Workspace

Any local directory can be a workspace. Git is optional.

```bash
mkdir -p /tmp/einheri-demo-workspace
cat > /tmp/einheri-demo-workspace/notes.md <<'EOF'
Einheri is a governed, local-first AI runtime for applications and engineering environments.
Its host policy determines whether proposed actions are allowed.
EOF
cd /tmp/einheri-demo-workspace
ein init --name demo-workspace
```

## 7. Ask a Grounded Question

```bash
ein ask "What determines whether actions are allowed?" --model local-fast
```

If files change later:

```bash
ein index
```
