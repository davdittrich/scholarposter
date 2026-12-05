"""Configuration loading and validation for scholarposter."""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Literal, Optional
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator


class ConfigError(Exception):
    """Configuration validation error (non-recoverable)."""


class MastodonConfig(BaseModel):
    instance: str
    credentials_file: str


class FilterConfig(BaseModel):
    skip_hashtags: list[str] = []
    skip_content_types: list[str] = []
    require_hashtags: list[str] = []


class MediaConfig(BaseModel):
    enabled: bool = True
    max_image_size_kb: int = 950


class HashtagRule(BaseModel):
    """Rule: prepend add_hashtag to a post if any of if_any_hashtag are present."""
    add_hashtag: str
    if_any_hashtag: list[str] = []


class PlatformConfig(BaseModel):
    enabled: bool = True
    filters: FilterConfig = FilterConfig()
    media: MediaConfig = MediaConfig()
    include_source_link: bool = True
    hashtag_rules: list[HashtagRule] = []


SummarizerBackend = Literal["lemonade", "ollama", "agy", "extractive"]

_OLD_SUMMARIZATION_KEYS_MESSAGE = (
    "[enrichment.summarization]: 'backend' is now 'backends' (a list, for example "
    '["lemonade", "ollama", "agy", "extractive"]) and the \'gemini\' table is now \'agy\''
)


class AgySummarizationConfig(BaseModel):
    model: str = ""  # empty = CLI default; e.g. "gemini-4-hydrogen-low"
    timeout_seconds: int = 90  # per call; cloud calls take 25 to 50 s


class LemonadeSummarizationConfig(BaseModel):
    model: str = "LFM3-1.7B-GGUF"  # empty = auto-detect/auto-load best downloaded model
    host: str = "http://127.0.0.1:13305"
    timeout_seconds: int = 60  # inference timeout
    ctx_size: int = 32768  # context window for model loading (tokens)
    load_timeout_seconds: int = 180  # max time for model load (includes possible download)
    think_off: bool = True  # send enable_thinking:false; verified on LFM3 only, set false for a model that rejects it
    preferred_models: list[str] = [
        # Tier 1: Best quality/size for CPU (3-4B, instruction-tuned)
        "Phi-4-mini-instruct-GGUF",         # 3.8B — beats 6-9B on accuracy benchmarks
        "Qwen3-4B-Instruct-2507-GGUF",      # 4B — #1 in fine-tuned benchmarks
        # Tier 2: Higher quality if GPU available (8B)
        "Qwen3-8B-GGUF",                    # 8B — strongest instruction-following
        "DeepSeek-Qwen3-8B-GGUF",           # 8B — DeepSeek distillation quality
        # Tier 3: Lightweight fallbacks
        "Llama-3.2-3B-Instruct-GGUF",       # 3B — 128K context, good instruction following
        "Gemma-3-4b-it-GGUF",               # 4B — solid all-rounder
        # Tier 4: Ultra-light (minimal hardware)
        "Qwen3-1.7B-GGUF",                  # 1.7B — rivals 7B vintage models
        "Llama-3.2-1B-Instruct-GGUF",       # 1B — last resort, still usable
    ]


class OllamaSummarizationConfig(BaseModel):
    model: str = "hf.co/LiquidAI/LFM3-1.7B-GGUF:Q4_K_M"
    host: str = "http://localhost:11434"
    timeout_seconds: int = 30
    num_ctx: int = 32768  # context window sent as options.num_ctx (tokens)
    think_off: bool = True  # send think:false; verified on LFM3 only, set false for non-reasoning models


class ExtractiveSummarizationConfig(BaseModel):
    max_sentences: int = 5


