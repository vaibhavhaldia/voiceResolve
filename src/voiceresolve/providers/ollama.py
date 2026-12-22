"""Batch and streaming chat for installed local Ollama models."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
import json

import httpx

from ..config import Settings
from ..contracts import Message, Turn


class LLMError(RuntimeError):
    """Local generation failed; details from the server are kept private."""


class OllamaLLM:
    def __init__(self, settings: Settings) -> None:
        settings.validate_local_policy()
        self.settings = settings

    @asynccontextmanager
    async def _client(self, messages: tuple[Message, ...]):
        if not messages or not any(message.role == "user" for message in messages):
            raise ValueError("Messages must include a user prompt")
        model = self.settings.llm_model
        if model.lower().endswith((":cloud", "-cloud")):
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
                    if not any(
                        entry.get("name") == name
                        and not entry.get("remote_host")
                        and not entry.get("remote_model")
                        and entry.get("size", 0) > 0
                        for entry in models
                    ):
                        raise LLMError("Requested model is not installed locally")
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
        return {
            "model": self.settings.llm_model,
            "messages": [asdict(message) for message in messages],
            "stream": stream,
            "options": {"num_predict": 256, "temperature": 0.2},
        }

    async def generate(self, messages: tuple[Message, ...], turn: Turn) -> str:
        async with self._client(messages) as client:
            response = await client.post("/api/chat", json=self._payload(messages, False))
            response.raise_for_status()
            data = response.json()
            reply = data["message"]["content"]
            if data.get("done") is not True or not isinstance(reply, str) or not reply.strip():
                raise LLMError("Ollama returned an incomplete or empty reply")
            return reply.strip()

    async def stream_generate(self, messages: tuple[Message, ...], turn: Turn) -> AsyncIterator[str]:
        """Yield content deltas from local NDJSON chat, requiring a final done marker."""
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
                        return
                raise LLMError("Ollama stream ended before completion")
