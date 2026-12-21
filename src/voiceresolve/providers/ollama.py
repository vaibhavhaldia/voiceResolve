"""Batch chat adapter for installed local Ollama models."""

import asyncio
from dataclasses import asdict

import httpx

from ..config import Settings
from ..contracts import Message, Turn


class LLMError(RuntimeError):
    """Local generation failed; details from the server are kept private."""


class OllamaLLM:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def generate(self, messages: tuple[Message, ...], turn: Turn) -> str:
        if not messages or not any(message.role == "user" for message in messages):
            raise ValueError("Messages must include a user prompt")
        model = self.settings.llm_model
        if model.lower().endswith((":cloud", "-cloud")):
            raise LLMError("Cloud models are disabled")
        try:
            async with asyncio.timeout(self.settings.timeout_seconds):
                async with httpx.AsyncClient(
                    base_url=self.settings.llm_base_url,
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
                    response = await client.post("/api/chat", json={
                        "model": model,
                        "messages": [asdict(message) for message in messages],
                        "stream": False,
                        "options": {"num_predict": 256, "temperature": 0.2},
                    })
                    response.raise_for_status()
                    data = response.json()
                    reply = data["message"]["content"]
                    if data.get("done") is not True or not isinstance(reply, str) or not reply.strip():
                        raise LLMError("Ollama returned an incomplete or empty reply")
                    return reply.strip()
        except (TimeoutError, httpx.TimeoutException):
            raise LLMError("Ollama request timed out") from None
        except httpx.HTTPStatusError as error:
            raise LLMError(f"Ollama returned HTTP {error.response.status_code}") from None
        except httpx.RequestError:
            raise LLMError("Cannot connect to local Ollama") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise LLMError("Ollama returned an invalid response") from None
