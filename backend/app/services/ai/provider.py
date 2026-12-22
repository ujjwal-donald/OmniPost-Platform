"""The AI provider behind caption writing, kept behind one small interface so
the provider or model can change without touching the features.

The Anthropic provider sends a JSON schema (structured outputs), so a reply
that ends normally is always valid data. It checks `stop_reason` BEFORE
parsing: a refusal or a reply cut off at `max_tokens` is reported as such,
never parsed. Nothing the person typed is logged here.
"""
import logging
from dataclasses import dataclass
from typing import Generic, Literal, Protocol, Sequence, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import settings
from app.services.ai.images import AIImage

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
Outcome = Literal["ok", "refused", "truncated", "invalid"]


class AIUnavailable(Exception):
    """The provider could not be reached or answered with an error. The
    message is safe to show; details go to the log."""


@dataclass
class AIResult(Generic[T]):
    outcome: Outcome
    data: T | None
    model: str
    input_tokens: int
    output_tokens: int


class AIProvider(Protocol):
    async def generate(self, *, model: str, system: str, prompt: str, output: type[T],
                       max_tokens: int, effort: str, images: Sequence[AIImage] = ()) -> AIResult[T]: ...


def user_content(prompt: str, images: Sequence[AIImage]) -> str | list[dict]:
    """The user message: photos first (the provider reads them best before
    the text), each labelled when there are several, then the task."""
    if not images:
        return prompt
    blocks: list[dict] = []
    for number, image in enumerate(images, 1):
        if len(images) > 1:
            blocks.append({"type": "text", "text": f"Photo {number}:"})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": image.media_type,
                                                    "data": image.base64}})
    blocks.append({"type": "text", "text": prompt})
    return blocks


class AnthropicProvider:
    def __init__(self, api_key: str, timeout: float):
        from anthropic import AsyncAnthropic

        # Two retries on connection errors, 429 and 5xx (the SDK's own backoff).
        self._client = AsyncAnthropic(api_key=api_key, timeout=timeout, max_retries=2)

    async def generate(self, *, model: str, system: str, prompt: str, output: type[T],
                       max_tokens: int, effort: str, images: Sequence[AIImage] = ()) -> AIResult[T]:
        import anthropic

        try:
            response = await self._client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": user_content(prompt, images)}],
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(output)},
                },
            )
        except anthropic.APIStatusError as exc:
            logger.warning("[AI] provider error %s for model %s", exc.status_code, model)
            raise AIUnavailable("The AI writer is busy or unavailable right now. Please try again shortly.") from exc
        except anthropic.APIConnectionError as exc:
            logger.warning("[AI] provider unreachable: %s", exc.__class__.__name__)
            raise AIUnavailable("The AI writer can't be reached right now. Please try again shortly.") from exc

        usage = response.usage
        result = AIResult(outcome="ok", data=None, model=response.model,
                          input_tokens=usage.input_tokens or 0, output_tokens=usage.output_tokens or 0)
        if response.stop_reason == "refusal":
            result.outcome = "refused"
            return result
        if response.stop_reason == "max_tokens":
            result.outcome = "truncated"
            return result
        text = next((block.text for block in response.content if block.type == "text"), "")
        try:
            result.data = output.model_validate_json(text)
        except ValidationError:
            logger.warning("[AI] reply did not match the schema (model %s)", model)
            result.outcome = "invalid"
        return result


_provider: AIProvider | None = None


def get_ai_provider() -> AIProvider | None:
    """The configured provider, or None when no key is set. A FastAPI
    dependency, so tests swap in a fake with `app.dependency_overrides`."""
    global _provider
    if not settings.ai_configured:
        return None
    if _provider is None:
        if settings.ANTHROPIC_API_KEY.strip():
            _provider = AnthropicProvider(settings.ANTHROPIC_API_KEY.strip(), settings.AI_REQUEST_TIMEOUT_SECONDS)
        else:
            from app.services.ai.practice import PracticeProvider

            _provider = PracticeProvider()
    return _provider
