# GitHub Publication

This guide lists the manual steps for publishing Einheri on GitHub. Each step needs
repository-owner access and is performed by the maintainer. Automation in this repository
never changes repository settings, visibility, or remotes.

Repository: <https://github.com/HenriquezSergio-Tech/einheri>

Recorded 2026-12-18 (UTC): the repository was transferred from the `henriquezsergio728-tech`
account to the `HenriquezSergio-Tech` organization. The URL above is the canonical one.

The repository has been **public** since 2026-12-01, with `main` and the `einheri-phase6a` …
`einheri-phase6f` tags pushed. Codeberg (`https://codeberg.org/Serge728/einheri`) stays a
push-synced secondary mirror.

## Why the Order Matters

On a GitHub Free plan, a private repository does not offer private vulnerability
reporting. Rulesets and deployment environments are not enforced there, and secret
scanning and push protection are not free. The steps are therefore ordered:

1. **Part A, while private:** everything that works on a private repository and must be
   right before anyone outside can see it. Tracked as `P0a` in [TODO.md](../../TODO.md).
2. **Part B:** the visibility change.
3. **Part C, after public:** security features, rulesets, the release environment, and
   the first tag. Tracked as `P0b`.
4. **Part D, final gate:** anonymous verification and the announcement.

Between Part B and the end of Part C, the repository is public but unannounced. Expect
little traffic in that window, but finish Part C promptly. `main` is unprotected until
step 9.

---

## Part A: While Private

### 1. Create the Repository

Done (private). For reference, an empty repository must be created **without** a README,
license, or `.gitignore`, so the existing history can be pushed unchanged.

### 2. Description, Topics, Website, and Labels (`P0a-03`, done 2026-11-30)

Settings → General, or the gear icon next to **About**:

- Description: `Governed, local-first AI runtime with host-authorized tools, knowledge, MCP, and APIs`
  (matches `pyproject.toml`)
- Topics, suggested: `ai`, `llm`, `local-first`, `ollama`, `mcp`, `ai-governance`,
  `python`, `fastapi`
- Website: leave empty unless a project site exists
- Uncheck **Wikis** and **Projects** unless they will be maintained. Documentation lives
  in `docs/`.
- Decide whether to enable **Discussions**. If enabled, mention it in CONTRIBUTING.md.

Issues → Labels: create the labels the issue forms apply. GitHub silently drops labels
that do not exist.

- `bug`, `enhancement`, `documentation`, `security-hardening`, `needs-triage`
- optionally `good first issue` and `help wanted`

### 3. Preserve Git History and Tags; Mirror Policy (`P0a-07`, decided)

Never rewrite history or move existing tags. If a remote needs to be set up again, for
example from a fresh clone, use these commands. They are listed here and were **not** run
by any automation:

```bash
# Point origin at GitHub (SSH) and keep Codeberg as a secondary remote.
git remote set-url origin git@github.com:HenriquezSergio-Tech/einheri.git
git remote add codeberg https://codeberg.org/Serge728/einheri.git   # if missing

# Push the existing main branch and all tags, without force.
git push origin main
git push origin --tags

# Confirm the remote matches local history.
git ls-remote --heads --tags origin
git rev-parse main
```

Decided: Codeberg stays a **mirror**. GitHub is the source of truth, and changes land on
GitHub first. To mirror `main` and tags to Codeberg after changes land on GitHub:

```bash
git fetch origin
git push codeberg origin/main:refs/heads/main
git push codeberg --tags
```

Do not accept pull requests or push commits on Codeberg directly. The Codeberg-only
`windows` branch (identical to `main` at `cf9db37`) is not pushed to GitHub and is left
as-is.

### 4. Actions Settings and First CI Run (`P0a-02`, done 2026-11-30)

Settings → Actions → General:

- Actions permissions: allow only actions created by GitHub, and require actions to be
  pinned to a full-length commit SHA. Configured. CI uses only `actions/*`.
- Workflow permissions: **Read repository contents** (default `GITHUB_TOKEN` read-only).
  Workflows elevate per job where needed.
- Fork pull request workflows: require approval for first-time contributors.
- Do not allow GitHub Actions to create or approve pull requests.

Then push the commit that adds `.github/workflows/` to `main`, and confirm the following.
All of it was verified on 2026-11-30.

