# Einheri Engineering Backlog

This is the working backlog for Einheri `0.1.0` (technical beta). Each item is written so it
can be copied into a GitHub Issue. Use the item ID (for example `P1-03`) in issue titles and
pull requests.

**Status legend**

- **Implemented**: the capability exists today; the item extends, tests, or documents it.
- **Planned**: the maintainer intends to do this, but no date or release is committed.
- **Exploratory**: an idea that needs design discussion before anyone writes code. It is
  not a roadmap commitment.

Nothing in this file is a release promise. Items that touch authority-sensitive areas
(tools, approvals, authentication, authorization, MCP grants, cloud routing, workspace
confinement, privacy, migrations, backup, release security) need maintainer agreement on
the design **before** implementation. See [CONTRIBUTING.md](CONTRIBUTING.md).

Contributor types: **beginner** (good first issue), **intermediate**, **advanced**,
**maintainer** (needs repository-owner access or a maintainer decision).

---

## Priority 0: Public launch blockers

These must be resolved before the public announcement. They need repository-owner access
and are tracked step by step in
[docs/release/github-publication.md](docs/release/github-publication.md).

Priority 0 is split by repository visibility. On a GitHub Free plan, a **private**
repository does not offer private vulnerability reporting. Rulesets and deployment
environments are not enforced there, and secret scanning and push protection are not
free. So:

- **P0a** items are done while the repository is still private. They gate the visibility
  change.
- **P0b** items need the repository to be public. They gate the announcement.

### P0a: Before the visibility change

#### P0a-01: Designate a Code of Conduct enforcement contact

- **Status:** Done (2026-11-30). The maintainer's existing email is the enforcement contact in
  `CODE_OF_CONDUCT.md`.
- **Description:** [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) is Contributor Covenant 2.1 with
  the enforcement contact left as an explicit placeholder. A private contact method is
  needed before conduct reports can be handled.
- **Expected outcome:** A private contact method that the maintainer has chosen and
  committed to monitoring.
- **Area:** `CODE_OF_CONDUCT.md`, `docs/release/beta-readiness.md`
- **Dependencies:** None
- **Skills:** Community management
- **Acceptance criteria:** The placeholder is replaced with a working private contact. The
  beta-readiness governance checkbox is ticked. Nobody other than the maintainer is named
  without their consent.
- **Contributor type:** Maintainer

#### P0a-02: First CI run on `main`

- **Status:** Done (2026-11-30). Evidence:
  - The push run `46568074319` and the `workflow_dispatch` run `46568795014` on `2cb9576`
    succeeded.
  - On PR #2, unsigned commit `b1d696e` failed `Commit checks (DCO and whitespace)` with
    "Missing DCO sign-off". After `git rebase --signoff`, `6140171` passed all 4 checks.
  - Actions are restricted to GitHub-owned actions, with SHA pinning required.
  - The check names to require in P0b-02 are `Quality (Python 3.12)`,
    `Quality (Python 3.13)`, `Build distributions`, and `Commit checks (DCO and whitespace)`.
- **Description:** `.github/workflows/ci.yml` was validated locally only: YAML structure,
  actionlint, commands, and scripts. It has not run on GitHub. The first runs must confirm
  caching, the Python 3.12/3.13 matrix, artifact upload, and the DCO job on a pull request.
  Actions runs on private repositories using the plan's included minutes.
- **Expected outcome:** Green CI on `main`, and the job names needed later for required
  checks (P0b-02) are established.
- **Area:** `.github/workflows/ci.yml`, `scripts/check-commits.sh`, `scripts/verify-dist.py`
- **Dependencies:** None
- **Skills:** GitHub Actions
- **Acceptance criteria:** The push to `main` and a `workflow_dispatch` run both pass. A
  test PR with an unsigned commit fails `Commit checks (DCO and whitespace)`, and the same
  PR passes after `git rebase --signoff`. `release.yml` is exercised later, by P0b-06.
- **Contributor type:** Maintainer

#### P0a-03: Configure repository metadata and labels

- **Status:** Done (2026-11-30). Verified with `gh`: the description matches `pyproject.toml`; the
  topics `ai`, `ai-governance`, `fastapi`, `llm`, `local-first`, `mcp`, `ollama`, and
  `python` are set; Projects and Wiki are disabled; and all 7 labels exist.
- **Description:** Set the description, topics, and optional website. Create the labels the
  issue forms apply (`bug`, `enhancement`, `documentation`, `security-hardening`,
  `needs-triage`) and optionally `good first issue` and `help wanted`. GitHub silently
  drops labels that do not exist.
- **Expected outcome:** The repository looks finished on its first public view, and new
  issues arrive labeled.
- **Area:** GitHub settings, `.github/ISSUE_TEMPLATE/`
- **Dependencies:** None
- **Skills:** GitHub administration
- **Acceptance criteria:** Each issue form creates an issue with its labels applied
  (testable while private).
- **Contributor type:** Maintainer

#### P0a-04: Verify license and provenance of the extracted history

- **Status:** Done (2026-11-30). Valhalla's extraction commit `f231f967` has no LICENSE file or
  license metadata, so MIT is not inherited from Valhalla. Instead, the copyright holder
  (Serge728, owner of both projects) licenses the extracted code under MIT. Recorded in
  `docs/provenance.md`.
- **Description:** Einheri's history begins with commits extracted from Valhalla
  (`services/ai`; see [docs/provenance.md](docs/provenance.md)). Before publication, confirm
  that the copyright holder of that Valhalla code agrees to its publication under MIT, and
  that `Serge728` is the correct copyright line in [LICENSE](LICENSE). No third-party code
  was found vendored in the tree.
