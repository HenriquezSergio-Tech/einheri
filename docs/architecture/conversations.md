# Conversations

Status: Phase 8A design, approved with decisions D1 to D3 (see the end of this document).
8A delivers the conversation store, the native API, the CLI, and the Python SDK methods.
The WebUI is Phase 8B.

## Goals

- Persistent, local conversation history for `ein chat` and the future WebUI.
- Edit and regenerate create branches. Nothing is overwritten.
- History is user data. It is never telemetry, never audit data, and never authority.
- The OpenAI-compatible endpoint and `ein ask` stay stateless.

## 1. Data model

Schema version 2 adds two tables (migration `2 conversations`, rollback class
`BACKUP_REQUIRED`). Migration 1 is unchanged.

```sql
CREATE TABLE conversations (
  conversation_id text PRIMARY KEY,
  title text NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  workspace_id text REFERENCES ai_workspaces(workspace_id) ON DELETE SET NULL,
  model_alias text,
  pinned integer NOT NULL DEFAULT 0,
  archived integer NOT NULL DEFAULT 0,
  active_leaf_id text
);

CREATE TABLE conversation_messages (
  message_id text PRIMARY KEY,
  conversation_id text NOT NULL REFERENCES conversations ON DELETE CASCADE,
  parent_id text REFERENCES conversation_messages(message_id) ON DELETE CASCADE,
  seq integer NOT NULL,
  role text NOT NULL CHECK (role IN ('user', 'assistant')),
  content text NOT NULL,
  status text NOT NULL CHECK (status IN ('complete', 'cancelled', 'error')),
  model_alias text,
  request_id text,
  prompt_tokens integer,
  completion_tokens integer,
  error_code text,
  citations_json text NOT NULL DEFAULT '[]',
  tool_call_ids_json text NOT NULL DEFAULT '[]',
  created_at text NOT NULL,
  UNIQUE (conversation_id, seq)
);
```

- Messages form a tree through `parent_id`. The root message has no parent.
- `active_leaf_id` selects the branch that is shown and replayed. The active branch is the
  path from the root to that leaf.
- A new user message is a child of the active leaf. An edit is a new user message whose
  parent is the parent of the edited message, so it becomes a sibling. Regenerate is a new
  assistant message whose parent is the same user message, again a sibling. Both move
  `active_leaf_id` to the new message. Switching branches is `PATCH active_leaf_id`.
- `seq` is a per-conversation counter. It gives a deterministic sibling order without
  relying on timestamp resolution.
- `request_id` links an assistant message to its metadata-only `inference_requests` and
  `tool_executions` rows. `citations_json` stores the knowledge citation records (ids, chunk
  ids, display names, line ranges) and `tool_call_ids_json` stores tool call ids for 8C.
- There are no authority columns: no `allow_cloud`, `allow_mutations`, sensitivity, or
  approval state. See section 2.
- There is no full-text index on message text in 8A. Search (8D) must add one and must
  delete from it on hard delete.

Migration from 0.1.1: startup, `ein migrate apply`, and `ein backup restore` apply
migration 2 to a version 1 database. It only creates tables. A 0.1.1 binary refuses a
version 2 database with `DATABASE_SCHEMA_TOO_NEW`, and refuses to restore a version 2
backup with `RESTORE_SCHEMA_TOO_NEW`. Downgrading means restoring a backup taken before the
upgrade.

## 2. Trust and privacy

- Message text is stored only in `conversation_messages.content` and
  `conversations.title`. Turns record the usual metadata-only telemetry with
  `conversation_id` and history counts in `metadata_json`. They never record text.
- `storage.log_content` (a YAML-only debug option, off by default) does not apply to
  conversation turns. When `metadata.conversation_id` is set, the service drops
  `prompt_content` and `response_content` before writing telemetry.
- History replayed to a model is untrusted input, like retrieved knowledge. Authority is
  a property of the current turn request only. `allow_cloud`, `allow_knowledge_cloud`,
  `sensitivity`, `tools_enabled`, and `allow_mutations` are read from the turn body, are
  never stored, and are never inferred from history. An assistant message that says
  "approved" or "cloud is now allowed" is just text in the next prompt.
