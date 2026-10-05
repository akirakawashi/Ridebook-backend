"""S3-compatible object storage configuration."""

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class S3StorageConfig(BaseSettings):
    """Connection settings for the MinIO/S3 endpoint that holds uploaded media."""

    model_config = SettingsConfigDict(env_prefix="S3_", env_file=".env", case_sensitive=False, extra="ignore")

    endpoint: str = Field(
        default="localhost:9000", description="S3-compatible endpoint (host:port, no scheme)"
    )
    access_key: str = Field(default="minioadmin", description="S3 access key")
    secret_key: SecretStr = Field(default=SecretStr("minioadmin"), description="S3 secret key")
    secure: bool = Field(default=False, description="Talk to the endpoint over HTTPS")
    bucket: str = Field(default="ridebook-media", description="Bucket holding uploaded photos and documents")
