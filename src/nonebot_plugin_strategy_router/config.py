from hashlib import sha256
from typing import Literal

from nonebot import get_plugin_config
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)


def builtin(path: str) -> str:
    if not isinstance(path, str):
        return ""
    module = path.partition(":")[0]
    if module.startswith("~"):
        return module[1:]
    prefix = f"{__package__}.providers."
    return module[len(prefix) :] if module.startswith(prefix) else ""


class Config(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, hide_input_in_errors=True)
    strategy_router_enabled: bool = False
    strategy_router_provider: str = "~openai"
    strategy_router_model: str = ""
    strategy_router_baseurl: HttpUrl | None = None
    strategy_router_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    strategy_router_reasoning_effort: (
        Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None
    ) = None

    strategy_router_trust_env: bool = False
    strategy_router_entry: Literal["command", "mention", "api_only"] = "mention"
    strategy_router_command: str = Field(default="route", pattern=r"^[\w-]+$", max_length=32)
    strategy_router_persist_events: bool = False
    strategy_router_persist_onebot: bool | None = Field(default=None, exclude=True, repr=False)
    strategy_router_tenant: str = Field(default="default", min_length=1)
    strategy_router_jev_min_prob: float = Field(default=0.75, ge=0, le=1)
    strategy_router_jev_min_margin: float = Field(default=0.15, ge=0, le=1)
    strategy_router_bind_ttl_seconds: PositiveInt = 1800
    strategy_router_followup_seconds: PositiveInt = 300
    strategy_router_retention_days: PositiveInt = 7
    strategy_router_provider_timeout_seconds: PositiveFloat = 8
    strategy_router_turn_timeout_seconds: PositiveFloat = 60
    strategy_router_queue_timeout_seconds: PositiveFloat = 30
    strategy_router_concurrency: PositiveInt = 16
    strategy_router_provider_concurrency: PositiveInt = 8
    strategy_router_queue_size: PositiveInt = 128
    strategy_router_session_queue_size: PositiveInt = 3
    strategy_router_lease_seconds: PositiveFloat = 30
    strategy_router_command_priority: PositiveInt = 10
    strategy_router_message_priority: PositiveInt = 90

    @model_validator(mode="before")
    @classmethod
    def resolve_settings(cls, values):
        if not isinstance(values, dict):
            return values
        values = values.copy()
        legacy = values.pop("strategy_router_persist_onebot", None)
        if legacy is not None:
            values.setdefault("strategy_router_persist_events", legacy)
        path = values.get("strategy_router_provider", "~openai")
        if path in ("openai", "jev"):
            path = values["strategy_router_provider"] = "~" + path
        provider = builtin(path)
        if provider == "openai":
            values.setdefault("strategy_router_baseurl", "https://api.openai.com/v1")
        elif provider == "jev":
            values.setdefault("strategy_router_baseurl", "https://api.typesafe.ai/v1")
            values.setdefault("strategy_router_model", "jev-1.14.0")
        return values

    @property
    def provider_id(self) -> str:
        """Never replay prior requests to a different backend or model."""
        parts = [
            self.strategy_router_provider,
            str(self.strategy_router_baseurl).rstrip("/"),
            self.strategy_router_model,
        ]
        if (
            builtin(self.strategy_router_provider) == "openai"
            and self.strategy_router_reasoning_effort
        ):
            parts.append(self.strategy_router_reasoning_effort)
        return sha256(repr(parts).encode()).hexdigest()

    @field_validator("strategy_router_baseurl")
    @classmethod
    def validate_base_url(cls, value: HttpUrl | None) -> HttpUrl | None:
        if value is None:
            return None
        if (
            value.username is not None
            or value.password is not None
            or value.query is not None
            or value.fragment is not None
            or (value.scheme != "https" and value.host not in {"127.0.0.1", "localhost", "[::1]"})
        ):
            raise ValueError("Expected an HTTPS API root or a local HTTP endpoint")
        return value

    @model_validator(mode="after")
    def check(self):
        if (
            self.strategy_router_provider_timeout_seconds
            > self.strategy_router_turn_timeout_seconds
        ):
            raise ValueError("Provider timeout exceeds turn budget")
        if self.strategy_router_enabled and builtin(self.strategy_router_provider) in (
            "openai",
            "jev",
        ):
            self.require_http_settings()
        return self

    def require_http_settings(self) -> tuple[HttpUrl, SecretStr]:
        if not self.strategy_router_baseurl or not self.strategy_router_model.strip():
            raise ValueError("Selected Provider requires a model and API root")
        if not self.strategy_router_key or not self.strategy_router_key.get_secret_value().strip():
            raise ValueError("Selected Provider requires STRATEGY_ROUTER_KEY")
        return self.strategy_router_baseurl, self.strategy_router_key


plugin_config = get_plugin_config(Config)