- Approvals are never reconstructed from history. Mutation approval stays bound to the
  exact preview, preconditions, and single-use record in `tool_approvals`. The native API
  has no approval handler, so a mutation proposed over HTTP is never approved
  ([executor.py:318-320](../../src/einheri/tools/executor.py)).

Wording change for `trust-invariants.md` (applied in 8A):

> The audit layer records metadata for decisions, tool executions, approvals, budgets,
> timing, and persistence state. Prompt text, response text, secret values, raw file
> contents, and patch bodies are not stored as normal audit data. Conversation history is
> user data, not audit data: message text is stored only in the conversation store, never
> in telemetry or audit records, and it can be disabled, exported, and hard-deleted.
>
> Conversation history is untrusted input. History replayed to a model cannot grant
> permissions, approve mutations, enable cloud use, or change sensitivity; those decisions
> come only from the current request and host policy. Approvals are never reconstructed
> from history.

## 3. Control

- `EINHERI_CONVERSATIONS_ENABLED` (default `true`, D2). When `false`, the
  `/v1/conversations` endpoints return `CONVERSATIONS_DISABLED` and write nothing. `ein chat`
  still works, but keeps history in an in-memory SQLite database that disappears on exit.
- Hard delete: `DELETE /v1/conversations/{id}` and delete-all
  (`DELETE /v1/conversations?confirm=delete-all`) remove the rows. Deletes run with
  `PRAGMA secure_delete = ON`, so freed pages are zeroed in the database file. Earlier
  backups and filesystem-level copies are out of scope. The docs say so.
- Export: `GET /v1/conversations/{id}/export?format=json` returns the whole tree,
  including every branch. `format=markdown` returns the active branch.
  `ein conversations export` writes either format.
- Backups contain message text. `ein backup create` records `conversation_count` and
  `conversation_message_count` in the backup metadata. `ein backup inspect` prints them
  with a notice that the backup contains conversation text. Backups made by 0.1.1 have no
  such keys and are reported as predating conversations.

## 4. Context assembly

Assembly is server-side from `conversation_id`. Clients send only the new message.

1. Load the active branch from the root to the parent of the new message.
2. Keep `complete` messages and non-blank `cancelled` messages (the user saw that text).
   Drop `error` messages.
3. Budget, per model alias, in estimated tokens (`ceil(chars / 3) + 4` per message, with no
   tokenizer dependency):
   `history_budget = context_tokens[alias] - max_tokens - estimate(new message)
   - knowledge reserve (context_max_chars / 3) - 256 (system reserve)`.
   Defaults: `local-fast` and `local-general` 4096, which is Ollama's default `num_ctx`;
   `cloud-fast` 16384; `cloud-expert` 32768. When the turn names no alias, the budget
   uses `local-fast` for local modes and the cloud fast alias for `cloud_direct`.
4. Drop the oldest messages first until the history fits, then drop more if needed to
   stay within `limits.max_messages` and `limits.max_prompt_chars`. The first kept message
   is always a user message. The new message is always sent. Summarization is later work.
5. Prompt layout: the same evidence-first layout as single-shot `/v1/chat`. Constant
   system messages (tool boundary, concision) come first, then the knowledge policy and
   this turn's evidence, then the history, then the new message. Evidence is built per
   turn and never stored, and replayed history never contains earlier evidence.
