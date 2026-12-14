from abc import ABC, abstractmethod
from collections.abc import Mapping

from ..types import RouteDecision, RouteOption, RouteState


class Provider(ABC):
    @abstractmethod
    async def decide(
        self, *, state: RouteState, options: Mapping[str, RouteOption]
    ) -> RouteDecision: ...

    async def startup(self) -> None:
        return None

    async def aclose(self) -> None:
        return None
