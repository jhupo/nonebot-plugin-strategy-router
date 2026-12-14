from collections.abc import Mapping

from ..config import Config, plugin_config
from ..errors import ProviderError
from ..types import RouteDecision, RouteInput, RouteOption, RouteState
from . import instructions
from .transport import HTTPProvider, parse


class OpenAIProvider(HTTPProvider):
    def __init__(self, config: Config | None = None, *, transport=None):
        config = config or plugin_config
        super().__init__(config, "openai", "/responses", transport=transport)
        self.reasoning_effort = config.strategy_router_reasoning_effort

    async def decide(
        self, *, state: RouteState, options: Mapping[str, RouteOption]
    ) -> RouteDecision:
        if not options:
            return RouteDecision.no_match()
        request = RouteInput(state=state, options=options)
        schema = RouteDecision.model_json_schema()
        schema["properties"]["key"] = {"type": ["string", "null"], "enum": [*options, None]}
        payload = {
            "model": self.model,
            "stream": False,
            "store": False,
            "instructions": instructions(),
            "input": request.model_dump_json(),
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "route_decision",
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        if self.reasoning_effort is not None:
            payload["reasoning"] = {"effort": self.reasoning_effort}
        result = await self.post(payload)
        try:
            if (
                result["status"] != "completed"
                or result.get("error")
                or result.get("incomplete_details")
            ):
                raise ValueError
            messages = [m for m in result["output"] if m["type"] == "message"]
            (message,) = messages
            (item,) = message["content"]
            if (
                message["role"] != "assistant"
                or message.get("status", "completed") != "completed"
                or item["type"] != "output_text"
            ):
                raise ValueError
            obj = parse(item["text"])
            decision = RouteDecision.model_validate(obj, strict=True)
            decision.validate_key(options)
            return decision
        except (TypeError, KeyError, ValueError, AttributeError):
            raise ProviderError("Invalid Responses output") from None


Provider = OpenAIProvider