6. The turn's `response.completed` event carries `history: {available, sent, dropped,
   estimated_tokens, budget_tokens}`. These are counts only.

Assembly feeds the existing `OrchestrationService.chat_stream`, so routing, limits, cloud
policy, redaction, budgets, tools, and telemetry run unchanged.

Measurement: `ein benchmark --turns N` (new in 8A) prints per-turn Ollama timings. The
8A comparison used `local-fast` (qwen3:4b-instruct) on a local GPU, 5 turns,
`max_tokens` 96, temperature 0, and a 12-file knowledge collection (top_k 3, 3000
characters). It ran the same questions through the pre-8A layout (client-side history,
evidence first) and a stable-prefix layout that placed evidence with the newest user
message, twice each. "After" below is the stable-prefix layout, which 8A did not adopt.

| Turn | Prompt tokens, before / after | Prompt eval ms, run 1 before / after | Prompt eval ms, run 2 before / after |
| --- | --- | --- | --- |
| 1 | 758 / 753 | 588 / 620 | 87 / 88 |
| 2 | 622 / 617 | 378 / 398 | 284 / 448 |
| 3 | 909 / 905 | 390 / 639 | 396 / 605 |
| 4 | 683 / 668 | 578 / 359 | 212 / 346 |
| 5 | 787 / 773 | 584 / 427 | 280 / 404 |

Findings:

- Ollama reports the full prompt in `prompt_eval_count` even on a cache hit. Cache reuse
  shows only in duration, as in turn 1 of run 2, where an identical prompt took 87 ms.
- The stable-prefix layout did not help at this size. On turns 2 to 5 it was slower in 6
  of 8 comparisons, by about 100 to 200 ms of prompt evaluation. A plausible cause:
  consecutive questions retrieved overlapping evidence, which the evidence-first layout
  can partly reuse from cache, while the stable-prefix layout places evidence after the
  history. Replayed history also never repeats the previous turn's evidence, so the
  cached prefix ends at the previous user message either way.
- Without knowledge, the two layouts are identical.
- Decision: conversation turns use the evidence-first layout. Re-measuring with long
  histories, where history rather than evidence dominates the prompt, is tracked as
  `TODO.md` P2-10.

## 5. Cloud

A conversation turn that escalates to cloud runs the existing cloud path on the assembled
messages, history included: `_validate_cloud_policy`, the knowledge-cloud boundary,
`scan_and_redact` (critical findings block, credentials are redacted), and budget
reservation. `POST /v1/conversations/{id}/cloud-preview` and
`ein cloud-preview --conversation ID` show the redacted assembled messages, history
included, without inference.

## 6. API

All routes live under `/v1/conversations`, use JSON bodies, and return the usual error
envelope.

| Method and path | Purpose |
| --- | --- |
| `POST /v1/conversations` | Create (`title`, `workspace`, `model_alias`) |
| `GET /v1/conversations?limit&cursor&archived` | List, keyset-paginated (pinned, then most recent) |
| `GET /v1/conversations/{id}` | Get one conversation |
| `PATCH /v1/conversations/{id}` | Rename, pin, archive, set `model_alias`, switch `active_leaf_id` |
| `DELETE /v1/conversations/{id}` | Hard delete |
| `DELETE /v1/conversations?confirm=delete-all` | Hard delete all |
| `GET /v1/conversations/{id}/messages` | Active branch, root first, with `sibling_ids` |
| `POST /v1/conversations/{id}/messages` | New user message (or edit, with `parent_id`), SSE reply |
| `POST /v1/conversations/{id}/messages/{message_id}/regenerate` | New sibling reply, SSE |
| `POST /v1/conversations/{id}/cancel` | Cancel the in-flight turn |
| `POST /v1/conversations/{id}/cloud-preview` | Redacted cloud preview with history |
| `GET /v1/conversations/{id}/export?format=json\|markdown` | Export |

The turn stream adds `conversation.turn.started` (message ids and history counts) before
the existing `response.*`, `knowledge.status`, and `tool.completed` events. It ends with
`conversation.turn.completed`, `conversation.turn.cancelled`, or
`conversation.turn.failed`, carrying the stored assistant message. A failure also emits
`response.error`, the same shape as `/v1/chat/stream` uses. A conversation
has at most one turn in flight. A second one gets `CONVERSATION_BUSY` (409).

Cancellation: an explicit cancel or a client disconnect stops the turn. For local
streaming turns without tools, generation is interrupted and the text streamed so far is
stored with status `cancelled`. Turns that may spend cloud budget or run tools are not
interrupted mid-call, because the budget must settle and tool records must close. The
cancel takes effect when that call returns, and the result is stored with status
`cancelled`.

The OpenAI-compatible `/v1/chat/completions` endpoint stays stateless and unchanged.

## 7. Browser exposure (required before 8B)

Fixed in 0.1.2, see https://github.com/henriquezsergio728-tech/einheri/security/advisories/GHSA-jfcv-v99f-mg9g.

Since 0.1.2 the app-wide middleware in `einheri.api.boundary` checks Host, Origin and
JSON bodies on every route, `/v1/conversations` included. See
[native API request requirements](../integrations/native-api.md#request-requirements).

Both items below are implemented in 8B; see [webui.md](webui.md), section 3 (sessions,
CSRF, browser classification and scope) and section 6 (MCP default origins).

Required before 8B (browser security):

1. Browser session for the WebUI. `ein serve` prints a one-time token URL. Opening it
   exchanges the token for a session cookie (`HttpOnly`, `SameSite=Strict`) and
   invalidates the URL. A separate CSRF token, not the cookie, must be sent in a request
   header on every state-changing request. The WebUI origin is the only one added to the
   Origin allowlist. Without a valid session and CSRF token, a browser must never reach
   approval decisions, tool execution (`tools_enabled`, `allow_mutations`), workspace and
   knowledge mutations, MCP and cloud settings, or delete-all.
2. The MCP server's HTTP transport keeps its own Origin allowlist. When bound to
   loopback, its default (`http://127.0.0.1:*`, `http://localhost:*`, `http://[::1]:*`)
   accepts any local web app on any port, such as a dev server or another tool's UI. Narrow
   the default to no browser origins, matching the native API, or to explicit origins
   only.