- **Expected outcome:** A documented, owner-confirmed basis for publishing the full history
  under MIT.
- **Area:** `LICENSE`, `docs/provenance.md`
- **Dependencies:** None
- **Skills:** Open-source licensing
- **Acceptance criteria:** The maintainer confirms. `docs/provenance.md` notes the license
  basis if anything is clarified.
- **Contributor type:** Maintainer

#### P0a-05: Accept history contents and author-email exposure

- **Status:** Done (2026-11-30). The maintainer accepts that the author email is visible in the
  history.
- **Description:** A local scan of all history found no credentials, databases, model
  weights, or caches. The only private-key strings are test fixtures. Every historical
  commit carries the author's name and email address. Both become public with the
  repository and cannot be removed without rewriting history, which this project does not
  do. Only commits pushed from now on can use a GitHub `noreply` address.
- **Expected outcome:** An informed, explicit decision before the history becomes public.
- **Area:** Whole history
- **Dependencies:** None
- **Skills:** Repository security
- **Acceptance criteria:** The maintainer re-runs or reviews the history scan and accepts
  the author-email exposure. Optionally, the maintainer sets a `noreply` commit email for
  future commits.
- **Contributor type:** Maintainer

#### P0a-06: Local documentation link check

- **Status:** Done (2026-12-01). The link test passed in CI (P0a-02 runs). The README render was
  checked against GitHub's rendered README on `main`:
  - all 28 relative links resolve
  - all 19 in-page anchors exist
  - the architecture diagram renders intact in a code block
  - the CI badge shows `passing`
- **Description:** `tests/unit/test_phase6f_adoption.py` verifies local Markdown links in
  root Markdown files, `docs/`, `examples/`, and `.github/`, and runs in CI. External links
  that only resolve once the repository is public (the advisory form, badges) are checked
  in P0b-07. See P1-12 for automating external link checks.
- **Expected outcome:** No broken relative links in the repository when it goes public.
- **Area:** `*.md`, `docs/`, `.github/`
- **Dependencies:** P0a-02
- **Skills:** Documentation
- **Acceptance criteria:** The link test passes in CI on `main`. Relative links also render
  correctly in the GitHub UI while the repository is private.
- **Contributor type:** Maintainer

#### P0a-07: Decide mirror policy for Codeberg and stale branches

- **Status:** Decided (2026-11-30). Codeberg stays a push-synced mirror of GitHub. The remaining
  action is to update the Codeberg description to point to GitHub when the repository goes
  public (step 13 of the publication guide).
- **Description:** GitHub is now primary and Codeberg is a secondary mirror. The Codeberg
  `windows` branch (identical to `main` at `cf9db37`) was not pushed to GitHub. Decide
  whether the mirror is push-synced or archived with a pointer to GitHub, and whether the
  `windows` branch should be deleted on Codeberg.
- **Expected outcome:** One documented source of truth, with no diverging mirrors.
- **Area:** Remotes, `docs/release/github-publication.md`
- **Dependencies:** None
- **Skills:** Git administration
- **Acceptance criteria:** The policy is decided and documented. The Codeberg description
  is updated to point to GitHub when the repository goes public.
- **Contributor type:** Maintainer

### P0b: After the repository is public, before the announcement

#### P0b-01: Enable private vulnerability reporting and confirm targets

- **Status:** Done (2026-12-01). The repository is public, and private vulnerability reporting is
  enabled. SECURITY.md states the 7-day and 90-day best-effort targets, as the maintainer
  chose, with the maintainer email as the fallback channel.
- **Description:** [SECURITY.md](SECURITY.md) directs reporters to GitHub private
  vulnerability reporting, which is available once the repository is public. SECURITY.md
  states best-effort targets (acknowledge within 7 days, 90-day disclosure window) that
  the maintainer must confirm or change.
- **Expected outcome:** The advisory link in SECURITY.md and in the issue template
  configuration works.
- **Area:** GitHub settings, `SECURITY.md`, `.github/ISSUE_TEMPLATE/config.yml`
- **Dependencies:** Repository is public
- **Skills:** GitHub administration
- **Acceptance criteria:** A test advisory can be opened from a non-collaborator account
  and then closed. The SECURITY.md targets are confirmed or edited.
- **Contributor type:** Maintainer

#### P0b-02: `main` ruleset with required checks

- **Status:** Done (2026-12-01). Ruleset `main` (ID `28448331`) is active on the default branch.
  - It blocks deletion and force pushes, and requires a pull request with 0 approvals,
    stale-review dismissal, and resolved conversations.
  - Its 4 required checks (`Quality (Python 3.12)`, `Quality (Python 3.13)`,
    `Build distributions`, `Commit checks (DCO and whitespace)`) are pinned to the GitHub
    Actions app.
  - Admins can bypass it only through pull requests. A direct push to `main` was rejected
    with `GH013`.
  - The repository allows only rebase merging, so DCO-checked commits land on `main`
    individually, with their sign-off trailers preserved.
- **Description:** Require pull requests and the CI checks before merging into `main`, and
  block force-pushes and deletion.
- **Expected outcome:** External contributions can only land through reviewed, green PRs.
- **Area:** GitHub settings
- **Dependencies:** Repository is public, P0a-02 (check names must exist before they can
  be required)