- The `CI` run on `main` is green: push run `46568074319` on `2cb9576`.
- A manual `workflow_dispatch` run passes: run `46568795014`.
- A test pull request with an unsigned commit fails `Commit checks`, and passes after
  `git rebase --signoff`. On PR #2, `b1d696e` failed with "Missing DCO sign-off", and
  `6140171` passed all 4 checks.

Required check names for step 9:

- `Quality (Python 3.12)`
- `Quality (Python 3.13)`
- `Build distributions`
- `Commit checks (DCO and whitespace)` (runs on pull requests only)
- `WebUI` (not among the four recorded on 2026-12-01 in step 9)

Do **not** push a `v*` tag yet. The first release is step 12.

### 5. Dependabot

`.github/dependabot.yml` enables monthly, grouped updates for GitHub Actions SHAs. Version
update PRs work on private repositories, so they may start arriving as soon as the file is
on `main`.

Dependabot commits are authored by `dependabot[bot]` with an email ending in
`[bot]@users.noreply.github.com`, and carry no DCO sign-off. `scripts/check-commits.sh`
skips the DCO check for such commits, prints a notice for each one, and still runs the
whitespace check. Review Dependabot PRs like any other PR: confirm that only pinned SHAs
and version comments changed, and that the new SHAs belong to the named release. Then
merge.

The skip is based on the commit author email, which a contributor can set to any value.
Treat a "skipped bot commit" notice on a PR that was not opened by a bot as a failed DCO
check.

Automated `uv.lock` updates are intentionally not enabled yet (`TODO.md` `P2-07`).

### 6. Community Health Files and Pre-Visibility Review

Already in the repository:

- `README.md`, `LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`
- `.github/ISSUE_TEMPLATE/`: bug report, feature request, documentation, security
  guidance, and `config.yml`, which disables blank issues and links to private reporting
- `.github/pull_request_template.md`

Resolve before changing visibility:

- Done: `CODE_OF_CONDUCT.md` names the maintainer's email as the enforcement contact
  (`P0a-01`).
- Done: license basis recorded in [provenance](../provenance.md). Serge728 holds the
  copyright for both projects and licenses the extracted code under MIT (`P0a-04`).
- Done: the maintainer accepts that historical commits publish the author's name and email
  address (`P0a-05`).
- Done: the local link test passed in CI. The README render was checked on 2026-12-01: all 28
  relative links resolve, all 19 in-page anchors exist, the diagram is intact, and the CI
  badge shows `passing` (`P0a-06`).

The private vulnerability reporting link in SECURITY.md started working at step 8. The
maintainer email remains the fallback channel.

---

## Part B: Visibility Change

### 7. Change Visibility to Public (done 2026-12-01)

Only after every `P0a` item in [TODO.md](../../TODO.md) is resolved:

1. Settings → General → Danger Zone → **Change visibility** → Public.
2. Do not announce anything yet. Continue directly with Part C.

---

## Part C: After Public, Before Announcement

### 8. Vulnerability Reporting and Security Features (`P0b-01`, `P0b-05`, done 2026-12-01)

Settings → Security (Code security and analysis):

- Enable **Private vulnerability reporting**. [SECURITY.md](../../SECURITY.md) and the
  issue template configuration depend on it.
- Enable **Secret scanning** and **Push protection**, then triage any alerts. The only
  key-like strings found locally are test fixtures.
- Enable **Dependency graph**, **Dependabot alerts**, and **Dependabot security updates**.

From a non-collaborator account, confirm that the advisory form opens. Then confirm or
edit the best-effort targets stated in SECURITY.md.

Recorded 2026-12-01: private vulnerability reporting is enabled. Secret scanning and push
protection are enabled, with 0 open alerts. Dependabot alerts and Dependabot security
updates are enabled.

### 9. Protect `main` with a Ruleset and Required Checks (`P0b-02`, done 2026-12-01)

Settings → Rules → Rulesets → New branch ruleset:

- Target: default branch (`main`); enforcement: **Active**
- Restrict deletions; block force pushes
- Require a pull request before merging, with at least 1 approval if more than one
  maintainer exists, and dismiss stale approvals on new commits
- Require conversation resolution
- Require status checks to pass, using the job names from step 4
- Require linear history (optional, matching the current history)
- Bypass list: repository admin only, for emergencies

Recorded 2026-12-01: ruleset `main` (ID `28448331`) is active.

