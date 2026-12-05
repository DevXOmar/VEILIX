import hmac
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from veilix.domain import Model

type Dialect = Literal["sqlite", "postgres"]


class SourceConfig(Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    dialect: Dialect
    location: SecretStr
    namespace: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VEILIX_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
        env_ignore_empty=True,
    )

    control_path: Path = Path("data/control.sqlite")
    bankbench_path: Path = Path("data/bankbench")
    research_path: Path = Path("docs")
    sources: tuple[SourceConfig, ...] = ()
    demo: bool = False
    er_mode: Literal["rules", "hybrid"] = "rules"
    er_model_path: Path | None = None
    er_revision: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    er_threshold: float = Field(0.8, ge=0.5, le=1, allow_inf_nan=False)
    jwt_key: SecretStr | None = None
    masking_keys: dict[str, SecretStr] = Field(default_factory=dict)
    masking_key_version: str = "1"
    overlap_key: SecretStr | None = None
    audit_keys: dict[str, SecretStr] = Field(default_factory=dict)
    audit_key_version: str = "1"
    token_seconds: int = Field(1800, ge=60, le=3600)
    query_ms: int = Field(2000, ge=100, le=10000)
    max_rows: int = Field(200, ge=1, le=1000)
    max_bytes: int = Field(524288, ge=1024, le=2097152)

    @model_validator(mode="after")
    def check_configuration(self) -> "Settings":
        if len({source.id for source in self.sources}) != len(self.sources):
            raise ValueError("source identifiers must be unique")
        if self.er_mode == "hybrid" and (self.er_model_path is None or self.er_revision is None):
            raise ValueError(
                "hybrid inference requires a local model path and pinned artifact digest"
            )
        provided = [
            self.jwt_key,
            self.overlap_key,
            *self.masking_keys.values(),
            *self.audit_keys.values(),
        ]
        keys = [secret.get_secret_value().encode() for secret in provided if secret is not None]
        if any(len(key) < 32 for key in keys):
            raise ValueError("each configured key must contain at least 32 bytes")
        if any(hmac.compare_digest(key, other) for i, key in enumerate(keys) for other in keys[:i]):
            raise ValueError("cryptographic keys must be distinct")
        return self

    def require_keys(self) -> tuple[bytes, bytes, dict[str, bytes], dict[str, bytes]]:
        if (
            self.jwt_key is None
            or self.overlap_key is None
            or self.masking_key_version not in self.masking_keys
            or self.audit_key_version not in self.audit_keys
        ):
            raise ValueError("configure JWT, overlap, active masking and active audit keys")
        return (
            self.jwt_key.get_secret_value().encode(),
            self.overlap_key.get_secret_value().encode(),
            {
                version: secret.get_secret_value().encode()
                for version, secret in self.masking_keys.items()
            },
            {
                version: secret.get_secret_value().encode()
                for version, secret in self.audit_keys.items()
            },
        )