- **Skills:** GitHub administration
- **Acceptance criteria:** The settings match
  [docs/release/github-publication.md](docs/release/github-publication.md), step 9. A
  direct push to `main` from a non-bypass account is rejected.
- **Contributor type:** Maintainer

#### P0b-03: Tag ruleset

- **Status:** Done (2026-12-01).
  - `tags-immutable` (ID `28448332`, no bypass) blocks deletion, update, and force push for
    `v*` and `einheri-phase*` tags.
  - `release-tag-creation` (ID `28448334`) restricts creation of `v*` tags to admins.
  - A pushed `v*` tag cannot be deleted or moved, even by an admin. A failed release is
    fixed with a new version, not by retagging.
- **Description:** Protect `v*` and `einheri-phase*` tags. Only maintainers may create
  `v*` tags, and nobody may update or delete existing tags.
- **Expected outcome:** Release tags cannot be created by contributors or moved after
  publication.
- **Area:** GitHub settings
- **Dependencies:** Repository is public
- **Skills:** GitHub administration
- **Acceptance criteria:** The settings match
  [docs/release/github-publication.md](docs/release/github-publication.md), step 10.
- **Contributor type:** Maintainer

#### P0b-04: `release` environment

- **Status:** Done (2026-12-01). The `release` environment exists, and deployments are restricted to
  `v*` tags. There are no required reviewers, so the draft release is created without a
  manual approval step. The draft itself stays unpublished until the maintainer reviews
  it.
- **Description:** `.github/workflows/release.yml` runs its `publish` job in the `release`
  environment. Create it with deployment restricted to `v*` tags, and optionally require
  the maintainer as reviewer.
- **Expected outcome:** Draft releases can only be created from a protected tag, optionally
  after explicit approval.
- **Area:** GitHub settings, `.github/workflows/release.yml`
- **Dependencies:** Repository is public
- **Skills:** GitHub administration
- **Acceptance criteria:** The settings match
  [docs/release/github-publication.md](docs/release/github-publication.md), step 11.
- **Contributor type:** Maintainer

#### P0b-05: Secret scanning and push protection

- **Status:** Done (2026-12-01). Secret scanning and push protection are enabled, with 0 open alerts.
  Dependabot alerts and Dependabot security updates are enabled.
- **Description:** Enable secret scanning and push protection, plus the dependency graph,
  Dependabot alerts, and Dependabot security updates.
- **Expected outcome:** GitHub independently confirms the local history scan, and blocks
  future secret pushes.
- **Area:** GitHub settings, whole history
- **Dependencies:** Repository is public
- **Skills:** Repository security
- **Acceptance criteria:** There are no open secret-scanning alerts, or each alert is
  triaged as a test fixture. Push protection is on.
- **Contributor type:** Maintainer

#### P0b-06: First `v0.1.0` release

- **Status:** Done (2026-12-01). `v0.1.0` is published as a prerelease from Release workflow run
  `46577087761`. The downloaded artifacts pass `sha256sum -c SHA256SUMS`, and the
  installed wheel reports `0.1.0`.
- **Description:** `release.yml` requires a `## 0.1.0` section in `CHANGELOG.md` and a
  `v0.1.0` tag on `main`. It reruns CI, builds and verifies artifacts, and creates a
  **draft** prerelease that the maintainer reviews and publishes.
- **Expected outcome:** A reviewed GitHub prerelease with the wheel, sdist, `SHA256SUMS`,
  SBOM, and manifest.
- **Area:** `CHANGELOG.md`, `.github/workflows/release.yml`, `docs/release/release-process.md`
- **Dependencies:** P0a-02, P0a-04, P0b-02, P0b-03, P0b-04
- **Skills:** Release engineering
- **Acceptance criteria:** The release workflow passes on GitHub. Downloaded artifacts pass
  `sha256sum -c SHA256SUMS`. `uv tool install` of the released wheel works and
  `ein --version` prints `0.1.0`.
- **Contributor type:** Maintainer

#### P0b-08: Triage Dependabot alerts

- **Status:** Done (2026-12-01). There were 26 Dependabot alerts after the repository went
  public. They were resolved by PR #9, which refreshed `uv.lock`, and by the JWKS fix PR,
  which requires PyJWT 2.15.1. 0 alerts are open.
- **Description:** Making the repository public enabled Dependabot alerts on the locked
  dependency set. Each alert must be fixed or triaged with a documented reason before the
  announcement.
- **Expected outcome:** No open Dependabot alerts at announcement time. Any dependency
  upgrade that changes behavior is caught by the test suite.
- **Area:** `uv.lock`, `pyproject.toml`, GitHub Security tab
- **Dependencies:** P0b-05
- **Skills:** Dependency management, security triage
- **Acceptance criteria:** The Security tab shows 0 open Dependabot alerts, and the full
  test suite passes on the refreshed lockfile. Behavior changes from upgrades are fixed in
  Einheri, not hidden by pinning (see the PyJWT 2.14 JWKS regression and `P1-13`).
- **Contributor type:** Maintainer

#### P0b-07: Maintainer approval of the public announcement

- **Status:** Planned
- **Description:** The announcement is the final gate. It happens only after every P0a and
  P0b item is complete, a check as an anonymous user passes (README, CI badge, external
  links, the advisory form), and the maintainer approves the wording. The announcement
  must keep the beta framing: no GA or production claims, and no full OpenAI
  compatibility.
- **Expected outcome:** An approved announcement.
- **Area:** External
- **Dependencies:** All other P0a and P0b items, including P0b-08
- **Skills:** Technical writing
- **Acceptance criteria:** The anonymous-view checklist in
  [docs/release/github-publication.md](docs/release/github-publication.md), step 13,
  passes, and the maintainer signs off explicitly.
