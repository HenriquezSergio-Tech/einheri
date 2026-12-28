# Security Policy

Einheri is a governed AI runtime. Its security contract is:

```text
MODEL PROPOSES
HOST AUTHORIZES
EXECUTOR ACTS
AUDIT RECORDS
```

A model must never be able to grant itself authority through prompts, retrieved knowledge,
tool output, MCP metadata, or model selection. Reports that show a way around this contract
are the most valuable reports we can receive.

## Supported Versions

Einheri is in **technical beta**. It is not GA and has no production certification.

| Version | Supported |
| --- | --- |
| `main` | Yes, fixes land here first |
| Latest `0.2.x` release | Yes |
| Anything older | No |

There are no long-term support branches. Security fixes ship in a new release from `main`.

## Reporting a Vulnerability

**Do not open a public issue, pull request, or discussion for a vulnerability.**

Report privately through GitHub private vulnerability reporting:

1. Open <https://github.com/HenriquezSergio-Tech/einheri/security/advisories/new>
   (repository **Security** tab, then **Report a vulnerability**).
2. Fill in the advisory form. Only you and the maintainers can see it.

Private vulnerability reporting is the primary channel. If it is unavailable (for example,
the link says private reporting is not enabled), email the maintainer instead at
[henriquezsergio728@gmail.com](mailto:henriquezsergio728@gmail.com). Use a subject line starting with `[einheri security]`.
Do not fall back to a public issue.

## What to Include

A useful report contains:

- Affected version (`ein --version`) or commit, Python version, and operating system.
- The affected surface: CLI, native HTTP API, OpenAI-compatible endpoint, MCP client
  import, MCP server export, Python SDK, tools, knowledge, cloud routing, backup, or
  container/systemd deployment.
- The configuration involved (profile, cloud enabled or not, tool and MCP settings) with all
  secrets removed.
- Step-by-step reproduction, ideally against fake providers or a local Ollama model.
- What authority was obtained or what data was exposed, and which invariant in
  [docs/security/trust-invariants.md](docs/security/trust-invariants.md) it breaks.
- Any suggested fix or mitigation.

Please do not include real API keys, tokens, private documents, or personal data. Redact
them and describe their role instead.

## What Happens Next

Einheri is maintained by a single maintainer, without a formal response SLA. The
timelines below are best-effort targets, not guarantees. The intended process:

1. **Acknowledgement:** best-effort target of acknowledging a report within 7 days.
2. **Triage:** confirm the issue, assess severity, and agree on scope with the reporter.
3. **Fix:** develop the fix in a private fork or temporary private branch, with regression
   tests that protect the trust invariant involved.
4. **Release:** publish a patched release and a GitHub Security Advisory, and request a CVE
   when appropriate.
5. **Credit:** reporters are credited in the advisory unless they prefer to stay anonymous.

The best-effort target for coordinated disclosure is 90 days from the report. Please do
not disclose publicly before a fix is released or that window has passed, and coordinate a
different timeline with the maintainer if needed.

## In Scope

- Prompt, retrieved knowledge, tool output, or MCP metadata gaining authority.
- Tool or mutation execution without host policy and exact approval.
- Approval replay, approval reuse, or precondition bypass.
- Workspace confinement escapes (path traversal, symlinks, arbitrary root selection).
- Authentication or authorization bypass on the native API, compatibility endpoints, or
  MCP server export.
- Cloud routing without explicit permission, or secrets or knowledge sent to the cloud
  against policy.
- Secrets, prompt text, or file contents leaking into telemetry, audit records, logs,
  backups, or release artifacts.

## Out of Scope

- Vulnerabilities in Ollama, LiteLLM, model weights, or third-party MCP servers themselves.
  Report those upstream.
- Model output quality, hallucination, or jailbreaks that produce text but gain **no**
  authority.
- Deployments that expose the API beyond loopback without authentication, contrary to the
  documented configuration.
- Denial of service that needs local administrator access.

## For Contributors

- Do not describe an unfixed vulnerability in public issues, PR titles, PR descriptions,
  commit messages, or test names. Coordinate through the private advisory first.
- Changes that touch authority-sensitive areas need explicit maintainer review. See the
  "High-Risk Changes" section of [CONTRIBUTING.md](CONTRIBUTING.md).
- Never commit real credentials, local databases, model artifacts, or personal documents,
  even in tests or fixtures.
