from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Secrets whose defaults (below) and .env.example placeholders are public in this repo.
_SECRETS = ("API_KEY", "JWT_SECRET_KEY", "ENCRYPTION_MASTER_KEY")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    API_KEY: str = "whipstitch-dev-key-12345"
    TENANT_DEFAULT_ID: str = "trifid_media"

    # Comma-separated list of allowed browser origins for the API. Empty = same-origin
    # only (the monolith deploy where FastAPI serves the built frontend). Set this when
    # the frontend is hosted on a different domain (e.g. Cloudflare Pages).
    CORS_ORIGINS: str = ""

    # Read by uvicorn too: which proxies may set the client IP via X-Forwarded-For. Set it
    # only where the proxy overwrites that header (Caddy does; Render passes the client's
    # through). Sign-in throttling uses the client IP only when this is set.
    FORWARDED_ALLOW_IPS: str = ""

    # Database
    POSTGRES_HOST: str = "localhost"
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str = "whipstitch_db"
    POSTGRES_USER: str = "whipstitch_user"
    POSTGRES_PASSWORD: str = "whipstitch_password"
    DATABASE_URL: str = (
        "postgresql+asyncpg://whipstitch_user:whipstitch_password@localhost:5432/whipstitch_db"
    )

    # Redis
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_URL: str = "redis://localhost:6379/0"

    # Temporal
    TEMPORAL_HOST: str = "localhost:7233"
    TEMPORAL_NAMESPACE: str = "default"
    TEMPORAL_TASK_QUEUE: str = "whipstitch-inbound-queue"

    # External APIs
    GROQ_API_KEY: str = "mock-groq-key"
    GEMINI_API_KEY: str = "mock-gemini-key"
    OPENAI_API_KEY: str = "mock-openai-key"
    ANTHROPIC_API_KEY: str = "mock-anthropic-key"
    SERPER_API_KEY: str = "mock-serper-key"
    HUBSPOT_SANDBOX_API_KEY: str = "mock-hubspot-key"
    APOLLO_API_KEY: str = "mock-apollo-key"
    MOCK_APOLLO: bool = True

    # Security & BYOK Encryption Key (32 url-safe base64-encoded bytes)
    ENCRYPTION_MASTER_KEY: str = "4ZtQzL5tL8zG7D9fR1sX2wV3yU4bN5mA6cE7gH8jK9I="

    # Alerting
    SLACK_WEBHOOK_URL: str = "https://hooks.slack.com/services/mock/webhook/test"

    # Authentication & JWT
    JWT_SECRET_KEY: str = "whipstitch-jwt-secret-key-development-2026-very-secure"
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

    @model_validator(mode="after")
    def _refuse_public_secrets_in_production(self):
        """A forgotten secret must stop the boot, not silently fall back to a value on GitHub:
        the default JWT key lets anyone forge a session, the default API key opens the default
        tenant. deploy.sh then rolls back instead of shipping an open API."""
        if self.ENVIRONMENT != "production":
            return self
        public = [
            name for name in _SECRETS
            if getattr(self, name) == type(self).model_fields[name].default
            or getattr(self, name).startswith("change-me")
        ]
        if public:
            raise ValueError(
                f"ENVIRONMENT=production but {', '.join(public)} still use the values committed "
                "to the repo; set real secrets"
            )
        return self


settings = Settings()

