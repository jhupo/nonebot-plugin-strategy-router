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

TASK_TTL = 1800
FOLLOWUP_TTL = 300


class Config(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, hide_input_in_errors=True)
    strategy_router_enabled: bool = False
    strategy_router_extension: str = "@openai"
    strategy_router_model: str = ""
    strategy_router_baseurl: HttpUrl | None = None
    strategy_router_key: SecretStr | None = Field(default=None, repr=False, exclude=True)
    strategy_router_reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None

    strategy_router_enable_images: bool = False
    strategy_router_trust_env: bool = False
    strategy_router_builtin_plugins: list[Literal["message", "help", "manage"]] = Field(
        default_factory=lambda: ["message"]
    )
    strategy_router_default_groups: tuple[str, ...] = ()
    strategy_router_persist_events: bool = False
    strategy_router_tenant: str = Field(default="default", min_length=1)
    strategy_router_history_turns: int = Field(default=0, ge=0, le=3)
    strategy_router_confirm_switch: bool = False
    strategy_router_retention_days: PositiveInt = 7
    strategy_router_extension_timeout_seconds: PositiveFloat = 8
    strategy_router_turn_timeout_seconds: PositiveFloat = 60
    strategy_router_queue_timeout_seconds: PositiveFloat = 30
    strategy_router_concurrency: PositiveInt = 16
    strategy_router_session_queue_size: PositiveInt = 3

    @property
    def provider_id(self) -> str:
        """Never replay prior requests to a different backend or model."""
        parts = [
            self.strategy_router_extension,
            str(self.strategy_router_baseurl).rstrip("/"),
            self.strategy_router_model,
        ]
        parts.append(self.strategy_router_reasoning_effort)
        if self.strategy_router_enable_images:
            parts.append("images")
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
        if self.strategy_router_extension_timeout_seconds > self.strategy_router_turn_timeout_seconds:
            raise ValueError("Extension timeout exceeds turn budget")
        return self


plugin_config = get_plugin_config(Config)
