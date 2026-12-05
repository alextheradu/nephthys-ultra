from collections.abc import Mapping
from typing import Any
from typing import Literal
from typing import NotRequired
from typing import TypedDict

import httpx
from openai import AsyncOpenAI

from nephthys.config.store import settings

type StructuredGuidance = str | dict[str, Any] | list[Any]


class _AIClient:
    """The OpenAI-compatible client for the configured provider.

    Falsy while no API key is set, so `if not ai_client` keeps working. The
    real client is rebuilt whenever the key or base URL changes."""

    def __init__(self) -> None:
        self._client: AsyncOpenAI | None = None
        self._config: tuple[str, str] | None = None

    def __bool__(self) -> bool:
        return bool(settings.get("ai.api_key"))

    def _current(self) -> AsyncOpenAI:
        config = (settings.get("ai.api_key"), settings.get("ai.base_url"))
        if self._client is None or self._config != config:
            self._client = AsyncOpenAI(api_key=config[0], base_url=config[1])
            self._config = config
        return self._client

    def __getattr__(self, name: str) -> Any:
        return getattr(self._current(), name)


ai_client: Any = _AIClient()


def provider_routing(model: str) -> dict[str, Any]:
    """Extra request body that pins Anthropic models to Anthropic's own API
    (the Hack Club AI proxy passes it on to OpenRouter). Other models are
    routed as usual."""
    if model.startswith("anthropic/"):
        return {"provider": {"only": ["anthropic"], "allow_fallbacks": False}}
    return {}


class ChoiceQuestion(TypedDict):
    type: Literal["choice"]
    instructions: StructuredGuidance
    criteria: Mapping[str, StructuredGuidance | None]


class ChoiceAnswer(TypedDict):
    type: Literal["choice"]
    choice: str
    confidence: NotRequired[float]
    probabilities: NotRequired[dict[str, float]]


class DecisionsUsage(TypedDict):
    input_tokens: int
    output_tokens: int


class DecisionsResponse(TypedDict):
    model: str
    answers: dict[str, ChoiceAnswer]
    usage: DecisionsUsage


_http_client = httpx.AsyncClient(timeout=60)


async def decisions(
    model: str,
    state: str | dict | list,
    questions: dict[str, ChoiceQuestion],
) -> DecisionsResponse:
    """Asks Typesafe's Jev model (System One) to answer multiple-choice questions.

    Hack Club AI proxies this at `<AI_BASE_URL>/jev/systemone`.
    Raises `httpx.HTTPStatusError` on API error."""
    api_key = settings.get("ai.api_key")
    if not api_key:
        raise RuntimeError("No AI API key is configured")
    response = await _http_client.post(
        f"{settings.get('ai.base_url')}/jev/systemone",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"model": model, "state": state, "questions": questions},
    )
    response.raise_for_status()
    return response.json()
