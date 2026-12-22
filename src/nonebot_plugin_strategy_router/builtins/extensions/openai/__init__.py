from base64 import b64encode

import httpx
from openai import APIConnectionError, APIStatusError, AsyncOpenAI, OpenAIError

from ....batch import BatchDecision, BatchRequest
from ....config import plugin_config
from ....errors import ExtensionError
from ....extension import BatchExtension
from ....types import RouteDecision, RouteRequest
from .. import RequestBudget, instructions


class OpenAIExtension(BatchExtension):
    supports_images = True

    def __init__(self, config=None, *, transport=None):
        cfg = config or plugin_config
        if cfg.strategy_router_extension not in ("@openai", __package__, f"{__package__}:{type(self).__name__}"):
            raise ExtensionError("Extension does not match selected credentials")
        self.model = cfg.strategy_router_model.strip()
        if not self.model or not cfg.strategy_router_key or not cfg.strategy_router_key.get_secret_value().strip():
            raise ExtensionError("OpenAI requires a model and STRATEGY_ROUTER_KEY")
        self.effort = cfg.strategy_router_reasoning_effort
        self.prompt = instructions(__package__)
        self.batch_prompt = instructions(__package__, "batch.md")
        self.client = AsyncOpenAI(
            api_key=cfg.strategy_router_key.get_secret_value(),
            base_url=str(cfg.strategy_router_baseurl or "https://api.openai.com/v1"),
            max_retries=0,
            timeout=cfg.strategy_router_extension_timeout_seconds,
            http_client=httpx.AsyncClient(
                trust_env=cfg.strategy_router_trust_env, transport=transport, follow_redirects=False
            ),
        )

    async def on_shutdown(self):
        await self.client.close()

    async def select(self, request: RouteRequest) -> RouteDecision:
        schema = RouteDecision.model_json_schema()
        keys = list(request.candidates)
        schema["properties"]["key"] = {"anyOf": [{"type": "string", "enum": keys}, {"type": "null"}]}
        schema["properties"]["alternatives"]["items"]["enum"] = keys
        fmt = {"type": "json_schema", "name": "route_decision", "strict": True, "schema": schema}
        return await self._respond(request, fmt, self.prompt, RouteDecision)

    async def select_batch(self, request: BatchRequest) -> BatchDecision:
        schema = BatchDecision.model_json_schema()
        schema["$defs"]["BatchSelection"]["properties"]["key"]["enum"] = list(request.candidates)
        fmt = {"type": "json_schema", "name": "batch_decision", "strict": True, "schema": schema}
        return await self._respond(request, fmt, self.batch_prompt, BatchDecision)

    async def _respond(self, request, fmt, prompt, output):
        extra = {"reasoning": {"effort": self.effort}} if self.effort else {}

        payload = request.model_dump_json()
        if request.images:
            content = [{"type": "input_text", "text": payload}]
            for *labels, mime, data in request.images:
                if labels:
                    content.append({"type": "input_text", "text": labels[0]})
                url = f"data:{mime};base64,{b64encode(data).decode('ascii')}"
                content.append({"type": "input_image", "image_url": url, "detail": "auto"})
            payload = [{"role": "user", "content": content}]

        async def create():
            try:
                return await self.client.responses.create(
                    model=self.model,
                    instructions=prompt,
                    input=payload,
                    text={"format": fmt},
                    store=False,
                    stream=False,
                    **extra,
                )
            except APIConnectionError:
                raise ExtensionError("Connection failed", retryable=True) from None
            except APIStatusError as exc:
                delay = exc.response.headers.get("retry-after", "")
                raise ExtensionError(
                    f"HTTP {exc.status_code}",
                    status_code=exc.status_code,
                    retryable=exc.status_code in (408, 429, 500, 502, 503, 504),
                    retry_after=float(delay) if delay.isdecimal() else 0.2,
                ) from None
            except OpenAIError:
                raise ExtensionError("Responses request failed") from None

        response = await RequestBudget().run(create, stage="responses")
        try:
            messages = [item for item in response.output if item.type == "message"]
            if (
                response.status != "completed"
                or len(messages) != 1
                or len(messages[0].content) != 1
                or messages[0].content[0].type != "output_text"
            ):
                raise ValueError
            return output.model_validate_json(response.output_text, strict=True)
        except (ValueError, TypeError, AttributeError):
            raise ExtensionError("Invalid Responses decision") from None


__extension__ = OpenAIExtension