- A pull request is required, with 0 approvals.
- The 4 required checks above are pinned to the GitHub Actions app.
- Admins can bypass only through pull requests.
- A direct push to `main` was rejected with `GH013`.
- Merge method: **rebase only** (Settings → General → Pull Requests). DCO-checked commits
  land on `main` individually, with their `Signed-off-by` trailers preserved. Merge commits
  and squash merges are disabled.

Recorded 2026-12-28 (UTC): the transfer to the HenriquezSergio-Tech organization removed
the ruleset's bypass list. `main` now has no bypass actors; every change lands through a
pull request with the five required checks (the four above plus `WebUI`). Organization
owners can still edit the ruleset itself.

### 10. Tag Rulesets (`P0b-03`, done 2026-12-01)

Settings → Rules → Rulesets → New tag ruleset:

- Target: `v*` and `einheri-phase*`
- Restrict creations (maintainers only, for `v*`), updates, and deletions

Recorded 2026-12-01:

- `tags-immutable` (ID `28448332`, **no bypass**) blocks deletion, update, and force push
  for `v*` and `einheri-phase*` tags.
- `release-tag-creation` (ID `28448334`) allows only admins to create `v*` tags.

Recorded 2026-12-28 (UTC): the transfer also emptied the `release-tag-creation` bypass
list, which blocked `v0.2.0` with GH013. The ruleset now allows organization owners
(`OrganizationAdmin`, bypass mode `always`) to create `v*` tags. `tags-immutable` still has
no bypass.

Because `tags-immutable` has no bypass, a pushed `v*` tag can never be deleted or moved.
Push a release tag only after its commit is final. Recover from a failed release by
releasing a new version.

After any future repository transfer:

- [ ] Re-check every ruleset's `bypass_actors` and `current_user_can_bypass`.

### 11. Release Environment (`P0b-04`, done 2026-12-01)

The release workflow ([release process](release-process.md)) needs no secrets. Its
`publish` job, the only job with `contents: write`, runs in the `release` environment.

Settings → Environments → New environment `release`:

- Deployment branches and tags: **Selected**, tag pattern `v*`
- Required reviewers: add yourself if you want manual approval before the draft release is
  created
- Keep the default workflow permissions read-only (step 4)

PyPI publishing, container registry publishing, and attestations are not configured
(`TODO.md` `P2-07`, `P2-08`).

Recorded 2026-12-01: the `release` environment exists, with deployments restricted to `v*` tags
and no required reviewers. The workflow creates the draft without an approval pause.
Review happens on the draft before publishing.

### 12. Create the Initial GitHub Release (`P0b-06`, done 2026-12-01)

Follow [release process](release-process.md):

1. Add a `## 0.1.0` section to `CHANGELOG.md` and merge it to `main` through a pull
   request. This also exercises the step 9 ruleset.
2. Tag `v0.1.0` on that commit and push the tag.
3. Approve the `release` environment if you configured reviewers.
4. Review the draft prerelease the workflow creates, verify checksums, and test-install
   the wheel.
5. Publish the draft.

Recorded 2026-12-01: `v0.1.0` was published as a prerelease from Release workflow run
`46577087761`. Checksums were verified, and the installed wheel reports `0.1.0`.

After going public, Dependabot raised 26 alerts on the locked dependencies (`P0b-08`).
They were resolved by PR #9, which refreshed `uv.lock`, and by the JWKS fix PR, leaving 0
open. The JWKS fix ships in `0.1.1` through the same [release process](release-process.md),
with no additional repository configuration.

---

## Part D: Final Gate

### 13. Verify as an Anonymous User (`P0b-07`)

From a logged-out browser:

- README renders correctly, including the architecture diagram.
- The CI badge shows `passing`.
- Relative links to `docs/`, `CONTRIBUTING.md`, `SECURITY.md`, and `TODO.md` work.
- External links resolve, including the advisory form link in SECURITY.md and
  `.github/ISSUE_TEMPLATE/config.yml`. The form itself needs a signed-in, non-collaborator
  account.
- The latest release (`v0.1.1` once published) shows its artifacts and `SHA256SUMS`.
- Insights → Community Standards shows every item as complete.
- No unintended files in the tree.

Update the Codeberg mirror description to point to GitHub.

### 14. Announce (`P0b-07`)

Publish the announcement only after every `P0a` and `P0b` item is complete and with
explicit maintainer approval. Keep the beta framing: not GA, no production certification,
OpenAI-compatible **subset** only.
