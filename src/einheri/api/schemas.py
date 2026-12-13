from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ErrorCode = Literal[
    "INVALID_REQUEST",
    "OLLAMA_UNAVAILABLE",
    "MODEL_UNAVAILABLE",
    "INFERENCE_TIMEOUT",
    "INFERENCE_FAILED",
    "OUTPUT_TRUNCATED",
    "EMPTY_MODEL_RESPONSE",
    "REASONING_OUTPUT_LEAK",
    "DATABASE_ERROR",
    "OFFLINE_POLICY_VIOLATION",
    "CLOUD_DISABLED",
    "CLOUD_NOT_ALLOWED",
    "CLOUD_POLICY_VIOLATION",
    "SENSITIVE_CONTENT_BLOCKED",
    "CLOUD_BUDGET_EXCEEDED",
    "CLOUD_GATEWAY_UNAVAILABLE",
    "CLOUD_AUTH_FAILED",
    "CLOUD_RATE_LIMITED",
    "CLOUD_TIMEOUT",
    "CLOUD_PROVIDER_ERROR",
    "CLOUD_MODEL_UNAVAILABLE",
    "KNOWLEDGE_DISABLED",
    "KNOWLEDGE_COLLECTION_NOT_FOUND",
    "KNOWLEDGE_RETRIEVAL_FAILED",
    "KNOWLEDGE_CONTEXT_EMPTY",
    "KNOWLEDGE_CLOUD_NOT_ALLOWED",
    "TOOL_NOT_FOUND",
    "TOOL_SCHEMA_INVALID",
    "TOOL_PERMISSION_DENIED",
    "TOOL_WORKSPACE_REQUIRED",
    "TOOL_APPROVAL_REQUIRED",
    "TOOL_RISK_NOT_ALLOWED",
    "TOOL_LIMIT_EXCEEDED",
    "TOOL_EXECUTION_FAILED",
    "TOOL_TIMEOUT",
    "TOOL_RESULT_TOO_LARGE",
    "BACKPRESSURE",
    "REQUEST_BOUNDARY_REJECTED",
    "COLLECTION_NOT_FOUND",
    "SOURCE_SECURITY_ERROR",
    "EMBEDDING_MODEL_UNAVAILABLE",
    "EMBEDDING_FAILED",
    "CONVERSATIONS_DISABLED",
    "CONVERSATION_NOT_FOUND",
    "CONVERSATION_MESSAGE_NOT_FOUND",
    "CONVERSATION_BUSY",
    "WEBUI_UNAUTHORIZED",
    "WEBUI_NOT_BUILT",
    "INTERNAL_ERROR",
]

MessageRole = Literal["system", "user", "assistant"]
ModelAlias = Literal["local-fast", "local-general", "cloud-fast", "cloud-expert"]
ExecutionMode = Literal["local_only", "local_first", "cloud_direct", "local_then_cloud_review"]
Sensitivity = Literal["public", "private", "secret"]
KnowledgeRetrievalMode = Literal["lexical", "vector", "hybrid"]


class ErrorBody(BaseModel):
    code: ErrorCode
    message: str
    request_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    error: ErrorBody


class ChatMessage(BaseModel):
    role: MessageRole
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def content_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message content cannot be blank")
        return value


class RouteRequest(BaseModel):
    prompt: str = Field(min_length=1)
    task_type: str | None = Field(default=None, max_length=64)
    force_model: str | None = None
    execution_mode: ExecutionMode = "local_only"
    allow_cloud: bool = False
    sensitivity: Sensitivity = "private"

    @field_validator("prompt")
    @classmethod
    def prompt_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("prompt cannot be blank")
        return value


class RouteResponse(BaseModel):
    selected_alias: ModelAlias
    selected_model: str
    reason: str
    complexity_score: int
    forced: bool
    execution_mode: ExecutionMode = "local_only"
    cloud: dict[str, Any] = Field(default_factory=dict)


class KnowledgeRequest(BaseModel):
    collections: list[str] = Field(min_length=1)
    mode: KnowledgeRetrievalMode = "hybrid"
    top_k: int | None = Field(default=None, ge=1, le=50)
    context_max_chars: int | None = Field(default=None, ge=500, le=64000)
    max_chunks_per_source: int | None = Field(default=None, ge=1, le=50)

    @field_validator("collections")
    @classmethod
    def collections_are_clean_unique(cls, values: list[str]) -> list[str]:
        clean = [value.strip() for value in values]
        if any(not value for value in clean):
            raise ValueError("knowledge collection references cannot be blank")
        if len(set(clean)) != len(clean):
            raise ValueError("knowledge collections cannot contain duplicates")
        return clean


