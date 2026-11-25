from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment."""

    model_config = SettingsConfigDict(
        env_file=(".env", "deploy/.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # GigaChat
    gigachat_credentials: str = Field(default="", alias="GIGACHAT_CREDENTIALS")
    gigachat_scope: str = Field(default="GIGACHAT_API_PERS", alias="GIGACHAT_SCOPE")
    gigachat_base_url: str = Field(default="https://api.giga.chat/v1", alias="GIGACHAT_BASE_URL")
    gigachat_auth_url: str = Field(
        default="https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
        alias="GIGACHAT_AUTH_URL",
    )
    gigachat_ca_bundle: str = Field(default="", alias="GIGACHAT_CA_BUNDLE")
    gigachat_model_ultra: str = Field(default="GigaChat-3-Ultra", alias="GIGACHAT_MODEL_ULTRA")
    gigachat_model_max: str = Field(default="GigaChat-2-Max", alias="GIGACHAT_MODEL_MAX")
    gigachat_model_pro: str = Field(default="GigaChat-2-Pro", alias="GIGACHAT_MODEL_PRO")
    gigachat_model_lite: str = Field(default="GigaChat-2", alias="GIGACHAT_MODEL_LITE")
    gigachat_embedding_model: str = Field(
        default="GigaEmbeddings-3B-2025-09", alias="GIGACHAT_EMBEDDING_MODEL"
    )
    gigachat_embedding_dim: int = Field(default=2048, alias="GIGACHAT_EMBEDDING_DIM")
    embedding_provider: str = Field(default="local", alias="EMBEDDING_PROVIDER")
    embedding_cache_dir: str = Field(default="", alias="EMBEDDING_CACHE_DIR")
    embedding_threads: int = Field(default=0, alias="EMBEDDING_THREADS")

    # Cloud.ru Foundation Models embeddings (OpenAI-compatible /v1/embeddings)
    cloudru_api_key: str = Field(default="", alias="CLOUDRU_API_KEY")
    cloudru_base_url: str = Field(
        default="https://foundation-models.api.cloud.ru/v1", alias="CLOUDRU_BASE_URL"
    )
    cloudru_embedding_model: str = Field(
        default="BAAI/bge-m3", alias="CLOUDRU_EMBEDDING_MODEL"
    )
    cloudru_embedding_dim: int = Field(default=1024, alias="CLOUDRU_EMBEDDING_DIM")
    cloudru_batch_size: int = Field(default=16, alias="CLOUDRU_BATCH_SIZE")
    cloudru_timeout_sec: int = Field(default=60, alias="CLOUDRU_TIMEOUT_SEC")
    cloudru_max_retries: int = Field(default=3, alias="CLOUDRU_MAX_RETRIES")

    # Reranker (Cloud.ru /score, BAAI/bge-reranker-v2-m3)
    rerank_enabled: bool = Field(default=False, alias="RERANK_ENABLED")
    cloudru_rerank_url: str = Field(
        default="https://foundation-models.api.cloud.ru/score", alias="CLOUDRU_RERANK_URL"
    )
    cloudru_rerank_model: str = Field(
        default="BAAI/bge-reranker-v2-m3", alias="CLOUDRU_RERANK_MODEL"
    )
    cloudru_rerank_timeout_sec: int = Field(default=60, alias="CLOUDRU_RERANK_TIMEOUT_SEC")
    rerank_top_n: int = Field(default=20, alias="RERANK_TOP_N")

    # Yandex AI Studio fallback
    yc_folder_id: str = Field(default="", alias="YC_FOLDER_ID")
    yc_api_key: str = Field(default="", alias="YC_API_KEY")
    yc_model: str = Field(default="deepseek-v4.1-flash/latest", alias="YC_MODEL")
    yc_base_url: str = Field(default="https://ai.api.cloud.yandex.net/v1", alias="YC_BASE_URL")

    # Direct DeepSeek fallback
    deepseek_api_key: str = Field(default="", alias="DEEPSEEK_API_KEY")
    deepseek_base_url: str = Field(default="https://api.deepseek.com", alias="DEEPSEEK_BASE_URL")
    deepseek_model: str = Field(default="deepseek-flash", alias="DEEPSEEK_MODEL")

    # S3 / Object Storage
    s3_endpoint: str = Field(default="https://storage.yandexcloud.net", alias="S3_ENDPOINT")
    s3_bucket: str = Field(default="", alias="S3_BUCKET")
    s3_access_key: str = Field(default="", alias="S3_ACCESS_KEY")
    s3_secret_key: str = Field(default="", alias="S3_SECRET_KEY")
    s3_region: str = Field(default="ru-central1", alias="S3_REGION")
    s3_prefix: str = Field(default="gost/", alias="S3_PREFIX")

    # Telegram
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    telegram_user_ids: str = Field(default="", alias="TELEGRAM_USER_IDS")
    telegram_admin_ids: str = Field(default="", alias="TELEGRAM_ADMIN_IDS")

    # Infra
    postgres_dsn: str = Field(
        default="postgresql://gostrag:gostrag@postgres:5432/gostrag", alias="POSTGRES_DSN"
    )
    redis_url: str = Field(default="redis://redis:6379/0", alias="REDIS_URL")
    qdrant_url: str = Field(default="http://qdrant:6333", alias="QDRANT_URL")
    qdrant_collection: str = Field(default="gost_chunks", alias="QDRANT_COLLECTION")

    # Web UI (cookie sessions, invite-only)
    web_enabled: bool = Field(default=True, alias="WEB_ENABLED")
    web_domain: str = Field(default="", alias="WEB_DOMAIN")
    web_cookie_secure: bool = Field(default=True, alias="WEB_COOKIE_SECURE")
    web_session_ttl_days: int = Field(default=7, alias="WEB_SESSION_TTL_DAYS")
    web_session_idle_hours: int = Field(default=24, alias="WEB_SESSION_IDLE_HOURS")
    web_automigrate: bool = Field(default=True, alias="WEB_AUTOMIGRATE")
    web_max_concurrent_asks: int = Field(default=4, alias="WEB_MAX_CONCURRENT_ASKS")
    web_login_ip_limit: int = Field(default=10, alias="WEB_LOGIN_IP_LIMIT")
    web_login_email_limit: int = Field(default=5, alias="WEB_LOGIN_EMAIL_LIMIT")
    web_login_window_min: int = Field(default=15, alias="WEB_LOGIN_WINDOW_MIN")
    web_invite_ttl_days: int = Field(default=7, alias="WEB_INVITE_TTL_DAYS")
    web_password_min_len: int = Field(default=12, alias="WEB_PASSWORD_MIN_LEN")

    # Limits
    daily_questions_per_user: int = Field(default=50, alias="DAILY_QUESTIONS_PER_USER")
    hourly_questions_per_user: int = Field(default=10, alias="HOURLY_QUESTIONS_PER_USER")
    daily_tokens_global: int = Field(default=2_000_000, alias="DAILY_TOKENS_GLOBAL")
    max_top_k: int = Field(default=10, alias="MAX_TOP_K")
    answer_max_tokens: int = Field(
        default=3200, alias="ANSWER_MAX_TOKENS", ge=512, le=8192
    )
    answer_repair_max_tokens: int = Field(
        default=2000, alias="ANSWER_REPAIR_MAX_TOKENS", ge=512, le=8192
    )
    adaptive_retrieval_enabled: bool = Field(
        default=True, alias="ADAPTIVE_RETRIEVAL_ENABLED"
    )
    request_timeout_sec: int = Field(default=90, alias="REQUEST_TIMEOUT_SEC")
    queue_max_depth: int = Field(default=5, alias="QUEUE_MAX_DEPTH")

    # App
    app_version: str = Field(default="3.4.1", alias="APP_VERSION")
    ask_api_url: str = Field(default="", alias="ASK_API_URL")
    corpus_version: str = Field(default="2026.11.13-r2", alias="CORPUS_VERSION")
    data_source_dir: str = Field(default="/data/source", alias="DATA_SOURCE_DIR")
    data_corpus_dir: str = Field(default="/data/corpus", alias="DATA_CORPUS_DIR")
    reports_dir: str = Field(default="/app/reports", alias="REPORTS_DIR")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    @property
    def allowed_user_ids(self) -> set[int]:
        return {int(x) for x in self.telegram_user_ids.replace(" ", "").split(",") if x}

    @property
    def admin_user_ids(self) -> set[int]:
        return {int(x) for x in self.telegram_admin_ids.replace(" ", "").split(",") if x}


@lru_cache
def get_settings() -> Settings:
    return Settings()