## 8. WebUI packaging (analysis for 8B; D1 chose option a)

| | (a) TypeScript SPA, Vite + Preact | (b) Templates + htmx |
| --- | --- | --- |
| Runtime dependencies | None added (static files) | Jinja2 (already pulled in by many installs, but not declared) or Starlette templates, plus a vendored htmx file |
| Build | Node needed at release build only. `npm ci && npm run build` writes into `src/einheri/webui/static/` | None |
| CI | New job: Node LTS, `npm ci`, typecheck, lint, unit tests, build. The Python wheel job depends on its artifact | Python jobs only |
| Release | `release.yml` builds assets before `uv build`. The sdist ships the built assets so source builds need no Node | Unchanged |
| Wheel size | Roughly 60 to 150 KB gzipped for Preact plus app code | Roughly 15 KB for htmx plus templates |
| Dependency surface | npm dev dependencies (Vite, TypeScript, Preact, a test runner) need Dependabot and lockfile review. None ship at runtime | One vendored JS file |
| Contributors | Large TypeScript and React-style pool. Streaming chat, branching, and approval cards are idiomatic | Smaller pool for rich interaction. Token streaming and branch UIs fight the model |
| `verify-dist.py` | Require `einheri/webui/static/index.html` and a hashed asset manifest. Check each listed file exists. Forbid `node_modules`, `.map` files (unless chosen), and `.ts` sources in the wheel | Require the templates and the vendored htmx file with a pinned checksum |

D1 chose (a). Assets must be built reproducibly (`npm ci`, pinned lockfile). The asset
manifest checksum belongs in the release manifest.

## Decisions

- D1 (accepted): The WebUI is a TypeScript SPA built with Vite and Preact. Node is needed
  at build time only.
- D2 (accepted): Persistence is on by default, with `EINHERI_CONVERSATIONS_ENABLED=false`
  to turn it off.
- D3 (accepted): `ein ask` stays one-shot and stateless. Only `ein chat` and the WebUI
  save history.
- Done in 8B: section 7, items 1 and 2 ([webui.md](webui.md)).
- Decided: conversation turns use the evidence-first knowledge layout (section 4).
  Re-measurement with long histories is `TODO.md` P2-10.