class ChatRequest(BaseModel):
    messages: list[ChatMessage] = Field(min_length=1)
    task_type: str | None = Field(default=None, max_length=64)
    force_model: str | None = None
    execution_mode: ExecutionMode = "local_only"
    allow_cloud: bool = False
    allow_knowledge_cloud: bool = False
    sensitivity: Sensitivity = "private"
    fallback_to_local: bool = False
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int | None = Field(default=1000, ge=1)
    metadata: dict[str, Any] = Field(default_factory=dict)
    knowledge: KnowledgeRequest | None = None
    tools_enabled: bool = False
    allow_mutations: bool = False

    @model_validator(mode="after")
    def metadata_is_object(self) -> ChatRequest:
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be an object")
        return self


class Usage(BaseModel):
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class Timing(BaseModel):
    total_ms: int
    provider_ms: int | None = None
    first_token_ms: int | None = None
    provider_start_ms: int | None = None
    model_passes: int | None = None
    max_model_passes: int | None = None
    request_total_ms: int | None = None
    routing_ms: int | None = None
    retrieval_ms: int | None = None
    context_build_ms: int | None = None
    knowledge_retrieval_ms: int | None = None
    knowledge_pack_ms: int | None = None
    tool_catalog_build_ms: int | None = None
    tool_selection_model_ms: int | None = None
    tool_execution_ms: int | None = None
    continuation_model_ms: int | None = None
    prompt_eval_ms: int | None = None
    generation_ms: int | None = None
    load_ms: int | None = None
    provider_reported_total_ms: int | None = None
    ollama_prompt_eval_count: int | None = None
    ollama_eval_count: int | None = None
    ollama_prompt_eval_duration_ms: int | None = None
    ollama_eval_duration_ms: int | None = None
    ollama_load_duration_ms: int | None = None
    ollama_total_duration_ms: int | None = None


class RoutingInfo(BaseModel):
    complexity_score: int
    reason: str
    forced: bool
    trigger: str | None = None


class CloudInfo(BaseModel):
    used: bool = False
    attempted: bool = False
    redacted: bool = False
    sensitivity: Sensitivity = "private"
    reserved_cost_usd: float | None = None
    provider_reported_cost_usd: float | None = None
    actual_cost_usd: float | None = None
    charged_cost_usd: float | None = None
    budget_mode: str | None = None
    reservation_basis: str | None = None
    provider_request_id: str | None = None
    fallback_to_local: bool = False
    error_code: str | None = None


class KnowledgeCitation(BaseModel):
    id: str
    collection: str
    collection_id: str
    source_id: str
    document_id: str
    chunk_id: str
    display_name: str
    start_line: int | None = None
    end_line: int | None = None
    retrieval_method: str
    score: float


class KnowledgeInfo(BaseModel):
    used: bool = False
    collections: list[str] = Field(default_factory=list)
    retrieval_mode: KnowledgeRetrievalMode | None = None
    evidence_available: int = 0
    evidence_selected: int = 0
    context_chars: int = 0
    context_truncated: bool = False
    retrieval_latency_ms: int | None = None
    allow_knowledge_cloud: bool = False
    citations: list[KnowledgeCitation] = Field(default_factory=list)


class AttemptInfo(BaseModel):
    sequence: int
    provider: str
    model_alias: str
    status: str
    latency_ms: int | None = None
    error_code: str | None = None


class ToolExecutionInfo(BaseModel):
    tool_call_id: str
    tool_name: str
    risk: str
    status: str
    duration_ms: int | None = None
    approval_required: bool = False
    approval_state: str = "not_required"
    error_code: str | None = None
    truncated: bool = False


class ToolEvidence(BaseModel):
    tool_call_id: str
    tool_name: str
    status: str
    content: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    duration_ms: int | None = None


class ToolInfo(BaseModel):
    used: bool = False
    calls: list[ToolExecutionInfo] = Field(default_factory=list)
    evidence: list[ToolEvidence] = Field(default_factory=list)


class ChatResponse(BaseModel):
    request_id: str
    model_alias: ModelAlias
    model: str
    provider: Literal["ollama", "litellm"]
    content: str
    finish_reason: str | None = None
    usage: Usage
    timing: Timing
    routing: RoutingInfo
    cloud: CloudInfo = Field(default_factory=CloudInfo)
    knowledge: KnowledgeInfo = Field(default_factory=KnowledgeInfo)
    tools: ToolInfo = Field(default_factory=ToolInfo)
    attempts: list[AttemptInfo] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: Literal["ok"]
    service: Literal["einheri"]
    profile: Literal["offline", "hybrid"]
    version: str


class OllamaReady(BaseModel):
    reachable: bool
    models: dict[str, bool]


class DatabaseReady(BaseModel):
    writable: bool