class SummarizationConfig(BaseModel):
    enabled: bool = True
    backends: list[SummarizerBackend] = ["lemonade", "ollama", "agy", "extractive"]
    max_chars: int = 150
    prompt: str = (
        "Summarize the key finding of this academic paper/article "
        "in one sentence (~150 characters) for a social media link card. "
        "Be precise and specific."
    )
    lemonade: LemonadeSummarizationConfig = LemonadeSummarizationConfig()
    ollama: OllamaSummarizationConfig = OllamaSummarizationConfig()
    agy: AgySummarizationConfig = AgySummarizationConfig()
    extractive: ExtractiveSummarizationConfig = ExtractiveSummarizationConfig()

    @model_validator(mode="before")
    @classmethod
    def _reject_old_keys(cls, data: Any) -> Any:
        # A silent rename would give old `backend = "extractive"` users the default chain, which reaches cloud agy.
        if isinstance(data, dict) and ("backend" in data or "gemini" in data):
            raise ConfigError(_OLD_SUMMARIZATION_KEYS_MESSAGE)
        return data

    @field_validator("backends")
    @classmethod
    def _no_duplicate_backends(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError(f"duplicate entries in backends: {v}")
        return v


class CrossrefConfig(BaseModel):
    enabled: bool = True
    etiquette_email: str = ""
    cache_ttl_days: int = 7
    timeout_seconds: int = 5


class UrlUnshortenConfig(BaseModel):
    enabled: bool = True
    timeout_seconds: int = 10
    max_redirects: int = 5


class ProgressiveEnrichmentConfig(BaseModel):
    """Stage 2.5 pre-check: skip PDF download when Crossref abstract is sufficient."""
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True


class ThumbnailFallbackConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = True
    width: int = 1200
    height: int = 627
    background_color: str = "#0A66C2"
    text_color: str = "#ffffff"


class EnrichmentConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    crossref: CrossrefConfig = CrossrefConfig()
    summarization: SummarizationConfig = SummarizationConfig()
    url_unshorten: UrlUnshortenConfig = UrlUnshortenConfig()
    progressive: ProgressiveEnrichmentConfig = ProgressiveEnrichmentConfig()
    thumbnail_fallback: ThumbnailFallbackConfig = ThumbnailFallbackConfig()


class NotificationBackendConfig(BaseModel):
    model_config = {"extra": "allow"}

    type: str
    topic: Optional[str] = None
    server: Optional[str] = None
    # signal-cli fields
    api_url: Optional[str] = None
    phone_number: Optional[str] = None
    recipients: list[str] = []
    # email fields
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    from_addr: Optional[str] = None
    to_addr: Optional[str] = None


class NotificationsConfig(BaseModel):
    backends: list[NotificationBackendConfig] = []


class LoggingConfig(BaseModel):
    level: str = "INFO"
    file: str = "scholarposter.log"
    rotation: str = "10 MB"
    retention: str = "30 days"


class StateConfig(BaseModel):
    state_file: str = "state.json"
    cache_file: str = "cache.json"
    lock_file: str = "scholarposter.lock"
    bibliography_file: str = "bibliography.json"


class AuditConfig(BaseModel):
    """Audit log configuration (FR-90). file is resolved by load_config()."""
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    file: str = "audit.jsonl"
    # Enforced by StateManager (audit rotation and retention)
    rotation_max_mb: int = 50
    retention_days: int = 365

    _resolved_file: Optional[Path] = PrivateAttr(default=None)

    @property
    def resolved_file(self) -> Optional[Path]:
        """Absolute path to the audit log file (set by load_config())."""
        return self._resolved_file


class DiscoveryRankingConfig(BaseModel):
    """Composite score weights for citation graph ranking."""
    model_config = ConfigDict(extra="ignore")

    oa_weight: float = 1.2
    recency_half_life_years: float = Field(2.0, gt=0)


class DiscoveryConfig(BaseModel):
    """Citation graph discovery configuration (US-014)."""
    model_config = ConfigDict(extra="ignore")

    modes: list[str] = ["cited-by", "cites"]
    limit: int = Field(20, ge=1, le=100)  # OpenAlex per_page max is 100
    digest_email: Optional[str] = None
    digest_auto: bool = False
    cache_ttl_hours: int = 24
    ranking: DiscoveryRankingConfig = DiscoveryRankingConfig()

    @field_validator("limit", mode="before")
    @classmethod
    def _clamp_limit(cls, v: Any) -> Any:
        # Old configs may hold limit > 100; load them instead of failing.
        if isinstance(v, int) and not isinstance(v, bool) and v > 100:
            logger.warning(f"Config: discovery.limit = {v} is above 100 (OpenAlex page size); using 100")
            return 100
        return v

    @model_validator(mode="after")
    def _validate_digest_email(self) -> "DiscoveryConfig":
        if self.digest_email is not None and ("\r" in self.digest_email or "\n" in self.digest_email):
            raise ConfigError(
                f"discovery.digest_email contains newline characters (SMTP injection risk): "
                f"{self.digest_email!r}"
            )
        return self


class ScholarposterConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mastodon: MastodonConfig
    platforms: dict[str, PlatformConfig] = {}
    enrichment: EnrichmentConfig = EnrichmentConfig()
    notifications: NotificationsConfig = NotificationsConfig()
    logging: LoggingConfig = LoggingConfig()
    state: StateConfig = StateConfig()
    audit: AuditConfig = AuditConfig()
    discovery: DiscoveryConfig = DiscoveryConfig()


def load_config(path: Path) -> ScholarposterConfig:
    """Load and validate configuration from a TOML file.

    Post-processing: resolves audit.file relative to the config parent directory.
    """
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    cfg = ScholarposterConfig.model_validate(data)

    # Only the Bluesky path reads these keys (scholarposter/cli.py); elsewhere they do nothing.
    for name, plat in cfg.platforms.items():
        if name != "bluesky":
            for key in sorted(plat.model_fields_set & {"include_source_link", "hashtag_rules"}):
                logger.warning(f"Config: [platforms.{name}] {key} has no effect (Bluesky only)")

    # Resolve audit.file relative to config parent directory
    audit_file = Path(cfg.audit.file)
    if audit_file.is_absolute():
        cfg.audit._resolved_file = audit_file
    else:
        cfg.audit._resolved_file = path.parent.resolve() / audit_file

    return cfg
