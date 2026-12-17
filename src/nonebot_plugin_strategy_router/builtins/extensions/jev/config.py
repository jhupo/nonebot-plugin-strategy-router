from pydantic import BaseModel, Field


class Config(BaseModel):
    strategy_router_jev_min_prob: float = Field(default=0.75, ge=0, le=1)
    strategy_router_jev_min_margin: float = Field(default=0.15, ge=0, le=1)