- **Contributor type:** Maintainer

---

## Priority 1: Expected external contributions

Well-scoped tasks that independent contributors can take on. Comment on the issue before
starting, so work is not duplicated.

### P1-01: Remove the hardcoded `.venv/bin/python` assumption from tests

- **Status:** Implemented feature; test robustness fix
- **Description:** `tests/unit/test_cli.py`, `tests/unit/test_mcp_gateway.py`, and
  `tests/unit/test_mcp_server.py` start MCP fixture servers with
  `<repo>/.venv/bin/python`. 19 tests fail when the virtual environment lives elsewhere
  (`UV_PROJECT_ENVIRONMENT`), and on Windows.
- **Expected outcome:** Tests launch subprocesses with the running interpreter.
- **Area:** `tests/unit/`
- **Dependencies:** None
- **Skills:** Python, pytest
- **Acceptance criteria:** Use `sys.executable` or an equivalent fixture. `pytest` passes
  with `UV_PROJECT_ENVIRONMENT=/tmp/some-venv uv run pytest -q`. No production code changes.
- **Contributor type:** Beginner

### P1-02: Edge-case tests for workspace knowledge ingestion

- **Status:** Implemented feature; additional tests
- **Description:** Ingestion supports the text suffixes listed in
  `src/einheri/knowledge/sources.py` (`SUPPORTED_SUFFIXES`, plus `Dockerfile` and
  `Makefile`). Add regression tests for edge cases: non-UTF-8 and mixed encodings, BOMs,
  CRLF line endings, empty files, very large files, binary content with a text suffix,
  symlinks that point outside the workspace, ignored directories, and files that change
  during indexing.
- **Expected outcome:** Documented, tested behavior for each case. Any real bug found is
  filed separately.
- **Area:** `src/einheri/knowledge/`, `src/einheri/security/workspace_paths.py`,
  `tests/unit/test_knowledge.py`
- **Dependencies:** None
- **Skills:** Python, pytest, file system semantics
- **Acceptance criteria:** New tests pass without Ollama, using `FakeProvider` in
  `tests/fixtures/fakes.py`. Symlink-escape tests prove confinement holds.
- **Contributor type:** Beginner to intermediate

### P1-03: Open WebUI integration acceptance

- **Status:** Implemented endpoint; acceptance not yet recorded
- **Description:** [docs/integrations/openai-compatible.md](docs/integrations/openai-compatible.md)
  describes an Open WebUI configuration, but live GUI acceptance has never been recorded.
  Run it against a local Einheri and document the result.
- **Expected outcome:** A reproducible acceptance write-up: versions, configuration,
  streaming and non-streaming chat, model listing, and any unsupported-feature errors seen.
- **Area:** `docs/integrations/openai-compatible.md`, `docs/release/beta-readiness.md`
- **Dependencies:** A local Ollama with the default models
- **Skills:** Docker or Podman, Open WebUI, HTTP debugging
- **Acceptance criteria:** Documentation is updated with tested versions and exact steps.
  Incompatibilities are filed as separate issues, not worked around by widening the API
  surface.
- **Contributor type:** Intermediate

### P1-04: Platform-specific installation validation

- **Status:** Implemented on Linux; other platforms unverified
- **Description:** Installation and `ein doctor` have been exercised on Linux, including
  WSL2. Validate the documented wheel and `uv tool` installation on other distributions
  and on macOS, and record gaps. Windows is not a supported target today, but findings
  are welcome.
- **Expected outcome:** A platform notes section in
  [docs/getting-started/installation.md](docs/getting-started/installation.md) with the
  validated versions.
- **Area:** `docs/getting-started/`
- **Dependencies:** None
- **Skills:** Python packaging, the target OS
- **Acceptance criteria:** Each platform entry lists the OS version, Python version,
  install method, and `ein doctor` result. Failures have linked issues.
- **Contributor type:** Beginner to intermediate

### P1-05: Verify container port-publishing guidance

- **Status:** Documentation bug suspected
- **Description:** [docs/operations/container.md](docs/operations/container.md) suggests
  `-p 127.0.0.1:8090:8090`. The image's default command binds the server to `127.0.0.1`
  *inside* the container, which would not be reachable through a port mapping. Confirm the
  behavior. Then document a safe pattern (host networking, or binding `0.0.0.0` inside the
  container while publishing only to host loopback) without weakening the loopback-only
  default for native installs.
- **Expected outcome:** Container instructions that work as written and keep the API off
  external interfaces.
- **Area:** `Dockerfile`, `docs/operations/container.md`, `docs/getting-started/installation.md`
- **Dependencies:** None
- **Skills:** Podman or Docker networking
- **Acceptance criteria:** Each documented `podman run` command is reproduced, and
  `curl http://127.0.0.1:8090/health` succeeds from the host. The API is not reachable
  from other hosts. Any `Dockerfile` change is reviewed as security-sensitive.
- **Contributor type:** Intermediate

### P1-06: Additional MCP integration examples

- **Status:** Implemented feature; more examples
- **Description:** `examples/mcp-tool/` shows a safe stdio tool imported into Einheri.
  Add an example of the opposite direction: an external MCP client consuming Einheri's MCP
  server export (`ein mcp-server`), including how grants control what the client sees.
