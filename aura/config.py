"""Centralized, environment-based configuration for Aura Assistant.

Every tunable value lives here so that the rest of the code never reads
``os.environ`` directly. Secrets (API keys, SMTP passwords, admin token) are
only ever read from the environment and are never sent to the browser.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None else value.strip()


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:  # pragma: no cover - configuration error
        raise ValueError(f"Environment variable {name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:  # pragma: no cover - configuration error
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: str = "") -> list[str]:
    raw = _env_str(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


def _path(name: str, default: str) -> Path:
    value = Path(_env_str(name, default))
    return value if value.is_absolute() else PROJECT_ROOT / value


@dataclass
class Settings:
    # --- Store identity -------------------------------------------------
    store_name: str = "Aura Accessories"
    assistant_name: str = "Aura Assistant"
    demo_data: bool = True  # The bundled catalog and policies are fictional.

    # --- LLM provider ---------------------------------------------------
    llm_provider: str = "groq"  # "groq" or "none" (deterministic offline mode only)
    groq_api_key: str = ""
    llm_model: str = "openai/gpt-oss-120b"
    llm_fallback_models: list[str] = field(default_factory=lambda: ["openai/gpt-oss-20b"])
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 20.0
    llm_max_tokens: int = 700
    agent_max_steps: int = 6
    max_history_messages: int = 16
    daily_token_budget: int = 300_000  # 0 disables the budget

    # --- Data -----------------------------------------------------------
    catalog_path: Path = PROJECT_ROOT / "data/catalog/products.csv"
    knowledge_dir: Path = PROJECT_ROOT / "data/knowledge"
    chroma_dir: Path = PROJECT_ROOT / "chroma_db"
    retriever_backend: str = "auto"  # "auto", "chroma" or "keyword"
    retrieval_top_k: int = 4
    retrieval_min_score: float = 0.30  # cosine similarity threshold for Chroma
    chunk_size: int = 700
    chunk_overlap: int = 80

    # --- Sessions and memory -------------------------------------------
    memory_backend: str = "sqlite"  # "sqlite" or "memory"
    memory_db_path: Path = PROJECT_ROOT / "chat_memory.db"
    session_ttl_minutes: int = 60

    # --- Abuse prevention and cost control -----------------------------
    max_input_chars: int = 800
    rate_limit_session_per_minute: int = 10
    rate_limit_ip_per_minute: int = 30
    request_timeout_seconds: float = 45.0
    max_upload_bytes: int = 2_000_000
    trust_proxy_headers: bool = False

    # --- Web --------------------------------------------------------------
    allowed_origins: list[str] = field(default_factory=list)
    admin_token: str = ""
    log_conversations: bool = False

    # --- Human hand-off -------------------------------------------------
    handoff_mode: str = "demo"  # "demo", "smtp" or "disabled"
    support_email: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    handoff_limit_per_hour: int = 3

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider == "groq" and bool(self.groq_api_key)

    @property
    def admin_enabled(self) -> bool:
        return len(self.admin_token) >= 16

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            store_name=_env_str("STORE_NAME", cls.store_name),
            assistant_name=_env_str("ASSISTANT_NAME", cls.assistant_name),
            demo_data=_env_bool("DEMO_DATA", True),
            llm_provider=_env_str("LLM_PROVIDER", "groq").lower(),
            groq_api_key=_env_str("GROQ_API_KEY"),
            llm_model=_env_str("LLM_MODEL", cls.llm_model),
            llm_fallback_models=_env_list("LLM_FALLBACK_MODELS", "openai/gpt-oss-20b"),
            llm_temperature=_env_float("LLM_TEMPERATURE", 0.0),
            llm_timeout_seconds=_env_float("LLM_TIMEOUT_SECONDS", 20.0),
            llm_max_tokens=_env_int("LLM_MAX_TOKENS", 700),
            agent_max_steps=_env_int("AGENT_MAX_STEPS", 6),
            max_history_messages=_env_int("MAX_HISTORY_MESSAGES", 16),
            daily_token_budget=_env_int("DAILY_TOKEN_BUDGET", 300_000),
            catalog_path=_path("CATALOG_PATH", "data/catalog/products.csv"),
            knowledge_dir=_path("KNOWLEDGE_DIR", "data/knowledge"),
            chroma_dir=_path("CHROMA_DIR", "chroma_db"),
            retriever_backend=_env_str("RETRIEVER_BACKEND", "auto").lower(),
            retrieval_top_k=_env_int("RETRIEVAL_TOP_K", 4),
            retrieval_min_score=_env_float("RETRIEVAL_MIN_SCORE", 0.30),
            chunk_size=_env_int("CHUNK_SIZE", 700),
            chunk_overlap=_env_int("CHUNK_OVERLAP", 80),
            memory_backend=_env_str("MEMORY_BACKEND", "sqlite").lower(),
            memory_db_path=_path("MEMORY_DB_PATH", "chat_memory.db"),
            session_ttl_minutes=_env_int("SESSION_TTL_MINUTES", 60),
            max_input_chars=_env_int("MAX_INPUT_CHARS", 800),
            rate_limit_session_per_minute=_env_int("RATE_LIMIT_SESSION_PER_MINUTE", 10),
            rate_limit_ip_per_minute=_env_int("RATE_LIMIT_IP_PER_MINUTE", 30),
            request_timeout_seconds=_env_float("REQUEST_TIMEOUT_SECONDS", 45.0),
            max_upload_bytes=_env_int("MAX_UPLOAD_BYTES", 2_000_000),
            trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
            allowed_origins=_env_list("ALLOWED_ORIGINS"),
            admin_token=_env_str("ADMIN_TOKEN"),
            log_conversations=_env_bool("LOG_CONVERSATIONS", False),
            handoff_mode=_env_str("HANDOFF_MODE", "demo").lower(),
            support_email=_env_str("SUPPORT_EMAIL"),
            smtp_host=_env_str("SMTP_HOST"),
            smtp_port=_env_int("SMTP_PORT", 587),
            smtp_username=_env_str("SMTP_USERNAME"),
            smtp_password=_env_str("SMTP_PASSWORD"),
            smtp_from=_env_str("SMTP_FROM"),
            smtp_starttls=_env_bool("SMTP_STARTTLS", True),
            handoff_limit_per_hour=_env_int("HANDOFF_LIMIT_PER_HOUR", 3),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()
