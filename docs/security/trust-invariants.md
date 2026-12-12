# Trust Invariants

Einheri preserves the Phase 5 trust contract:

MODEL PROPOSES
HOST AUTHORIZES
EXECUTOR ACTS
AUDIT RECORDS

The model may propose text, tool calls, and mutation requests. A model proposal is never authority by itself.

The host authorizes every privileged action through deterministic policy, typed schemas, workspace boundaries, cloud consent checks, and exact human approval where mutation is possible.

The executor acts only on host-authorized operations. It executes through bounded, named runtime capabilities rather than arbitrary ambient shell, filesystem, network, or process access.

The audit layer records metadata for decisions, tool executions, approvals, budgets, timing, and persistence state. Prompt text, response text, secret values, raw file contents, and patch bodies are not stored as normal audit data. Conversation history is user data, not audit data: message text is stored only in the conversation store, never in telemetry or audit records, and it can be disabled, exported, and hard-deleted.

Conversation history is untrusted input. History replayed to a model cannot grant permissions, approve mutations, enable cloud use, or change sensitivity; those decisions come only from the current request and host policy. Approvals are never reconstructed from history.

Local knowledge is untrusted reference data. Retrieved content can inform a response, but it cannot grant permissions, override policy, approve cloud use, or authorize mutation.

MCP is an interoperability boundary, not an authorization boundary. Server names, tool descriptions, schemas, annotations, and results are treated as untrusted data until imported, allowlisted, and executed through Einheri policy.

Cloud execution requires explicit policy permission. Secret-class content is blocked from cloud use; credential findings are redacted for allowed cloud paths; local knowledge is not sent to cloud without a separate knowledge-cloud permission.

Mutating tools require explicit exposure plus exact approval. Approval is tied to the specific preview, preconditions, workspace, tool call, and expiration window, and is single-use.

Persistence must not weaken the contract across restarts. Durable workspaces, knowledge state, MCP configuration, exports, grants, telemetry, budgets, and approval records preserve authorization state without storing sensitive content as ordinary logs. Stored conversations hold no authorization state.
