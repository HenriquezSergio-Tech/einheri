# Contributing

Einheri accepts contributions under the MIT License. By submitting a contribution with a
Developer Certificate of Origin sign-off, you certify that you have the right to submit the
contribution under the project's MIT License.

No Contributor License Agreement is required.

Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
Security vulnerabilities are never reported in public issues; see [SECURITY.md](SECURITY.md).

## Finding Something to Work On

- [TODO.md](TODO.md) is the prioritized engineering backlog. Priority 1 items are written
  for external contributors, and each lists its area, acceptance criteria, and expected
  experience level.
- Issues labeled `good first issue` or `help wanted` are open for contribution.
- Comment on an issue before starting larger work, so nobody duplicates effort.
- Discuss major architectural, security, compatibility, or breaking changes in an issue
  before implementation.

## Development Setup

Prerequisites:

- Git
- Python 3.12 or newer. CI tests 3.12 and 3.13.
- [uv](https://docs.astral.sh/uv/). Dependencies are pinned in `uv.lock`.
- Linux is the validated platform. macOS may work but is not yet validated (see `TODO.md`
  `P1-04`).
- Ollama is **not** required for the test suite. It is only needed for manual end-to-end
  checks against real local models.
- Node.js LTS (the version in `webui/.nvmrc`), only for WebUI work and release builds. The
  Python test suite does not need Node: it serves the UI from a fixture directory.

Fork the repository on GitHub, then clone your fork:

```bash
git clone https://github.com/<your-user>/einheri.git
cd einheri
git remote add upstream https://github.com/henriquezsergio728-tech/einheri.git
git switch -c my-focused-change
```

Install the locked development environment and check the CLI:

```bash
UV_CACHE_DIR=/tmp/einheri-uv-cache uv sync --extra dev
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run ein --version
```

`UV_CACHE_DIR` is optional. It keeps uv's cache out of your home directory. Keep the
project environment at the default `.venv/` location: several MCP tests launch fixture
servers with `.venv/bin/python` (see `TODO.md` `P1-01`).

Keep your branch current with `upstream/main`:

```bash
git fetch upstream
git rebase upstream/main
```

## Local Gates

Before requesting review, run the relevant local gates. These are the same commands that
the `quality` job in `.github/workflows/ci.yml` runs on Python 3.12 and 3.13:

```bash
UV_CACHE_DIR=/tmp/einheri-uv-cache uv sync --extra dev
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run ruff check .
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run ruff format --check .
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run pytest -q
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run python -m compileall -q src
git diff --check
```

To check another Python version, set `UV_PYTHON`, for example `UV_PYTHON=3.13`. Otherwise
`uv run` follows `.python-version`.

### WebUI

The browser UI lives in `webui/` (TypeScript, Preact, Vite). Its build output goes to
`src/einheri/webui/static/`, which is gitignored and shipped in the wheel and sdist.

```bash
cd webui
npm ci --ignore-scripts   # install exactly what package-lock.json pins
npm run typecheck         # tsc, strict
npm run lint              # eslint; forbids raw-HTML sinks outside components/Markdown.tsx
npm test                  # vitest: SSE parser, sanitization, stop flow
npm run build             # writes ../src/einheri/webui/static/
npm run watch             # rebuild on change; reload the page served by `ein serve`
```

These are the commands of the `WebUI` job in `.github/workflows/ci.yml`. Develop against
`ein serve` (`npm run watch` in one terminal, `uv run ein serve` in another) rather than a
Vite dev server: the API rejects requests from other origins, including other local ports.

Model output is untrusted. Render it only through `src/markdown.ts`, keep every
user-facing string in `src/strings.ts`, and add no inline scripts or styles (the UI's
Content-Security-Policy has no `unsafe-inline`). A new npm dependency needs a written
justification in the pull request; dependencies that ship in the bundle also appear in
`THIRD_PARTY_LICENSES.md` and the release SBOM.

For release-impacting changes, also run:

```bash
scripts/release-check.sh
```

That script additionally runs the WebUI checks and build (it needs Node), builds the wheel
and sdist, verifies their contents with `scripts/verify-dist.py`, and generates checksums,
an SBOM, and a release manifest. CI's `build` job does the same.

The standard test suite must not require a running Ollama server, model weights, a GPU,
cloud credentials, or live MCP servers. Tests that need a live local Ollama must use the
`ollama` pytest marker. They are excluded from required CI and run manually.

Focused tests are preferred while iterating:

```bash
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run pytest -q tests/unit/test_phase6f_adoption.py
UV_CACHE_DIR=/tmp/einheri-uv-cache uv run pytest -q tests/unit/test_cli.py::test_cli_help_uses_current_product_terms
```

Add tests near the behavior they protect.

## DCO Sign-Off

Developer Certificate of Origin 1.1 sign-off is required for every commit:

```bash
git commit -s
```

The sign-off adds a `Signed-off-by` line to the commit message. The name and email must
match the commit author. Use your real name or a consistent public identity. The DCO text
is at <https://developercertificate.org/>.

CI checks every commit in a pull request (`scripts/check-commits.sh`). To fix commits that
are missing a sign-off:

```bash
git rebase --signoff upstream/main
git push --force-with-lease
```

Contributions without DCO sign-off may be returned for correction before review.

## Commit Conventions

Follow the style already in the history:

- Write the subject line in the imperative, sentence case, without a trailing period,
  ideally under 72 characters. Examples: `Add MCP export example`,
  `Harden workspace symlink checks`, `Fix doctor output for missing models`.
- Use the body to explain *why*, and wrap it at about 72 characters.
- Reference issues or backlog items in the body, for example `Closes #42` or `TODO P1-02`.
- Keep one logical change per commit. Do not mix formatting churn with behavior changes.
- End with the `Signed-off-by` trailer from `git commit -s`.

## Pull Requests

External contributions should use pull requests. The canonical `main` branch is
maintainer-controlled. Fork the repository or create a focused feature branch, then open a
pull request with a clear summary, motivation, tests performed, and documentation impact.
The pull request template lists the expected sections, including security and authority
impact and breaking changes.

Focused PRs are preferred over unrelated multi-feature changes. Major architectural,
security, compatibility, or breaking changes should be discussed before implementation.
Behavioral changes need tests. User-facing changes need documentation. Release-significant
changes should update `CHANGELOG.md` under "Unreleased" where appropriate.

CI must pass before merge. A pull request runs:

- `Quality (Python 3.12)` and `Quality (Python 3.13)`: lint, format, tests, compile, and
  whitespace checks
- `Build distributions`: wheel and sdist build, artifact verification, and an installed
  CLI smoke test
- `Commit checks (DCO and whitespace)`: sign-off on every commit

Do not include secrets, local databases, generated `dist/` artifacts, local model files,
caches, absolute developer paths, or unrelated formatting churn.

## Documentation Requirements

Public documentation changes should update the relevant file under `docs/` and, when
useful, the documentation index at `docs/README.md`. Local Markdown links are checked by
`tests/unit/test_phase6f_adoption.py`. Verify any commands you document by running them.

Public examples belong under `examples/` and must run as external consumers without
`PYTHONPATH` or imports from `einheri.api`, `einheri.cli`, `einheri.orchestration`, or other
server internals.

Keep claims accurate. Einheri is in technical beta. Do not describe it as GA, production
certified, or fully OpenAI API compatible.

Architecture references:

- `docs/getting-started/concepts.md` for public concepts
- `docs/security/security-model.md` for approachable authority guidance
- `docs/security/trust-invariants.md` for the formal contract
- `docs/architecture/` for maintainer-level internals

## High-Risk Changes

The permanent security rule is:

```text
MODEL PROPOSES
HOST AUTHORIZES
EXECUTOR ACTS
AUDIT RECORDS
```

No contribution may weaken these invariants merely to make a feature easier.
Contributor-authored tests, prompts, or fixtures cannot redefine the trust contract. A pull
request that touches authority-sensitive behavior needs maintainer review even if its own
tests pass.

The following areas require explicit maintainer review:

- tool authority
- mutation and approval semantics
- authentication
- authorization
- MCP import, export, and grants
- cloud authorization
- workspace confinement
- privacy and redaction
- schema migrations
- backup and restore
- release security, including `.github/workflows/` and `scripts/` used by CI
- compatibility and security boundaries

If you discover a vulnerability while working on a change, stop and report it privately as
described in [SECURITY.md](SECURITY.md). Do not describe it in a public PR, commit message,
or test name until a fix is released.

Changes to CI workflows must keep least-privilege `permissions`, pin actions to full commit
SHAs, and never introduce repository secrets into pull request jobs.

## Review And Acceptance

A maintainer reviews pull requests as time allows. There is no guaranteed response time
during the beta. Typical flow:

1. CI runs automatically. First-time contributors may need a maintainer to approve the
   workflow run.
2. A maintainer triages scope and fit, and may ask for an issue discussion first.
3. Review comments are addressed with new commits or a signed-off rebase.
4. Once approved and green, a maintainer merges.

Passing tests does not guarantee acceptance. Maintainers may request changes, request
additional tests, ask to split oversized PRs, reject out-of-scope changes, reject unsafe
changes, reject changes that conflict with the architecture, or close abandoned PRs after
reasonable inactivity.

Releases are cut by maintainers only. See
[docs/release/release-process.md](docs/release/release-process.md).