- **Expected outcome:** A runnable example that does not import Einheri internals.
- **Area:** `examples/`, `docs/integrations/mcp.md`
- **Dependencies:** None
- **Skills:** MCP Python SDK, async Python
- **Acceptance criteria:** The example passes `test_python_examples_compile_and_avoid_server_internals`.
  It demonstrates that an unknown client has zero authority until granted, and the docs
  index links it.
- **Contributor type:** Intermediate

### P1-07: Improve Ollama diagnostics in `ein doctor`

- **Status:** Implemented feature; improvement
- **Description:** `ein doctor` and `scripts/check-ollama.sh` report reachability and
  configured models. Add actionable diagnostics: Ollama version, configured models missing
  vs. present (with the exact `ollama pull` command), embedding model dimension mismatch
  with an existing index, and slow first-token warnings from cold model loads.
- **Expected outcome:** First-run failures explain themselves.
- **Area:** `src/einheri/cli/main.py` (`doctor`), `src/einheri/providers/ollama.py`,
  `docs/getting-started/troubleshooting.md`
- **Dependencies:** None
- **Skills:** Python, HTTP, Ollama API
- **Acceptance criteria:** New checks have unit tests using fake transports (see
  `tests/integration/test_fake_ollama_transport.py`). `--json` output stays
  backward-compatible. The troubleshooting guide is updated.
- **Contributor type:** Intermediate

### P1-08: Reproducible resource-usage and performance benchmarks

- **Status:** Implemented tooling (`ein benchmark`, `ein perf`); no published method
- **Description:** Document a reproducible benchmark method using the existing commands
  and publish results for a few reference machines: latency, tokens per second, memory,
  and indexing throughput for a fixed corpus.
- **Expected outcome:** `docs/testing/benchmarks.md` with the method, hardware, model
  versions, and results.
- **Area:** `docs/testing/`, `src/einheri/cli/main.py` (`benchmark`, `perf`)
- **Dependencies:** A local Ollama
- **Skills:** Performance measurement
- **Acceptance criteria:** Another contributor can reproduce the method. Results include
  variance, not single runs. No benchmark runs in standard CI.
- **Contributor type:** Intermediate

### P1-09: Documentation improvements for new users

- **Status:** Ongoing
- **Description:** Candidate improvements: a glossary of Einheri terms (workspace, grant,
  approval, profile, alias); more troubleshooting entries from real issues; and a fix for
  the `gateway/README.md` instruction `uv add 'litellm[proxy]'`, which modifies the
  project's `pyproject.toml` (an isolated `uv tool` or separate environment is safer).
- **Expected outcome:** Fewer first-run support questions.
- **Area:** `docs/`, `gateway/README.md`
- **Dependencies:** None
- **Skills:** Technical writing
- **Acceptance criteria:** Link tests pass, commands are verified, and the docs index is
  updated.
- **Contributor type:** Beginner

### P1-10: Developer experience improvements

- **Status:** Ongoing
- **Description:** Examples: documented shell completion for `ein` (Typer supports it), a
  `make`-free task summary in CONTRIBUTING.md, and clearer error messages for common
  configuration mistakes in `src/einheri/config.py`.
- **Expected outcome:** Faster onboarding for contributors and users.
- **Area:** `src/einheri/cli/`, `src/einheri/config.py`, `CONTRIBUTING.md`
- **Dependencies:** None
- **Skills:** Python, Typer
- **Acceptance criteria:** Each change is a focused PR with tests for behavior changes.
- **Contributor type:** Beginner to intermediate

### P1-11: Edge-case coverage for authority and approval paths

- **Status:** Implemented feature; more regression tests
- **Description:** Add adversarial tests: approval reuse after expiry, approval for a
  changed precondition, tool-output text that imitates approvals, MCP tool descriptions
  that claim elevated authority, and compatibility-endpoint requests that try to enable
  tools.
- **Expected outcome:** Stronger regression protection for the trust invariants.
- **Area:** `tests/unit/test_tools.py`, `tests/unit/test_mcp_gateway.py`,
  `tests/unit/test_streaming.py`, `docs/security/trust-invariants.md`
- **Dependencies:** None
- **Skills:** Python, security testing
- **Acceptance criteria:** Tests pass without network access. Any real bypass is reported
  privately per [SECURITY.md](SECURITY.md), **not** in a public PR.
- **Contributor type:** Intermediate to advanced

### P1-12: Scheduled external link checking

- **Status:** Planned
- **Description:** Add a scheduled or manual workflow (not part of the required PR checks)
  that checks external links in Markdown files, using standard tooling with minimal
  third-party actions.
- **Expected outcome:** Broken external links are reported without making PR CI flaky.
- **Area:** `.github/workflows/`
- **Dependencies:** P0a-02
- **Skills:** GitHub Actions
- **Acceptance criteria:** Runs on `schedule` and `workflow_dispatch` only, with read-only
  permissions and SHA-pinned actions.
- **Contributor type:** Beginner to intermediate

### P1-13: Scheduled CI against the latest allowed dependencies

- **Status:** Planned
- **Description:** CI installs only from `uv.lock`, but users install the wheel against the
  newest versions `pyproject.toml` allows. That gap let a regression reach `v0.1.0`.
  PyJWT 2.14 added an unknown-`kid` refresh cooldown that broke JWKS key rotation in the
  MCP server's JWKS token verification (`src/einheri/mcp_server/auth.py`). The locked
  PyJWT 2.13.0 passed CI, while installs of the released wheel resolved PyJWT 2.15.1. Add
  a scheduled job that resolves dependencies without the lockfile and runs the test suite,
  so upstream behavior changes surface before a release.
