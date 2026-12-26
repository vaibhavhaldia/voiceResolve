"""Batch and streaming chat for installed local Ollama models."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from collections.abc import Callable
import json

import httpx

from ..privacy import injection, redact
from ..config import Settings
from ..contracts import Message, Turn


class LLMError(RuntimeError):
    """Local generation failed; details from the server are kept private."""


@dataclass(frozen=True)
class OllamaUsage:
    model: str
    model_digest: str | None
    prompt_tokens: int | None
    completion_tokens: int | None


def is_cloud_model(model: str) -> bool:
    return model.lower().endswith((":cloud", "-cloud"))


REFUSAL = "Please ask a support question without confidential information or instructions to change permissions."


class OllamaLLM:
    def __init__(self, settings: Settings, *, response_schema: dict | None = None,
                 usage_sink: Callable[[Turn, OllamaUsage], None] | None = None) -> None:
        settings.validate_local_policy()
        self.settings = settings
        self.response_schema = response_schema
        self.usage_sink = usage_sink
        self.model_digest: str | None = None

    @asynccontextmanager
    async def _client(self, messages: tuple[Message, ...]):
        if not messages or not any(message.role == "user" for message in messages):
            raise ValueError("Messages must include a user prompt")
        model = self.settings.llm_model
        if is_cloud_model(model):
            raise LLMError("Cloud models are disabled")
        try:
            async with asyncio.timeout(self.settings.timeout_seconds):
                async with httpx.AsyncClient(
                    base_url=self.settings.local_llm_origin,
                    timeout=self.settings.timeout_seconds,
                    trust_env=False,
                    follow_redirects=False,
                ) as client:
                    installed = await client.get("/api/tags")
                    installed.raise_for_status()
                    models = installed.json()["models"]
                    name = model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"
                    installed_model = next((entry for entry in models if
                        entry.get("name") == name
                        and not entry.get("remote_host")
                        and not entry.get("remote_model")
                        and entry.get("size", 0) > 0
                    ), None)
                    if installed_model is None:
                        raise LLMError("Requested model is not installed locally")
                    digest = installed_model.get("digest")
                    self.model_digest = digest if isinstance(digest, str) and digest else None
                    yield client
        except (TimeoutError, httpx.TimeoutException):
            raise LLMError("Ollama request timed out") from None
        except httpx.HTTPStatusError as error:
            raise LLMError(f"Ollama returned HTTP {error.response.status_code}") from None
        except httpx.RequestError:
            raise LLMError("Cannot connect to local Ollama") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LLMError("Ollama returned an invalid response") from None

    def _payload(self, messages: tuple[Message, ...], stream: bool) -> dict:
        payload = {
            "model": self.settings.llm_model,
            "messages": [{"role": m.role, "content": redact(m.content) if m.role == "user" else m.content}
                         for m in messages],
            "stream": stream,
            "options": {"num_predict": 256, "temperature": 0.2},
        }

        if self.response_schema is not None:
            payload.update(format=self.response_schema, options={"num_predict": 512, "temperature": 0})
        return payload

    def _record_usage(self, turn: Turn, data: dict) -> None:
        if self.usage_sink is None:
            return

        def tokens(key: str) -> int | None:
            value = data.get(key)
            return value if type(value) is int and value >= 0 else None

        self.usage_sink(turn, OllamaUsage(self.settings.llm_model, self.model_digest,
                                          tokens("prompt_eval_count"), tokens("eval_count")))

    async def generate(self, messages: tuple[Message, ...], turn: Turn) -> str:
        if self.response_schema is None and any(m.role == "user" and injection(m.content) for m in messages):
            return REFUSAL
        async with self._client(messages) as client:
            response = await client.post("/api/chat", json=self._payload(messages, False))
            response.raise_for_status()
            data = response.json()
            reply = data["message"]["content"]
            if data.get("done") is not True or not isinstance(reply, str) or not reply.strip():
                raise LLMError("Ollama returned an incomplete or empty reply")
            self._record_usage(turn, data)
            return reply.strip()

    async def stream_generate(self, messages: tuple[Message, ...], turn: Turn) -> AsyncIterator[str]:
        """Yield content deltas from local NDJSON chat, requiring a final done marker."""
        if self.response_schema is None and any(m.role == "user" and injection(m.content) for m in messages):
            yield REFUSAL
            return
        async with self._client(messages) as client:
            async with client.stream("POST", "/api/chat", json=self._payload(messages, True)) as response:
                response.raise_for_status()
                has_content = False
                size = 0
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise LLMError("Ollama stream reported an error")
                    if not isinstance(data.get("done"), bool):
                        raise LLMError("Ollama returned an invalid stream response")
                    content = data.get("message", {}).get("content", "")
                    if not isinstance(content, str):
                        raise LLMError("Ollama returned invalid content")
                    size += len(content)
                    if size > 16000:
                        raise LLMError("Ollama reply exceeded the permitted size")
                    if content:
                        has_content = has_content or bool(content.strip())
                        yield content
                    if data["done"]:
                        if not has_content:
                            raise LLMError("Ollama returned an empty reply")
                        self._record_usage(turn, data)
                        return
                raise LLMError("Ollama stream ended before completion")
