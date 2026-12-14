from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ..config import Config, plugin_config
from ..errors import ProviderError
from ..types import RouteDecision, RouteInput, RouteOption, RouteState
from . import instructions
from .transport import HTTPProvider

Probability = Annotated[float, Field(strict=True, ge=0, le=1, allow_inf_nan=False)]


class Applicability(BaseModel):
    type: Literal["noul"] = "noul"
    noul: Probability


class Choice(BaseModel):
    type: Literal["choice"] = "choice"
    choice: str
    probabilities: dict[str, Probability]


class Answers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fits: Applicability
    route: Choice | None = None


class JevProvider(HTTPProvider):
    def __init__(self, config: Config | None = None, *, transport=None):
        config = config or plugin_config
        super().__init__(config, "jev", "/systemone", transport=transport)
        self.min_prob = config.strategy_router_jev_min_prob
        self.min_margin = config.strategy_router_jev_min_margin

    async def decide(
        self, *, state: RouteState, options: Mapping[str, RouteOption]
    ) -> RouteDecision:
        if not options:
            return RouteDecision.no_match()
        request = RouteInput(state=state, options=options)
        questions = {
            "fits": {
                "type": "noul",
                "instructions": instructions()
                + "\n\nDoes at least one option apply to this request?",
            }
        }
        if len(options) > 1:
            questions["route"] = {
                "type": "choice",
                "instructions": instructions() + "\n\nWhich option best matches this request?",
                "criteria": {key: option.model_dump_json() for key, option in options.items()},
            }
        result = await self.post(
            {"model": self.model, "questions": questions, "state": request.model_dump_json()}
        )
        try:
            answers = Answers.model_validate(result["answers"], strict=True)
            if answers.model_fields_set != set(questions) or (answers.route is None) != (
                len(options) == 1
            ):
                raise ValueError
            key = next(iter(options))
            if answer := answers.route:
                probs = answer.probabilities
                scores = sorted(probs.values(), reverse=True)
                if (
                    probs.keys() != options.keys()
                    or probs.get(answer.choice) != scores[0]
                    or abs(sum(scores) - 1) > 0.01
                ):
                    raise ValueError
                key = answer.choice
                if scores[0] < self.min_prob or scores[0] - scores[1] + 1e-10 < self.min_margin:
                    key = None
            if answers.fits.noul <= 0.30:
                return RouteDecision.no_match()
            if answers.fits.noul < 0.70 or key is None:
                return RouteDecision.ambiguous()
            return RouteDecision.matched(key)
        except (ValueError, KeyError, TypeError):
            raise ProviderError("Invalid System One answers") from None


Provider = JevProvider