class CloudReady(BaseModel):
    enabled: bool
    gateway_reachable: bool | None = None


class KnowledgeReady(BaseModel):
    enabled: bool
    embedding_model: str
    embedding_available: bool


class ReadyResponse(BaseModel):
    status: Literal["ready", "degraded", "not_ready"]
    service: Literal["einheri"]
    profile: Literal["offline", "hybrid"]
    version: str
    ollama: OllamaReady
    cloud: CloudReady
    database: DatabaseReady
    knowledge: KnowledgeReady | None = None


class ModelInfo(BaseModel):
    alias: ModelAlias
    provider: Literal["ollama", "litellm"]
    model: str
    available: bool
    enabled: bool = True
    gateway: str | None = None
    physical_model: str | None = None


class ModelsResponse(BaseModel):
    profile: Literal["offline", "hybrid"]
    models: list[ModelInfo]


class CloudPreviewRequest(ChatRequest):
    pass


class FindingInfo(BaseModel):
    type: str
    severity: Literal["critical", "credential"]
    count: int


class CloudPreviewResponse(BaseModel):
    eligible: bool
    selected_alias: ModelAlias | None = None
    sensitivity: Sensitivity
    redacted: bool = False
    findings: list[FindingInfo] = Field(default_factory=list)
    messages: list[ChatMessage] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)
    knowledge: KnowledgeInfo = Field(default_factory=KnowledgeInfo)
    reason: str | None = None


class KnowledgeCollectionCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("collection name cannot be blank")
        return clean


class KnowledgeCollectionResponse(BaseModel):
    collection_id: str
    name: str
    description: str | None = None
    created_at: str
    updated_at: str


class KnowledgeCollectionListResponse(BaseModel):
    collections: list[KnowledgeCollectionResponse]


class KnowledgeIndexRequest(BaseModel):
    path: str = Field(min_length=1)


class KnowledgeIndexResponse(BaseModel):
    collection_id: str
    collection: str
    files_discovered: int
    files_skipped: int
    binary_files_skipped: int
    secret_files_skipped: int
    files_changed: int
    files_unchanged: int
    documents_indexed: int
    chunks_created: int
    embedding_batches: int
    documents_deleted: int
    errors: int
    duration_ms: int


class KnowledgeStatusResponse(BaseModel):
    collection_id: str
    name: str
    description: str | None = None
    sources: int
    documents: int
    chunks: int
    last_indexed_at: str | None = None
    embedding_dimension: int | None = None


KnowledgeSearchMode = Literal["lexical", "vector", "hybrid"]


class KnowledgeSearchRequest(BaseModel):
    collection: str = Field(min_length=1)
    query: str = Field(min_length=1)
    top_k: int = Field(default=5, ge=1, le=50)
    mode: KnowledgeSearchMode = "hybrid"


class KnowledgeSearchResult(BaseModel):
    chunk_id: str
    source_id: str
    document_id: str
    path: str
    display_name: str
    start_line: int | None = None
    end_line: int | None = None
    text: str
    score: float
    method: str


class KnowledgeSearchResponse(BaseModel):
    collection_id: str
    collection: str
    query: str
    mode: KnowledgeSearchMode
    results: list[KnowledgeSearchResult]


class ConversationCreateRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    workspace: str | None = Field(default=None, min_length=1, max_length=4096)
    model_alias: str | None = Field(default=None, min_length=1, max_length=64)


class ConversationUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    pinned: bool | None = None
    archived: bool | None = None
    model_alias: str | None = Field(default=None, min_length=1, max_length=64)
    clear_model_alias: bool = False
    active_leaf_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("title")
    @classmethod
    def title_not_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("title cannot be blank")
        return value.strip() if value is not None else None


class ConversationTurnOptions(BaseModel):
    """Per-turn request options.

    Authority fields (cloud, sensitivity, tools, mutations) apply to this turn only. They
    are never stored with the conversation and never inferred from history.
    """

    model: str | None = Field(default=None, min_length=1, max_length=64)
    task_type: str | None = Field(default=None, max_length=64)
    execution_mode: ExecutionMode = "local_only"
    allow_cloud: bool = False
    allow_knowledge_cloud: bool = False
    sensitivity: Sensitivity = "private"
    fallback_to_local: bool = False
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    knowledge: KnowledgeRequest | None = None
    tools_enabled: bool = False
    allow_mutations: bool = False


class ConversationMessageCreateRequest(ConversationTurnOptions):
    content: str = Field(min_length=1)
    edit_of: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("content")
    @classmethod
    def content_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message content cannot be blank")
        return value


class ConversationCloudPreviewRequest(ConversationMessageCreateRequest):
    execution_mode: ExecutionMode = "cloud_direct"
