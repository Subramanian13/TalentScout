"""Application settings (environment prefix TALENTSCOUT_). Secrets never appear in repr/logs."""
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[3]


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TALENTSCOUT_", env_file=ROOT / ".env", extra="ignore")
    database_url: str = f"sqlite:///{ROOT}/outputs/talentscout.db"
    # Prototype authentication: JSON object {"<opaque bearer token>": "<recruiter identity>"}.
    recruiter_tokens: dict[str, str] = Field(default_factory=dict, repr=False)
    profiles_path: Path = ROOT / "data/profiles.json"
    # Executor
    executor_enabled: bool = True
    worker_count: int = Field(default=2, ge=1, le=16)
    max_pending_jobs: int = Field(default=16, ge=1, le=10_000)
    job_lease_seconds: float = Field(default=30.0, gt=0)
    job_max_attempts: int = Field(default=3, ge=1, le=10)
    poll_interval_seconds: float = Field(default=0.5, gt=0)
    sweep_interval_seconds: float = Field(default=2.0, gt=0)
    default_deadline_seconds: float = Field(default=300.0, gt=0, le=1800)
    max_live_model_executions: int = Field(default=2, ge=1)  # global live-model concurrency gate
    # Sessions / requests
    session_ttl_hours: float = Field(default=168.0, gt=0)
    max_request_bytes: int = Field(default=65_536, gt=0)
    idempotency_ttl_hours: float = 48.0
    # Approved-shortlist save retry (durable reconciliation)
    save_max_attempts: int = 5
    save_retry_base_seconds: float = 2.0
    mcp_timeout_seconds: float = 20.0
    # Long-lived resources (see docs/resources.md)
    reuse_resources: bool = True            # False reproduces the Slice 5 per-job lifecycle
    resource_start_timeout_seconds: float = Field(default=90.0, gt=0)
    resource_init_backoff_cap_seconds: float = Field(default=30.0, gt=0)
    max_model_requests: int = Field(default=4, ge=1, le=64)   # process-wide concurrent model calls
    http_pool_max_connections: int = Field(default=8, ge=1, le=100)
    shutdown_grace_seconds: float = Field(default=20.0, ge=0)
    # Fair scheduling / admission
    max_active_jobs_per_recruiter: int = Field(default=0, ge=0)   # 0 = unlimited (fairness still applies)
    max_pending_jobs_per_recruiter: int = Field(default=0, ge=0)  # 0 = unlimited
    # Retention / maintenance (see docs/retention.md)
    retain_finished_jobs_days: float = Field(default=14.0, ge=0)
    retain_superseded_checkpoints_days: float = Field(default=7.0, ge=0)
    retain_transient_traces_days: float = Field(default=30.0, ge=0)
    retain_assessment_cache_days: float = Field(default=30.0, ge=0)
    maintenance_interval_seconds: float = Field(default=0.0, ge=0)  # 0 = never automatic
    # Assessment engine: "v2" = current generic evidence assessment (semantic when a live model is configured,
    # explicit deterministic mode otherwise); "v1" = frozen historical baseline kept for reproducibility.
    assessment_engine: str = Field(default="v2", pattern="^(v1|v2)$")
    # V2.3 bounded qualification verification (semantic mode only; limit: VerificationConfig.max_candidates per execution).
    qualification_verification: bool = True
    # Agent backend: "real" = LangGraph agent + MCP search; fault-injection hook for demos/tests only.
    debug_step_delay_seconds: float = Field(default=0.0, ge=0)
    # Agent-side runtime caches (content-addressed). Overridable so benchmarks can run with cold caches.
    assessment_cache_dir: Path = ROOT / "outputs/agent_assessment_cache"
    embedding_cache_dir: Path = ROOT / "outputs/embedding_cache"
    agent_encoder: str = "minilm"  # "minilm" | "lexical-test" (no semantic embeddings; tests only)
