"""The Talker candidates, as plain text in and text out. No phone, no Pipecat."""

from __future__ import annotations

import json
import time
from typing import Protocol

import httpx
from anthropic import AsyncAnthropic

Message = dict[str, str]


class TextTalker(Protocol):
    name: str

    async def reply(self, system: str, messages: list[Message]) -> tuple[str, float]:
        """Returns the reply and the seconds until its first text arrived."""


def for_chat(messages: list[Message]) -> list[Message]:
    """Notes to the model ("developer") become user turns, and neighbors of one role merge."""
    merged: list[Message] = []
    for message in messages:
        role = "assistant" if message["role"] == "assistant" else "user"
        if merged and merged[-1]["role"] == role:
            merged[-1] = {
                "role": role,
                "content": merged[-1]["content"] + "\n" + message["content"],
            }
        else:
            merged.append({"role": role, "content": message["content"]})
    return merged


class AnthropicTalker:
    def __init__(self, *, api_key: str, model: str, max_tokens: int):
        self.name = model
        self._client = AsyncAnthropic(api_key=api_key)
        self._model, self._max_tokens = model, max_tokens

    async def reply(self, system: str, messages: list[Message]) -> tuple[str, float]:
        started, first, parts = time.monotonic(), None, []
        async with self._client.messages.stream(
            model=self._model,
            max_tokens=self._max_tokens,
            system=system,
            messages=for_chat(messages),
        ) as stream:
            async for text in stream.text_stream:
                first = first or time.monotonic() - started
                parts.append(text)
        return "".join(parts).strip(), first or time.monotonic() - started


class GroqTalker:
    """`openai/gpt-oss-120b` on Groq. A reasoning model: effort stays low, and the
    reasoning text is never part of the reply."""

    def __init__(self, *, api_key: str, model: str, max_tokens: int):
        self.name = model
        self._api_key, self._model, self._max_tokens = api_key, model, max_tokens

    async def reply(self, system: str, messages: list[Message]) -> tuple[str, float]:
        body = {
            "model": self._model,
            "messages": [{"role": "system", "content": system}, *for_chat(messages)],
            # Room for the reasoning as well as the spoken reply.
            "max_completion_tokens": self._max_tokens * 4,
            "reasoning_effort": "low",
            "stream": True,
        }
        started, first, parts = time.monotonic(), None, []
        async with (
            httpx.AsyncClient(timeout=60) as http,
            http.stream(
                "POST",
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response,
        ):
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                choices = json.loads(line[6:]).get("choices") or [{}]
                # Only `content` is spoken. Reasoning arrives under another key.
                text = (choices[0].get("delta") or {}).get("content")
                if text:
                    first = first or time.monotonic() - started
                    parts.append(text)
        return "".join(parts).strip(), first or time.monotonic() - started
