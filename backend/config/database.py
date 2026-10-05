"""PostgreSQL connection configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class DatabaseConfig(BaseSettings):
    """Database connection pool settings."""

    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_", env_file=".env", case_sensitive=False, extra="ignore"
    )

    host: str = Field(default="localhost", description="Database host")
    port: int = Field(default=5432, description="Database port")
    user: str = Field(default="postgres", description="Database user")
    password: SecretStr = Field(default=SecretStr("postgres"), description="Database password")
    database: str = Field(default="postgres", description="Database name")
    pool_size: int = Field(default=5, description="Connection pool size (per worker process)")
    max_overflow: int = Field(default=5, description="Maximum overflow connections (per worker process)")

    @property
    def async_url(self) -> str:
        """Build the SQLAlchemy asyncpg connection URL."""
        secret = self.password.get_secret_value()
        return f"postgresql+asyncpg://{self.user}:{secret}@{self.host}:{self.port}/{self.database}"
