"""Environment configuration. No key is required or read for offline work."""

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=None)
    java_base_url: str = "http://127.0.0.1:18080"
    http_timeout: float = Field(default=5, gt=0, le=30)
    read_limit: int = Field(default=8, ge=1, le=8)
    recovery_backoff: float = Field(default=0.25, ge=0.01, le=5.0)
    allow_role_shortcuts: bool = True
    data_dir: Path = Path("var")
    audit_enabled: bool = True
    vector_path: Path | None = None
    search_method: Literal["bm25", "dense", "fallback"] = "bm25"
    model_mode: Literal["mock", "openai"] = "mock"
    openai_model: str = Field(default="gpt-5.4-mini", min_length=1, max_length=100)
    tool_limit: int = Field(default=4, ge=1, le=4)
    model_timeout: float = Field(default=15, gt=0, le=60)
    turn_timeout: float = Field(default=40, gt=0, le=180)
    allow_paid_api: bool = False
    openai_max_requests: int = Field(default=0, ge=0, le=10000)
    strategy: Literal["multi", "single", "hybrid"] = "multi"

    @field_validator("java_base_url")
    @classmethod
    def fixed_origin(cls, value: str) -> str:
        url = urlsplit(value)
        if not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("需要固定的 Java 服务源地址")
        local = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if url.path not in {"", "/"} or not (
            url.scheme == "https" or local and url.scheme == "http"
        ):
            raise ValueError("仅回环地址允许 HTTP，其他服务必须使用 HTTPS")
        return value.rstrip("/")