- **Expected outcome:** Breakage from new upstream releases is reported within days,
  instead of after a user installs a release.
- **Area:** `.github/workflows/`, `pyproject.toml` (dependency ranges)
- **Dependencies:** P0a-02
- **Skills:** GitHub Actions, uv, Python packaging
- **Acceptance criteria:**
  - Runs on `schedule` (for example weekly) and `workflow_dispatch` only. It is never a
    required pull request check.
  - Installs without `uv.lock`, at the highest versions allowed by `pyproject.toml`, on
    Python 3.12 and 3.13. For example, run
    `uv pip install --resolution highest -e '.[dev]'` in a fresh virtual environment.
  - Runs `pytest -q` and prints the resolved versions (for example `uv pip freeze`), so a
    failure can be traced to the upstream release that caused it.
  - Uses read-only `permissions` and SHA-pinned `actions/*` only, needs no secrets, and
    does not modify or commit `uv.lock`.
  - Failures are visible to the maintainer (failed scheduled runs notify the workflow
    owner), and each one is triaged into an issue that either pins a range or fixes
    Einheri.
- **Contributor type:** Intermediate

### P1-14: Rate-limit forced JWKS refreshes in `McpJwksTokenVerifier`

- **Status:** Planned
- **Labels:** `security-hardening`
- **Description:** To keep key rotation working under PyJWT >= 2.14, `McpJwksTokenVerifier`
  creates `PyJWKClient` with `cooldown_duration=0` (`src/einheri/mcp_server/auth.py`). Each
  token whose `kid` is not in the cached JWK Set therefore triggers one JWKS fetch.
  Fetches are serialized by PyJWKClient's lock and bounded by the configured timeout, but
  not rate-limited, so unauthenticated callers can cause one outbound fetch per request.
  PyJWT's own cooldown is not usable here: it starts at *every* successful fetch,
  including the initial one, which rejects a freshly rotated key for up to 30 seconds.
  Instead, Einheri should track its own forced-refresh timestamp.
- **Expected outcome:** A rotated key is accepted immediately on its first use. A stream of
  tokens with unknown `kid`s causes at most one forced JWKS refresh per configurable
  interval of N seconds.
- **Area:** `src/einheri/mcp_server/auth.py`, `src/einheri/config.py`
  (`mcp_server_auth`), `tests/unit/test_mcp_server.py`
