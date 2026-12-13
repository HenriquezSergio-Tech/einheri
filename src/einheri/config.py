from __future__ import annotations

import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    ValidationError,
    field_validator,
    model_validator,
)

from einheri.paths import default_paths

SERVICE_NAME = "einheri"


class NetworkConfig(BaseModel):
    allow_remote_providers: bool = False
    allow_web_access: bool = False


class OllamaConfig(BaseModel):
    model_config = ConfigDict(validate_default=True)

    base_url: HttpUrl = Field(default="http://127.0.0.1:11434")
    timeout_seconds: float = Field(default=180, gt=0, le=600)
    local_fast_grounded_num_ctx: int | None = Field(default=4096, ge=1024, le=262144)
    local_fast_keep_alive: str = "10m"
    local_general_keep_alive: str = "5m"
    embedding_keep_alive: str = "10m"

    @field_validator("local_fast_keep_alive", "local_general_keep_alive", "embedding_keep_alive")
    @classmethod
    def keep_alive_not_blank(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("Ollama keep_alive values cannot be empty")
        if any(char in clean for char in "\x00\r\n"):
            raise ValueError("Ollama keep_alive values cannot contain control characters")
        return clean


class ModelConfig(BaseModel):
    lightweight: str = "qwen3:4b-instruct"
    general: str = "qwen3:8b"
    embedding: str = "qwen3-embedding:0.6b"

    @field_validator("lightweight", "general", "embedding")
    @classmethod
    def local_model_name(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("model name cannot be empty")
        if "://" in clean or "/" in clean.split(":")[0]:
            raise ValueError("remote model identifiers are not allowed in offline profile")
        return clean


class CloudPricingCeilingConfig(BaseModel):
    input_usd_per_million_tokens: Decimal | None = None
    output_usd_per_million_tokens: Decimal | None = None
    safety_multiplier: Decimal = Decimal("1.25")
    max_output_tokens: int = Field(default=512, ge=1)

    @field_validator(
        "input_usd_per_million_tokens",
        "output_usd_per_million_tokens",
        "safety_multiplier",
    )
    @classmethod
    def non_negative_decimal(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and value < 0:
            raise ValueError("cloud pricing ceiling values cannot be negative")
        return value

    @model_validator(mode="after")
    def valid_multiplier(self) -> CloudPricingCeilingConfig:
        if self.safety_multiplier <= 0:
            raise ValueError("cloud cost safety multiplier must be positive")
        return self


class CloudConfig(BaseModel):
    enabled: bool = False
    gateway_url: HttpUrl | None = None
    gateway_key: str | None = None
    gateway_timeout_seconds: float = Field(default=120, gt=0, le=600)
    fast_alias: str = "cloud-fast"
    expert_alias: str = "cloud-expert"
    escalation_mode: str = "manual"
    auto_complexity_threshold: int = Field(default=7, ge=0, le=10)
    allowed_sensitivities: list[str] = Field(default_factory=lambda: ["public", "private"])
    trust_litellm_reported_cost: bool = False
    pricing_ceiling: dict[str, CloudPricingCeilingConfig] = Field(
        default_factory=lambda: {
            "cloud-fast": CloudPricingCeilingConfig(max_output_tokens=512),
            "cloud-expert": CloudPricingCeilingConfig(max_output_tokens=1200),
        }
    )

    @field_validator("fast_alias", "expert_alias")
    @classmethod
    def cloud_alias_not_blank(cls, value: str) -> str:
        clean = value.strip()
        if clean not in {"cloud-fast", "cloud-expert"}:
            raise ValueError("cloud aliases must be cloud-fast or cloud-expert")
        return clean

    @field_validator("escalation_mode")
    @classmethod
    def valid_escalation_mode(cls, value: str) -> str:
        clean = value.strip().lower()
        if clean not in {"manual", "auto"}:
            raise ValueError("escalation_mode must be manual or auto")
        return clean

    @field_validator("allowed_sensitivities")
    @classmethod
    def valid_sensitivities(cls, values: list[str]) -> list[str]:
        allowed = {"public", "private"}
        clean = []
        for value in values:
            normalized = value.strip().lower()
            if normalized not in allowed:
                raise ValueError("cloud allowed_sensitivities may only include public or private")
            clean.append(normalized)
        return clean


class BudgetsConfig(BaseModel):
    mode: Literal["hard", "admission"] = "hard"
    reservation_basis: Literal["configured_cost_ceiling", "fixed_alias_reservation"] = (
        "configured_cost_ceiling"
    )
    daily_usd: Decimal = Field(default=Decimal("2.0"), gt=0)
    per_request_usd: Decimal = Field(default=Decimal("0.25"), gt=0)
    reservation_usd: dict[str, Decimal] = Field(
        default_factory=lambda: {
            "cloud-fast": Decimal("0.05"),
            "cloud-expert": Decimal("0.25"),
        }
    )

    @model_validator(mode="after")
    def validate_budget_mode(self) -> BudgetsConfig:
        if self.mode == "hard":
            self.reservation_basis = "configured_cost_ceiling"
            return self
        self.reservation_basis = "fixed_alias_reservation"
        for alias in ("cloud-fast", "cloud-expert"):
            value = self.reservation_usd.get(alias)
            if value is None or value <= 0:
                raise ValueError(f"reservation for {alias} must be positive")
            if value > self.per_request_usd:
                raise ValueError(f"reservation for {alias} exceeds per-request budget")
        return self


class PrivacyConfig(BaseModel):
    content_logging: bool = False
    critical_secret_action: str = "block"
    credential_action: str = "redact"

    @field_validator("critical_secret_action")
    @classmethod
    def critical_action(cls, value: str) -> str:
        if value != "block":
            raise ValueError("Phase 2 requires critical secrets to be blocked")
        return value

    @field_validator("credential_action")
    @classmethod
    def credential_action_valid(cls, value: str) -> str:
        if value != "redact":
            raise ValueError("Phase 2 requires credentials to be redacted")
        return value


class RoutingConfig(BaseModel):
    default_model: str = "lightweight"
    complexity_threshold: int = Field(default=4, ge=0, le=10)
    allow_model_fallback: bool = False

    @field_validator("default_model")
    @classmethod
    def known_default(cls, value: str) -> str:
        if value not in {"lightweight", "general"}:
            raise ValueError("default_model must be lightweight or general")
        return value


class StorageConfig(BaseModel):
    database_path: Path = Field(default_factory=lambda: default_paths().database_file)
    log_content: bool = False


class LimitsConfig(BaseModel):
    max_body_bytes: int = Field(default=262144, gt=0)
    max_messages: int = Field(default=32, ge=1, le=128)
    max_message_chars: int = Field(default=24000, ge=1)
    max_prompt_chars: int = Field(default=64000, ge=1)
    max_tokens_limit: int = Field(default=8192, ge=1)


class KnowledgeConfig(BaseModel):
    enabled: bool = True
    embedding_timeout_seconds: float = Field(default=120, gt=0, le=600)
    target_chunk_chars: int = Field(default=1400, ge=200, le=12000)
    chunk_overlap_chars: int = Field(default=200, ge=0, le=4000)
    max_vector_candidates: int = Field(default=5000, ge=1, le=100000)
    batch_size: int = Field(default=16, ge=1, le=128)
    chat_top_k: int = Field(default=6, ge=1, le=50)
    chat_max_collections: int = Field(default=4, ge=1, le=20)
    chat_context_max_chars: int = Field(default=8000, ge=500, le=64000)
    chat_max_chunks_per_source: int | None = Field(default=None, ge=1, le=50)
    ignore_patterns: list[str] = Field(
        default_factory=lambda: [
            ".git",
            ".venv",
            "node_modules",
            "target",
            "dist",
            "build",
            "__pycache__",
            ".pytest_cache",
            ".coverage",
            "coverage",
            "htmlcov",
        ]
    )
    secret_patterns: list[str] = Field(
        default_factory=lambda: [
            ".env",
            ".env.*",
            "*.pem",
            "*.key",
            "*credentials*",
            "*credential*",
            "*secrets*",
            "*secret*",
        ]
    )

    @model_validator(mode="after")
    def validate_chunking(self) -> KnowledgeConfig:
        if self.chunk_overlap_chars >= self.target_chunk_chars:
            raise ValueError("knowledge chunk overlap must be smaller than target chunk size")
        return self


class ToolConfig(BaseModel):
    enabled: bool = True
    max_calls_per_request: int = Field(default=4, ge=0, le=16)
    result_max_chars: int = Field(default=6000, ge=500, le=64000)
    timeout_seconds: float = Field(default=5, gt=0, le=60)
    approval_ttl_seconds: int = Field(default=300, ge=30, le=3600)


class OperationsConfig(BaseModel):
    max_concurrent_model_requests: int = Field(default=1, ge=1, le=8)
    model_backpressure_timeout_seconds: float = Field(default=0.25, ge=0, le=30)
    max_concurrent_tool_requests: int = Field(default=8, ge=1, le=64)
    max_concurrent_mcp_calls: int = Field(default=4, ge=1, le=32)


CONVERSATION_CONTEXT_ALIASES = ("local-fast", "local-general", "cloud-fast", "cloud-expert")
DEFAULT_CONVERSATION_CONTEXT_TOKENS = {
    "local-fast": 4096,
    "local-general": 4096,
    "cloud-fast": 16384,
    "cloud-expert": 32768,
}


class ConversationConfig(BaseModel):
    enabled: bool = True
    context_tokens: dict[str, int] = Field(
        default_factory=lambda: dict(DEFAULT_CONVERSATION_CONTEXT_TOKENS)
    )
    title_max_chars: int = Field(default=80, ge=16, le=200)

    @field_validator("context_tokens")
    @classmethod
    def context_tokens_valid(cls, values: dict[str, int]) -> dict[str, int]:
        merged = {**DEFAULT_CONVERSATION_CONTEXT_TOKENS, **values}
        for alias, tokens in merged.items():
            if tokens < 1024 or tokens > 1_048_576:
                raise ValueError(
                    f"conversation context_tokens for {alias} must be between 1024 and 1048576"
                )
        return merged


class McpToolImportConfig(BaseModel):
    enabled: bool = True
    remote_name: str
    risk: Literal["READ_ONLY", "MUTATING", "EXTERNAL", "PRIVILEGED"]
    workspace_required: bool = False

    @field_validator("remote_name")
    @classmethod
    def valid_remote_tool_name(cls, value: str) -> str:
        clean = value.strip()
        if not clean or len(clean) > 96:
            raise ValueError("MCP remote tool names must be 1-96 characters")
        if any(char in clean for char in "\x00\r\n/\\"):
            raise ValueError("MCP remote tool names contain invalid characters")
        return clean


class McpServerConfig(BaseModel):
    name: str
    enabled: bool = True
    transport: Literal["stdio"] = "stdio"
    command: str
    args: list[str] = Field(default_factory=list)
    cwd: Path | None = None
    env: dict[str, str] = Field(default_factory=dict)
    tools: list[McpToolImportConfig] = Field(default_factory=list)
    startup_timeout_seconds: float = Field(default=5, gt=0, le=30)
    call_timeout_seconds: float = Field(default=5, gt=0, le=60)
    result_max_chars: int = Field(default=6000, ge=500, le=64000)

    @field_validator("name")
    @classmethod
    def valid_server_name(cls, value: str) -> str:
        clean = value.strip()
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", clean):
            raise ValueError("MCP server names must match [a-z][a-z0-9_-]{0,31}")
        return clean

    @field_validator("command")
    @classmethod
    def command_not_remote_or_shell(cls, value: str) -> str:
        clean = value.strip()
        if not clean:
            raise ValueError("MCP command cannot be empty")
        if "://" in clean:
            raise ValueError("remote MCP URLs are not supported in Phase 4D")
        if any(token in clean for token in (";", "|", "&", "$(", "`", "\n")):
            raise ValueError("MCP command must be an executable path/name, not shell syntax")
        return clean

    @field_validator("args")
    @classmethod
    def args_are_plain_argv(cls, values: list[str]) -> list[str]:
        for value in values:
            if "\x00" in value or "\n" in value:
                raise ValueError("MCP argv entries cannot contain control characters")
        return values

    @model_validator(mode="after")
    def unique_tool_names(self) -> McpServerConfig:
        names = [tool.remote_name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ValueError("MCP server tool imports must be unique per server")
        return self


class McpConfig(BaseModel):
    enabled: bool = False
    servers: list[McpServerConfig] = Field(default_factory=list)
    max_tools_per_server: int = Field(default=32, ge=1, le=128)
    max_schema_chars: int = Field(default=12000, ge=1000, le=64000)
    max_description_chars: int = Field(default=500, ge=80, le=4000)
    stderr_max_chars: int = Field(default=4000, ge=0, le=64000)

    @model_validator(mode="after")
    def unique_servers(self) -> McpConfig:
        names = [server.name for server in self.servers]
        if len(set(names)) != len(names):
            raise ValueError("MCP server names must be unique")
        return self


class McpServerAuthConfig(BaseModel):
    enabled: bool = False
    verifier_mode: Literal["dev_hs256", "jwks"] = "dev_hs256"
    issuer_url: HttpUrl | None = None
    resource_url: HttpUrl | None = None
    required_scopes: list[str] = Field(default_factory=lambda: ["mcp:read"])
    jwt_hs256_secret_env: str | None = None
    jwks_url: HttpUrl | None = None
    jwks_algorithms: list[str] = Field(default_factory=lambda: ["RS256"])
    jwks_cache_ttl_seconds: int = Field(default=300, ge=1, le=86400)
    jwks_timeout_seconds: float = Field(default=5, gt=0, le=30)
    allowed_origins: list[str] = Field(default_factory=list)
    allowed_hosts: list[str] = Field(default_factory=list)
    max_request_body_bytes: int = Field(default=262144, ge=1024, le=4_194_304)
    max_concurrent_tool_calls: int = Field(default=8, ge=1, le=64)

    @field_validator("jwks_algorithms")
    @classmethod
    def validate_jwks_algorithms(cls, values: list[str]) -> list[str]:
        clean = [value.strip().upper() for value in values if value.strip()]
        if not clean:
            raise ValueError("MCP server JWKS verifier requires at least one algorithm")
        if "NONE" in clean or any(value.startswith("HS") for value in clean):
            raise ValueError("MCP server JWKS verifier does not allow none or HMAC algorithms")
        return clean

    @model_validator(mode="after")
    def validate_auth_config(self) -> McpServerAuthConfig:
        if self.enabled:
            if self.issuer_url is None:
                raise ValueError("MCP server auth requires issuer_url")
            if self.resource_url is None:
                raise ValueError("MCP server auth requires resource_url")
            if not self.required_scopes:
                raise ValueError("MCP server auth requires at least one scope")
            if self.verifier_mode == "dev_hs256" and not self.jwt_hs256_secret_env:
                raise ValueError("MCP server dev_hs256 verifier requires jwt_hs256_secret_env")
            if self.verifier_mode == "jwks":
                if self.jwks_url is None:
                    raise ValueError("MCP server JWKS verifier requires jwks_url")
                _validate_jwks_url(str(self.jwks_url))
        return self


class ApiBoundaryConfig(BaseModel):
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_origins: list[str] = Field(default_factory=list)


class WebUIConfig(BaseModel):
    enabled: bool = True


class Settings(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8090, ge=1, le=65535)
    profile: str = "offline"
    log_level: str = "INFO"
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    models: ModelConfig = Field(default_factory=ModelConfig)
    cloud: CloudConfig = Field(default_factory=CloudConfig)
    budgets: BudgetsConfig = Field(default_factory=BudgetsConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    knowledge: KnowledgeConfig = Field(default_factory=KnowledgeConfig)
    tools: ToolConfig = Field(default_factory=ToolConfig)
    operations: OperationsConfig = Field(default_factory=OperationsConfig)
    mcp: McpConfig = Field(default_factory=McpConfig)
    mcp_server_auth: McpServerAuthConfig = Field(default_factory=McpServerAuthConfig)
    conversations: ConversationConfig = Field(default_factory=ConversationConfig)
    api: ApiBoundaryConfig = Field(default_factory=ApiBoundaryConfig)
    webui: WebUIConfig = Field(default_factory=WebUIConfig)

    @field_validator("profile")
    @classmethod
    def supported_profile(cls, value: str) -> str:
        clean = value.strip().lower()
        if clean not in {"offline", "hybrid"}:
            raise ValueError("profile must be offline or hybrid")
        return clean

    @model_validator(mode="after")
    def validate_profile(self) -> Settings:
        if self.profile == "offline" and self.cloud.enabled:
            raise ValueError("offline profile cannot enable cloud")
        if self.profile == "hybrid" and self.cloud.enabled:
            if self.cloud.gateway_url is None:
                raise ValueError("hybrid cloud requires cloud.gateway_url")
            if not self.cloud.gateway_key:
                raise ValueError("hybrid cloud requires a LiteLLM gateway key")
            if self.cloud.fast_alias == self.cloud.expert_alias:
                raise ValueError("cloud aliases must be distinct")
        return self

    @field_validator("host")
    @classmethod
    def localhost_default_boundary(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("host cannot be empty")
        return value.strip()

    def enforce_offline_policy(self) -> None:
        if self.network.allow_remote_providers or self.network.allow_web_access:
            raise OfflinePolicyViolation(
                "Remote providers and web access are controlled by cloud policy"
            )
        allowed_hosts = {
            "127.0.0.1",
            "localhost",
            "::1",
            "host.docker.internal",
            "host.containers.internal",
        }
        if self.ollama.base_url.host not in allowed_hosts:
            raise OfflinePolicyViolation(
                "Ollama base URL must point to localhost in offline profile"
            )

    @property
    def model_aliases(self) -> dict[str, str]:
        aliases = {
            "local-fast": self.models.lightweight,
            "local-general": self.models.general,
        }
        if self.profile == "hybrid" and self.cloud.enabled:
            aliases[self.cloud.fast_alias] = self.cloud.fast_alias
            aliases[self.cloud.expert_alias] = self.cloud.expert_alias
        return aliases

    @property
    def local_model_aliases(self) -> dict[str, str]:
        return {
            "local-fast": self.models.lightweight,
            "local-general": self.models.general,
        }

    @property
    def cloud_model_aliases(self) -> dict[str, str]:
        if self.profile != "hybrid" or not self.cloud.enabled:
            return {}
        return {
            self.cloud.fast_alias: self.cloud.fast_alias,
            self.cloud.expert_alias: self.cloud.expert_alias,
        }


class OfflinePolicyViolation(RuntimeError):
    pass


def _parse_scalar(value: str) -> Any:
    clean = value.strip().strip("\"'")
    if clean.lower() == "true":
        return True
    if clean.lower() == "false":
        return False
    try:
        return int(clean)
    except ValueError:
        pass
    try:
        return float(clean)
    except ValueError:
        if clean.lower() in {"null", "none", "~"}:
            return None
        return clean


def _load_simple_yaml(path: Path) -> dict[str, Any]:
    lines = []
    raw_lines = path.read_text(encoding="utf-8").splitlines()
    for index, raw_line in enumerate(raw_lines):
        line = raw_line.split("#", 1)[0].rstrip()
        if line.strip():
            indent = len(line) - len(line.lstrip(" "))
            lines.append((index, indent, line.strip()))

    def parse_block(start: int, indent: int) -> tuple[Any, int]:
        if start < len(lines) and lines[start][2].startswith("- "):
            result: list[Any] = []
        else:
            result = {}
        index = start
        while index < len(lines):
            _, current_indent, stripped = lines[index]
            if current_indent < indent:
                break
            if current_indent > indent:
                break
            if stripped.startswith("- "):
                if not isinstance(result, list):
                    break
                result.append(_parse_scalar(stripped[2:]))
                index += 1
                continue
            if not isinstance(result, dict) or ":" not in stripped:
                index += 1
                continue
            key, value = stripped.split(":", 1)
            key = key.strip()
            value = value.strip()
            if value:
                result[key] = _parse_scalar(value)
                index += 1
            else:
                next_indent = lines[index + 1][1] if index + 1 < len(lines) else indent + 2
                child, index = parse_block(index + 1, next_indent)
                result[key] = child
        return result, index

    parsed, _ = parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {}


def _merge_env(config: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    merged = dict(config)
    if value := env.get("EINHERI_HOST"):
        merged["host"] = value
    if value := env.get("EINHERI_PORT"):
        merged["port"] = int(value)
    if value := env.get("EINHERI_PROFILE"):
        merged["profile"] = value
    if value := env.get("EINHERI_LOG_LEVEL"):
        merged["log_level"] = value
    if value := env.get("EINHERI_OLLAMA_URL"):
        merged.setdefault("ollama", {})["base_url"] = value
    if value := env.get("EINHERI_REQUEST_TIMEOUT"):
        merged.setdefault("ollama", {})["timeout_seconds"] = float(value)
    if value := env.get("EINHERI_LOCAL_FAST_GROUNDED_NUM_CTX"):
        merged.setdefault("ollama", {})["local_fast_grounded_num_ctx"] = int(value)
    if value := env.get("EINHERI_LOCAL_FAST_KEEP_ALIVE"):
        merged.setdefault("ollama", {})["local_fast_keep_alive"] = value
    if value := env.get("EINHERI_LOCAL_GENERAL_KEEP_ALIVE"):
        merged.setdefault("ollama", {})["local_general_keep_alive"] = value
    if value := env.get("EINHERI_EMBEDDING_KEEP_ALIVE"):
        merged.setdefault("ollama", {})["embedding_keep_alive"] = value
    if value := env.get("EINHERI_LIGHT_MODEL"):
        merged.setdefault("models", {})["lightweight"] = value
    if value := env.get("EINHERI_GENERAL_MODEL"):
        merged.setdefault("models", {})["general"] = value
    if value := env.get("EINHERI_EMBED_MODEL"):
        merged.setdefault("models", {})["embedding"] = value
    if value := env.get("EINHERI_DATABASE_PATH"):
        merged.setdefault("storage", {})["database_path"] = value
    if value := env.get("EINHERI_CLOUD_ENABLED"):
        merged.setdefault("cloud", {})["enabled"] = _parse_scalar(value)
    if value := env.get("EINHERI_CLOUD_ESCALATION_MODE"):
        merged.setdefault("cloud", {})["escalation_mode"] = value
    if value := env.get("EINHERI_LITELLM_URL"):
        merged.setdefault("cloud", {})["gateway_url"] = value
    if value := env.get("EINHERI_LITELLM_KEY"):
        merged.setdefault("cloud", {})["gateway_key"] = value
    if value := env.get("EINHERI_CLOUD_FAST_ALIAS"):
        merged.setdefault("cloud", {})["fast_alias"] = value
    if value := env.get("EINHERI_CLOUD_EXPERT_ALIAS"):
        merged.setdefault("cloud", {})["expert_alias"] = value
    if value := env.get("EINHERI_CLOUD_TIMEOUT"):
        merged.setdefault("cloud", {})["gateway_timeout_seconds"] = float(value)
    if value := env.get("EINHERI_CLOUD_AUTO_THRESHOLD"):
        merged.setdefault("cloud", {})["auto_complexity_threshold"] = int(value)
    if value := env.get("EINHERI_TRUST_LITELLM_REPORTED_COST"):
        merged.setdefault("cloud", {})["trust_litellm_reported_cost"] = _parse_scalar(value)
    if value := env.get("EINHERI_CLOUD_DAILY_BUDGET_USD"):
        merged.setdefault("budgets", {})["daily_usd"] = value
    if value := env.get("EINHERI_CLOUD_PER_REQUEST_BUDGET_USD"):
        merged.setdefault("budgets", {})["per_request_usd"] = value
    if value := env.get("EINHERI_CLOUD_BUDGET_MODE"):
        merged.setdefault("budgets", {})["mode"] = value
    reservations = dict(merged.setdefault("budgets", {}).get("reservation_usd", {}))
    if value := env.get("EINHERI_CLOUD_FAST_RESERVATION_USD"):
        reservations["cloud-fast"] = float(value)
    if value := env.get("EINHERI_CLOUD_EXPERT_RESERVATION_USD"):
        reservations["cloud-expert"] = float(value)
    if reservations:
        merged.setdefault("budgets", {})["reservation_usd"] = reservations
    pricing = dict(merged.setdefault("cloud", {}).get("pricing_ceiling", {}))
    for alias, prefix in (
        ("cloud-fast", "EINHERI_CLOUD_FAST"),
        ("cloud-expert", "EINHERI_CLOUD_EXPERT"),
    ):
        alias_pricing = dict(pricing.get(alias, {}))
        if value := env.get(f"{prefix}_INPUT_USD_PER_1M_CEILING"):
            alias_pricing["input_usd_per_million_tokens"] = value
        if value := env.get(f"{prefix}_OUTPUT_USD_PER_1M_CEILING"):
            alias_pricing["output_usd_per_million_tokens"] = value
        if value := env.get(f"{prefix}_MAX_OUTPUT_TOKENS"):
            alias_pricing["max_output_tokens"] = int(value)
        if value := env.get("EINHERI_CLOUD_COST_SAFETY_MULTIPLIER"):
            alias_pricing["safety_multiplier"] = value
        if alias_pricing:
            pricing[alias] = alias_pricing
    if pricing:
        merged.setdefault("cloud", {})["pricing_ceiling"] = pricing
    if value := env.get("EINHERI_CLOUD_CONTENT_LOGGING"):
        merged.setdefault("privacy", {})["content_logging"] = _parse_scalar(value)
    if value := env.get("EINHERI_KNOWLEDGE_ENABLED"):
        merged.setdefault("knowledge", {})["enabled"] = _parse_scalar(value)
    if value := env.get("EINHERI_EMBED_TIMEOUT"):
        merged.setdefault("knowledge", {})["embedding_timeout_seconds"] = float(value)
    if value := env.get("EINHERI_KNOWLEDGE_CHUNK_CHARS"):
        merged.setdefault("knowledge", {})["target_chunk_chars"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_CHUNK_OVERLAP"):
        merged.setdefault("knowledge", {})["chunk_overlap_chars"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_MAX_VECTOR_CANDIDATES"):
        merged.setdefault("knowledge", {})["max_vector_candidates"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_BATCH_SIZE"):
        merged.setdefault("knowledge", {})["batch_size"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_CHAT_TOP_K"):
        merged.setdefault("knowledge", {})["chat_top_k"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_CHAT_MAX_COLLECTIONS"):
        merged.setdefault("knowledge", {})["chat_max_collections"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_CONTEXT_MAX_CHARS"):
        merged.setdefault("knowledge", {})["chat_context_max_chars"] = int(value)
    if value := env.get("EINHERI_KNOWLEDGE_MAX_CHUNKS_PER_SOURCE"):
        merged.setdefault("knowledge", {})["chat_max_chunks_per_source"] = int(value)
    if value := env.get("EINHERI_TOOLS_ENABLED"):
        merged.setdefault("tools", {})["enabled"] = _parse_scalar(value)
    if value := env.get("EINHERI_MAX_TOOL_CALLS_PER_REQUEST"):
        merged.setdefault("tools", {})["max_calls_per_request"] = int(value)
    if value := env.get("EINHERI_TOOL_RESULT_MAX_CHARS"):
        merged.setdefault("tools", {})["result_max_chars"] = int(value)
    if value := env.get("EINHERI_TOOL_TIMEOUT_SECONDS"):
        merged.setdefault("tools", {})["timeout_seconds"] = float(value)
    if value := env.get("EINHERI_TOOL_APPROVAL_TTL_SECONDS"):
        merged.setdefault("tools", {})["approval_ttl_seconds"] = int(value)
    if value := env.get("EINHERI_MAX_CONCURRENT_MODEL_REQUESTS"):
        merged.setdefault("operations", {})["max_concurrent_model_requests"] = int(value)
    if value := env.get("EINHERI_MODEL_BACKPRESSURE_TIMEOUT_SECONDS"):
        merged.setdefault("operations", {})["model_backpressure_timeout_seconds"] = float(value)
    if value := env.get("EINHERI_MAX_CONCURRENT_TOOL_REQUESTS"):
        merged.setdefault("operations", {})["max_concurrent_tool_requests"] = int(value)
    if value := env.get("EINHERI_MAX_CONCURRENT_MCP_CALLS"):
        merged.setdefault("operations", {})["max_concurrent_mcp_calls"] = int(value)
    if value := env.get("EINHERI_MCP_ENABLED"):
        merged.setdefault("mcp", {})["enabled"] = _parse_scalar(value)
    if value := env.get("EINHERI_MCP_SERVERS_JSON"):
        import json

        merged.setdefault("mcp", {})["servers"] = json.loads(value)
    if value := env.get("EINHERI_MCP_SERVER_AUTH_ENABLED"):
        merged.setdefault("mcp_server_auth", {})["enabled"] = _parse_scalar(value)
    if value := env.get("EINHERI_MCP_SERVER_VERIFIER_MODE"):
        merged.setdefault("mcp_server_auth", {})["verifier_mode"] = value
    if value := env.get("EINHERI_MCP_SERVER_ISSUER_URL"):
        merged.setdefault("mcp_server_auth", {})["issuer_url"] = value
    if value := env.get("EINHERI_MCP_SERVER_RESOURCE_URL"):
        merged.setdefault("mcp_server_auth", {})["resource_url"] = value
    if value := env.get("EINHERI_MCP_SERVER_REQUIRED_SCOPES"):
        merged.setdefault("mcp_server_auth", {})["required_scopes"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_MCP_SERVER_JWT_HS256_SECRET_ENV"):
        merged.setdefault("mcp_server_auth", {})["jwt_hs256_secret_env"] = value
    if value := env.get("EINHERI_MCP_SERVER_JWKS_URL"):
        merged.setdefault("mcp_server_auth", {})["jwks_url"] = value
    if value := env.get("EINHERI_MCP_SERVER_JWKS_ALGORITHMS"):
        merged.setdefault("mcp_server_auth", {})["jwks_algorithms"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_MCP_SERVER_JWKS_CACHE_TTL_SECONDS"):
        merged.setdefault("mcp_server_auth", {})["jwks_cache_ttl_seconds"] = int(value)
    if value := env.get("EINHERI_MCP_SERVER_JWKS_TIMEOUT_SECONDS"):
        merged.setdefault("mcp_server_auth", {})["jwks_timeout_seconds"] = float(value)
    if value := env.get("EINHERI_MCP_SERVER_ALLOWED_ORIGINS"):
        merged.setdefault("mcp_server_auth", {})["allowed_origins"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_MCP_SERVER_ALLOWED_HOSTS"):
        merged.setdefault("mcp_server_auth", {})["allowed_hosts"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_MCP_SERVER_MAX_BODY_BYTES"):
        merged.setdefault("mcp_server_auth", {})["max_request_body_bytes"] = int(value)
    if value := env.get("EINHERI_MCP_SERVER_MAX_CONCURRENT_TOOL_CALLS"):
        merged.setdefault("mcp_server_auth", {})["max_concurrent_tool_calls"] = int(value)
    if value := env.get("EINHERI_CONVERSATIONS_ENABLED"):
        merged.setdefault("conversations", {})["enabled"] = _parse_scalar(value)
    for alias in CONVERSATION_CONTEXT_ALIASES:
        env_name = "EINHERI_CONVERSATION_CONTEXT_TOKENS_" + alias.upper().replace("-", "_")
        if value := env.get(env_name):
            conversations = merged.setdefault("conversations", {})
            context_tokens = dict(conversations.get("context_tokens") or {})
            context_tokens[alias] = int(value)
            conversations["context_tokens"] = context_tokens
    if value := env.get("EINHERI_API_ALLOWED_HOSTS"):
        merged.setdefault("api", {})["allowed_hosts"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_API_ALLOWED_ORIGINS"):
        merged.setdefault("api", {})["allowed_origins"] = [
            item.strip() for item in value.split(",") if item.strip()
        ]
    if value := env.get("EINHERI_WEBUI_ENABLED"):
        merged.setdefault("webui", {})["enabled"] = _parse_scalar(value)
    return merged


def _validate_jwks_url(value: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}:
        return
    raise ValueError("MCP server JWKS URL must be https, or local loopback http for tests")


def load_settings(config_path: Path | None = None, env: dict[str, str] | None = None) -> Settings:
    environ = env or os.environ
    paths = default_paths(environ)
    path = config_path or Path(environ.get("EINHERI_CONFIG", paths.config_file))
    raw = _load_simple_yaml(path) if path.exists() else {}
    if "storage" not in raw or "database_path" not in raw.get("storage", {}):
        raw.setdefault("storage", {})["database_path"] = paths.database_file
    settings = Settings.model_validate(_merge_env(raw, environ))
    settings.enforce_offline_policy()
    return settings


@lru_cache
def get_settings() -> Settings:
    try:
        return load_settings()
    except (ValidationError, OfflinePolicyViolation) as exc:
        raise RuntimeError(f"Invalid Einheri configuration: {exc}") from exc
