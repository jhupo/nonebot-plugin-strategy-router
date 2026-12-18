import json

import httpx2
from nonebot import get_plugin_config
from typesafe_sdk import (
    AsyncTypeSafeClient,
    Choice,
    Image,
    Noul,
    RetryPolicy,
    TypeSafeAPIConnectionError,
    TypeSafeAPIError,
    TypeSafeAPITimeoutError,
    TypeSafeError,
)

from ....config import plugin_config
from ....errors import ExtensionError
from ....extension import Extension
from ....types import RouteDecision, RouteRequest
from .. import RequestBudget, instructions
from .config import Config


class JevExtension(Extension):
    supports_images = True

    def __init__(self, config=None, *, transport=None):
        config = config or plugin_config
        if config.strategy_router_extension not in ("@jev", __package__, f"{__package__}:{type(self).__name__}"):
            raise ExtensionError("Extension does not match selected credentials")
        if not config.strategy_router_key or not config.strategy_router_key.get_secret_value().strip():
            raise ExtensionError("Jev requires STRATEGY_ROUTER_KEY")
        key = config.strategy_router_key
        settings = get_plugin_config(Config)
        self.min_prob = settings.strategy_router_jev_min_prob
        self.min_margin = settings.strategy_router_jev_min_margin
        self.prompt = instructions(__package__)
        self.model = config.strategy_router_model or "jev-1.14.0"
        base = str(config.strategy_router_baseurl or "https://api.typesafe.ai").rstrip("/").removesuffix("/v1")
        self.http = httpx2.AsyncClient(
            transport=transport, trust_env=config.strategy_router_trust_env, follow_redirects=False
        )
        self.client = AsyncTypeSafeClient(
            api_key=key.get_secret_value(),
            model=self.model,
            http_client=self.http,
            base_url=base,
            compression=False,
            timeout=config.strategy_router_extension_timeout_seconds,
            retry=RetryPolicy(max_retries=0),
        )

    async def post(self, state, questions, headers):
        try:
            return await self.client.system_one(state=state, questions=questions, extra_headers=headers)
        except TypeSafeAPIError as exc:
            delay = exc.headers.get("retry-after", "")
            raise ExtensionError(
                f"HTTP {exc.status}",
                status_code=exc.status,
                retryable=exc.status in (408, 429, 500, 502, 503, 504),
                retry_after=float(delay) if delay.isdecimal() else 0.2,
            ) from None
        except (TypeSafeAPIConnectionError, TypeSafeAPITimeoutError):
            raise ExtensionError("Transport unavailable", retryable=True) from None
        except TypeSafeError:
            raise ExtensionError("Invalid System One response") from None

    async def on_shutdown(self):
        await self.client.aclose()
        await self.http.aclose()

    async def select(self, request: RouteRequest) -> RouteDecision:
        new = {v.group: (k, v) for k, v in request.candidates.items() if v.action == "new"}
        linked = {k: v for k, v in request.candidates.items() if v.action != "new"}
        budget = RequestBudget()
        group = None
        current = {"text": request.state.text, "attachments": request.state.attachments}
        if request.images:
            current["images"] = [Image(data) for _, data in request.images]
        if new:
            groups = {f"g{i}": g for i, g in enumerate(sorted(new), 1)}
            skills = {key: {"description": new[g][1].description} for key, g in groups.items()}
            intent = await self._score(budget, current, skills, stage="intent")
            if intent.key:
                group = groups[intent.key]
            if not linked:
                if group:
                    return RouteDecision.matched(new[group][0])
                return (
                    RouteDecision.ambiguous([new[groups[k]][0] for k in intent.alternatives])
                    if intent.status == "ambiguous"
                    else intent
                )
            if group:
                linked = {k: v for k, v in linked.items() if v.action == "continue" or v.group == group}
                key, value = new[group]
                linked[key] = value
                if len(linked) == 1:
                    return RouteDecision.matched(key)
            elif intent.status == "ambiguous":
                if not intent.alternatives:
                    return intent
                for key in intent.alternatives:
                    k, v = new[groups[key]]
                    linked[k] = v
        state = (
            request.state.model_dump(exclude={"history"}) | current
            if any(v.action == "continue" for v in linked.values())
            else current
        )
        return await self._score(budget, state, {k: v.model_dump() for k, v in linked.items()}, stage="association")

    async def _score(self, budget, state, options, *, stage):
        fits_question = (
            "Does the current input independently request an offered capability?"
            if stage == "intent"
            else "Does the latest input support an offered action? Require positive evidence for a follow-up "
            "or resumption, not just a similar topic or attachment type."
        )
        questions = {"fits": Noul(instructions=self.prompt + "\n\n" + fits_question)}
        if len(options) > 1:
            questions["route"] = Choice(
                instructions=self.prompt + "\n\nWhich option best matches this request?",
                criteria={k: json.dumps(v, ensure_ascii=False) for k, v in options.items()},
            )
        payload = {"state": state, "candidates": options}
        headers = None
        if "images" in state:
            headers = {"TypeSafe-Danger-Zone-Images": "true"}
        else:
            payload = json.dumps(payload, ensure_ascii=False)
        result = await budget.run(lambda: self.post(payload, questions, headers), stage=stage)
        try:
            fits = result.nouls["fits"].noul
            if result.answers.keys() != questions.keys() or not 0 <= fits <= 1:
                raise ValueError
            key: str | None = next(iter(options))
            answer = result.choices["route"] if len(options) > 1 else None
            if answer:
                probs = answer.probabilities
                scores = sorted(probs.values(), reverse=True)
                if (
                    probs.keys() != options.keys()
                    or not all(0 <= score <= 1 for score in scores)
                    or probs.get(answer.choice) != scores[0]
                    or abs(sum(scores) - 1) > 0.01
                ):
                    raise ValueError
                key = answer.choice
                if scores[0] < self.min_prob or scores[0] - scores[1] + 1e-10 < self.min_margin:
                    key = None
            if fits <= 0.30:
                return RouteDecision.no_match()
            if fits < 0.70 or key is None:
                plausible = [k for k, p in probs.items() if scores[0] - p <= self.min_margin] if answer else []
                return RouteDecision.ambiguous(plausible if 2 <= len(plausible) <= 5 else [])
            return RouteDecision.matched(key)
        except (ValueError, KeyError, TypeError):
            raise ExtensionError("Invalid System One answers") from None


__extension__ = JevExtension
