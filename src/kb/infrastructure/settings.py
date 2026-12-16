"""Runtime configuration from environment variables (12-factor). Secrets come only from the environment."""

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", frozen=True)

    database_url: str = Field(description="postgresql://user:password@host:5432/db")
    # Role for application transactions (migration 0010 creates kb_app): row level security then applies even
    # when DATABASE_URL's user is a superuser. Required for MULTI_TENANT; recommended everywhere.
    database_role: str = ""
    port: int = 8000
    log_level: str = "INFO"

    sources_file: Path = Path("sources.yaml")
    # Filesystem sources resolve their `path` under this directory and may not leave it.
    ingest_root: Path = Path()
    ontology_dir: Path = Path("ontology")
    migrations_dir: Path = Path("migrations")

    # Embeddings: "hash" is a deterministic local model for development and CI (lexical similarity only);
    # "openai" is any OpenAI-compatible /v1/embeddings endpoint: OpenAI (production default in compose.yaml,
    # e.g. text-embedding-3-small, 1536 dimensions), Azure OpenAI, Ollama, vLLM, TEI.
    embedding_provider: Literal["hash", "openai"] = "hash"
    embedding_space: str = "hash-256"
    embedding_model: str = "hash"
    embedding_dimensions: int = Field(default=256, ge=1, le=4000)
    embedding_base_url: str = "http://localhost:11434/v1"
    embedding_api_key: SecretStr = SecretStr("")
    # OpenAI text-embedding-3-*: request vectors of embedding_dimensions (shorter vectors, smaller index).
    embedding_send_dimensions: bool = False
    embedding_batch_size: int = Field(default=128, ge=1, le=2048)

    # Confluence sources (Cloud): account e-mail and API token. SharePoint sources: Entra app (client
    # credentials) with read access to the sites.
    confluence_user: str = ""
    confluence_token: SecretStr = SecretStr("")
    sharepoint_tenant_id: str = ""
    sharepoint_client_id: str = ""
    sharepoint_client_secret: SecretStr = SecretStr("")
    # Webhooks (sources with `webhook: true`): shared secret of the sending system (GitHub/GitLab/Confluence).
    webhook_secret: SecretStr = SecretStr("")
    # OCR of scanned PDFs (no text layer) through a docling-serve instance; empty = scans stay empty.
    ocr_url: str = ""
    ocr_convert_path: str = "/v1/convert/file"

    # Git sources: token for private repositories over https (basic auth), e.g. a fine-grained read-only
    # GitHub token (username x-access-token) or a GitLab deploy token (username oauth2 or the token name).
    git_username: str = "x-access-token"
    git_token: SecretStr = SecretStr("")

    # Language model for extraction and answers: "claude" (Anthropic API, credentials from the standard
    # ANTHROPIC_* variables), "recorded" (eval/recordings, deterministic, for CI) or "none" (search only).
    llm_provider: Literal["claude", "recorded", "none"] = "none"
    llm_extraction_model: str = "claude-haiku-5-5"
    llm_answer_model: str = "claude-opus-5-5"
    # Writes chunk contexts for sources with `contextualize: true` (LLM_PROVIDER=claude; else the title).
    llm_context_model: str = "claude-haiku-5-5"
    # Grades answers in `kb eval --answers` (LLM_PROVIDER=claude).
    llm_judge_model: str = "claude-opus-5-5"
    llm_recordings_dir: Path = Path("eval/recordings")

    # Reranking of the top hybrid-search candidates: "none", "claude" (listwise, RERANK_MODEL is a Claude
    # model) or "http" (rerank API: RERANK_STYLE cohere for Cohere / Voyage AI / Jina, tei for Text Embeddings
    # Inference). Compare with `kb eval`: it reports recall/MRR with and without the reranker.
    rerank_provider: Literal["none", "claude", "http"] = "none"
    rerank_model: str = "claude-haiku-5-5"
    rerank_style: Literal["cohere", "tei"] = "cohere"
    rerank_base_url: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_candidates: int = Field(default=30, ge=1, le=200)

    # Entity resolution: the worker proposes merge candidates every ENTITY_RESOLUTION_MINUTES (empty = never);
    # pairs at or above ENTITY_AUTO_MERGE_ABOVE are merged without a curator (empty = never, the default).
    entity_resolution_minutes: int | None = Field(default=60, ge=1)
    entity_name_similarity: float = Field(default=0.6, gt=0, le=1)
    entity_vector_similarity: float = Field(default=0.92, gt=0, le=1)
    entity_auto_merge_above: float | None = Field(default=None, gt=0, le=1)

    # Communities for global questions: detected and summarized by the worker every COMMUNITY_MINUTES
    # (empty = never); summaries by LLM_CONTEXT_MODEL with LLM_PROVIDER=claude, else the fact list.
    community_minutes: int | None = Field(default=60, ge=1)
    community_min_size: int = Field(default=3, ge=2)

    # API limits per caller (requests per minute; 0 = unlimited): read = search and graph, answer = /api/answer
    # (model tokens), write = admin and curation. Shared by all instances (PostgreSQL).
    rate_limit_read_per_minute: int = Field(default=120, ge=0)
    rate_limit_answer_per_minute: int = Field(default=20, ge=0)
    rate_limit_write_per_minute: int = Field(default=60, ge=0)
    # Audit trail of API requests: the query text is kept only when enabled (it may contain personal data);
    # the worker deletes events older than AUDIT_RETENTION_DAYS.
    audit_store_queries: bool = False
    audit_retention_days: int = Field(default=90, ge=1)

    # OpenTelemetry: traces and metrics over OTLP/HTTP to this endpoint (empty = not exported).
    otel_exporter_otlp_endpoint: str = ""
    otel_service_name: str = "knowledge-base"

    # Authentication: JWT bearer tokens from an OIDC issuer (JWKS). Groups claim drives document ACLs.
    auth_issuer: str = ""
    auth_audience: str = ""
    auth_jwks_url: str = ""
    auth_groups_claim: str = "groups"
    # Multi-tenancy: the tenant comes from this token claim (MULTI_TENANT=true: a token without it is
    # rejected); single-tenant deployments run everything as tenant "default".
    multi_tenant: bool = False
    auth_tenant_claim: str = "tenant"
    # Local development only: accept unsigned requests as this subject with all scopes. Refused when an
    # issuer is configured.
    auth_dev_subject: str = ""

    worker_poll_seconds: float = Field(default=2.0, gt=0)


class LoggingSettings(BaseSettings):
    """Read by every command, including those that need no database (LOG_LEVEL, LOG_FORMAT text | json)."""

    model_config = SettingsConfigDict(env_file=None, extra="ignore", frozen=True)

    log_level: str = "INFO"
    log_format: Literal["text", "json"] = "text"