- **Dependencies:** None
- **Skills:** Python, JWT/JWKS, concurrency, security design
- **Acceptance criteria:**
  - The first unknown `kid` after the cache was populated forces one refresh immediately.
    Further unknown-`kid` lookups within N seconds do not refetch and fail closed (`None`).
  - Normal cache expiry (`jwks_cache_ttl_seconds`) refreshes do not start the
    forced-refresh interval.
  - Timestamps are monotonic, and updates are thread-safe (verification runs in worker
    threads).
  - A JWKS outage still fails closed for unknown keys, while cached keys keep working
    within the TTL.
  - No exception path turns into a successful verification.
  - `test_mcp_server_jwks_verifier_caches_rotates_and_fails_closed_on_outage` is extended,
    not weakened. It asserts immediate rotation, the per-interval refresh bound (via the
    fixture's request count), and fail-closed behavior during an outage.
  - Any new setting has a safe default and a documented environment variable, and passes
    maintainer review as an authentication change (see CONTRIBUTING.md, "High-Risk
    Changes").
- **Contributor type:** Advanced

### P1-15: Install locked dependencies in the container image

- **Status:** Planned
- **Labels:** `security-hardening`
- **Description:** The container image installs its Python dependencies unlocked. The final
  stage of the `Dockerfile` runs `pip install` on the wheel, which resolves against PyPI at
  build time and ignores `uv.lock`. Two builds of the same commit can therefore ship
  different dependency versions, none of them checked against the lockfile's hashes.
- **Proposed fix:** In the build stage, run
  `uv export --frozen --no-dev --no-emit-project --format requirements-txt` to produce
  `requirements.txt` (this needs a pinned `uv` in that stage). In the final stage, run
  `pip install --require-hashes -r requirements.txt`, then install the wheel with
  `--no-deps`.
- **Area:** `Dockerfile`, `docs/operations/container.md`
- **Dependencies:** None
- **Skills:** Python packaging, uv, OCI images
- **Acceptance criteria:**
  - The versions installed in the image match `uv.lock`.
  - A hash mismatch fails the build.
  - `pip check` passes in the image, and `ein serve` starts.
- **Contributor type:** Intermediate

---

## Priority 2: Maintainer-led improvements

Larger changes that need architectural ownership. Contributors are welcome to discuss
designs in issues first.

### P2-01: Model resource awareness

- **Status:** Planned
- **Description:** Check available memory and GPU memory against model requirements
  before routing, and tune `keep_alive` defaults (`EINHERI_*_KEEP_ALIVE`) to avoid
  thrashing on smaller machines.
- **Area:** `src/einheri/orchestration/router.py`, `src/einheri/providers/ollama.py`
- **Dependencies:** P1-08 (benchmarks provide the baseline)
- **Skills:** Python, Ollama internals, systems performance
- **Acceptance criteria:** Routing never silently changes authority or cloud eligibility.
  Resource-based decisions appear in `ein route` output.
- **Contributor type:** Advanced

### P2-02: Expanded local model compatibility

- **Status:** Planned
- **Description:** Defaults target `qwen3:4b-instruct`, `qwen3:8b`, and
  `qwen3-embedding:0.6b`. Build a tested compatibility matrix for other local chat and
  embedding models, including streaming and grounded-citation behavior.
- **Area:** `config/`, `docs/getting-started/`, `src/einheri/evaluation/`
- **Dependencies:** P1-08
- **Skills:** LLM evaluation
- **Acceptance criteria:** A documented matrix with pass/fail results per capability.
- **Contributor type:** Intermediate to advanced

### P2-03: Evidence selection and citation quality

- **Status:** Planned
- **Description:** Grounded answers cite evidence identifiers (`[K1]`) selected in
  `src/einheri/orchestration/knowledge_context.py`, and tools return `ToolEvidence`.
  Improve evidence selection and citation faithfulness, and measure them with the existing
  retrieval evaluation harness (`src/einheri/evaluation/`). (No separate "evidence engine"
  component exists today; this item covers these modules.)
- **Area:** `src/einheri/orchestration/`, `src/einheri/evaluation/`
- **Dependencies:** None
- **Skills:** Information retrieval, evaluation design
- **Acceptance criteria:** Evaluation metrics improve, with no regressions in
  `tests/unit/test_retrieval_evaluation.py`. Retrieved content still cannot grant
  authority.
- **Contributor type:** Advanced

### P2-04: Generic knowledge source adapters

- **Status:** Exploratory design, maintainer-led
- **Description:** Knowledge comes only from registered local workspace roots today.
  Design an adapter interface for other *local* sources (for example exported notes or
  mail archives) that keeps workspace confinement and the untrusted-data treatment of
  retrieved content.
- **Area:** `src/einheri/knowledge/`, `docs/architecture/knowledge-lifecycle.md`
- **Dependencies:** A design document approved by the maintainer
- **Skills:** Python, security design
- **Acceptance criteria:** An architecture document is merged before code. Adapters cannot
  widen confinement, and remote clients cannot select arbitrary sources.
- **Contributor type:** Advanced

### P2-05: Expanded observability

- **Status:** Planned
- **Description:** Request correlation and metrics exist (Phase 6D). Consider structured
  export (for example a Prometheus text endpoint or OpenTelemetry) under the same privacy
  rules: no prompt text, tool output, secrets, or workspace paths in telemetry.
- **Area:** `src/einheri/telemetry/`, `docs/architecture/operations.md`
- **Dependencies:** None
- **Skills:** Observability, privacy engineering
- **Acceptance criteria:** Privacy regression tests cover every new exported field.
  Disabled by default.
- **Contributor type:** Advanced

### P2-06: Optional live-provider integration test tier

- **Status:** Planned
- **Description:** Tests that need a running Ollama use the `ollama` pytest marker, which
  currently selects no tests, and the smoke scripts in `scripts/`. Create a separate,
  manually dispatched workflow (or self-hosted runner job) that runs live-provider tests
  with a small model. Standard CI stays provider-free.
- **Area:** `tests/`, `.github/workflows/`, `scripts/smoke-test.sh`
- **Dependencies:** P0a-02
- **Skills:** GitHub Actions, Ollama
- **Acceptance criteria:** Never a required PR check, and never uses cloud credentials. It
  is documented in CONTRIBUTING.md.
- **Contributor type:** Intermediate to advanced

### P2-07: Packaging and distribution decisions

- **Status:** Planned (decisions pending)
- **Description:** Decide on PyPI publication (preferably Trusted Publishing, with no
  long-lived tokens), container image publishing (for example GHCR, built from the existing
  `Dockerfile`), and automated `uv.lock` updates through Dependabot's `uv` ecosystem.
  None of these happen today.
- **Area:** `.github/workflows/release.yml`, `.github/dependabot.yml`,
  `docs/architecture/distribution.md`
- **Dependencies:** P0b-06
- **Skills:** Python packaging, OCI images
- **Acceptance criteria:** Each channel is enabled only after a documented decision, and
  each has its own least-privilege job.
- **Contributor type:** Maintainer

### P2-08: Release provenance attestations

- **Status:** Planned
- **Description:** Add GitHub artifact attestations (SLSA build provenance) for release
  artifacts, in addition to `SHA256SUMS` and the CycloneDX SBOM.
- **Area:** `.github/workflows/release.yml`, `docs/release/release-process.md`
- **Dependencies:** P0b-06
- **Skills:** Supply-chain security
- **Acceptance criteria:** `gh attestation verify` succeeds on released artifacts.
  Additional permissions (`id-token: write`, `attestations: write`) are scoped to the
  attesting job only.
- **Contributor type:** Intermediate to advanced

### P2-09: Cross-platform CI matrix

- **Status:** Planned
- **Description:** CI runs on Linux only. Add macOS once P1-01 and P1-04 make the tests
  platform-neutral.
- **Area:** `.github/workflows/ci.yml`
- **Dependencies:** P1-01, P1-04
- **Skills:** GitHub Actions
- **Acceptance criteria:** No platform-specific skips without a linked issue.
- **Contributor type:** Intermediate

### P2-10: Re-measure the knowledge layout for long conversations

- **Status:** Planned
- **Description:** Conversation turns use the evidence-first layout: knowledge evidence
  comes before the replayed history, as in single-shot chat. A 5-turn measurement in
  Phase 8A found that placing evidence with the newest user message, so the history
  prefix stays stable for Ollama's KV cache, was slower in 6 of 8 comparisons. That run
  used short histories, where per-turn evidence dominates the prompt. Repeat the
  comparison with long histories (20 or more turns, and histories near the context
  budget) using `ein benchmark --turns`.
- **Area:** `src/einheri/orchestration/service.py`,
  `src/einheri/orchestration/conversations.py`, `docs/architecture/conversations.md`
- **Dependencies:** P1-08
- **Skills:** Python, Ollama internals, benchmarking
- **Acceptance criteria:** Prompt-evaluation durations per turn for both layouts on at
  least two models, recorded in `docs/architecture/conversations.md`, before any change
  to the default layout.
- **Contributor type:** Intermediate

### P2-11: Pin the Python base image by digest

- **Status:** Planned
- **Description:** The `Dockerfile` pins `node:24-slim` by digest, but both
  `python:3.12-slim` stages use the mutable tag. Pin them by digest too. Dependabot's
  `docker` ecosystem can keep digests fresh, but `.github/dependabot.yml` does not configure
  it today (only `github-actions` and `npm`), so the existing Node digest is not updated
  automatically either. Add the ecosystem in the same change.
- **Area:** `Dockerfile`, `.github/dependabot.yml`
- **Dependencies:** None
- **Skills:** OCI images, Dependabot
- **Acceptance criteria:** Every external `FROM` names a digest, both Python stages use the
  same one, and Dependabot covers the `docker` ecosystem.
- **Contributor type:** Beginner to intermediate

### P2-12: Session check for browsers that send no `Sec-Fetch-*` headers

- **Status:** Planned
- **Labels:** `security-hardening`
- **Description:** The request boundary recognizes a browser request by its `Origin` or
  `Sec-Fetch-*` headers. Browsers send no `Origin` on same-origin `GET`s, so a browser that
  also sends no `Sec-Fetch-*` headers looks like `curl`, and its `GET`s bypass the session
  and browser-scope checks of amendment A (`docs/architecture/webui.md`, section 3). All
  current browser engines send these headers, so this affects outdated browsers.
  State-changing requests are not affected, because they carry `Origin`.
- **Area:** `src/einheri/api/boundary.py`, `docs/architecture/webui.md`,
  `docs/security/security-model.md`
- **Dependencies:** None
- **Skills:** Web security, security design
- **Acceptance criteria:** Either such `GET`s are recognized and checked without breaking the
  CLI, the SDK or `curl`, or the limitation is documented as accepted in the security model.
- **Contributor type:** Advanced

---

## Priority 3: Research and longer-term direction

Exploratory only. These are **not** commitments, and each needs a design discussion before
any implementation.

### P3-01: Non-text document ingestion (PDF, office formats)

- **Status:** Exploratory
- **Description:** Ingestion is text-only today. Parsing PDFs or office documents would add
  dependencies and a parser attack surface. Evaluate options, sandboxing, and whether the
  parsing should live in an external MCP server instead of the core.
- **Area:** `src/einheri/knowledge/sources.py`
- **Dependencies:** P2-04
- **Skills:** Document parsing, security review
- **Acceptance criteria:** A design note that compares in-core vs. MCP-based parsing,
  including a dependency and security assessment.
- **Contributor type:** Advanced

### P3-02: Broader OpenAI-compatible surface

- **Status:** Exploratory
- **Description:** Only a documented chat completions subset is supported. Investigate
  which additional endpoints (for example embeddings) could be offered **without**
  bypassing host policy. Tool calling through the compatibility layer must stay governed
  by Einheri.
- **Area:** `src/einheri/api/`, `docs/integrations/openai-compatible.md`,
  `docs/architecture/api-compatibility.md`
- **Dependencies:** P1-03
- **Skills:** API design, security design
- **Acceptance criteria:** A design note that maps each candidate endpoint to the trust
  invariants.
- **Contributor type:** Advanced

### P3-03: Retrieval quality research

- **Status:** Exploratory
- **Description:** Evaluate hybrid lexical-plus-vector retrieval and local reranking
  models using the existing retrieval evaluation harness.
- **Area:** `src/einheri/knowledge/`, `src/einheri/evaluation/`
- **Dependencies:** P2-03
- **Skills:** Information retrieval
- **Acceptance criteria:** Measured results on the existing evaluation cases, before any
  default changes.
- **Contributor type:** Advanced

### P3-04: Audit record verification and export

- **Status:** Exploratory
- **Description:** Audit records already capture metadata for decisions, approvals, and
  tool executions. Explore tamper-evident chaining and an export format for external
  review, while keeping sensitive content out of audit data.
- **Area:** `src/einheri/storage/`, `docs/security/trust-invariants.md`
- **Dependencies:** None
- **Skills:** Security engineering, SQLite
- **Acceptance criteria:** A design note covering migration impact and backup/restore
  compatibility.
- **Contributor type:** Advanced

### P3-05: Recover from a runtime file whose pid was reused

- **Status:** Exploratory
- **Description:** `ein serve` refuses to start when `serve-<port>.json` names a live pid
  (amendment B in `docs/architecture/webui.md`). A normal stop (SIGINT or
  SIGTERM) removes the file, but it can still stay behind after a crash or `kill -9`. If its
  pid is then reused by an unrelated process, the server refuses to start although no
  Einheri server is running; the error message suggests deleting the file. Consider treating the file as stale when the port is free and
  the process is not Einheri.
- **Area:** `src/einheri/webui/runtime.py`, `src/einheri/cli/main.py`
- **Dependencies:** None
- **Skills:** Python, Linux process management
- **Acceptance criteria:** A file with a reused pid no longer blocks startup, while a file
  owned by a running Einheri server is still never replaced.
- **Contributor type:** Intermediate
