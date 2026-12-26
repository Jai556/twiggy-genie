"""Minimal OpenAI-compatible streaming chat client using `httpx`.

Works unchanged with Gemini, Groq, and OpenRouter — just set LLM_BASE_URL,
LLM_API_KEY, and LLM_MODEL in `.env`.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

USER_SAFE_UNAVAILABLE_MSG = (
    "Genie Assistant is temporarily unavailable. Please try again in a few minutes, "
    "or contact Twiggy Support if the issue persists."
)


class AssistantUnavailableError(RuntimeError):
    """Raised when the chat assistant cannot respond (details stay in server logs only)."""

    def __init__(self, public_message: str = USER_SAFE_UNAVAILABLE_MSG) -> None:
        super().__init__(public_message)
        self.public_message = public_message


@dataclass
class ToolCallChunk:
    id: str
    name: str
    arguments_text: str = ""

    def parsed_args(self) -> dict[str, Any]:
        if not self.arguments_text.strip():
            return {}
        data = json.loads(self.arguments_text)
        return data if isinstance(data, dict) else {}


@dataclass
class LLMStreamResult:
    content: str = ""
    tool_calls: list[ToolCallChunk] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


def estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    settings = get_settings()
    in_cost = (prompt_tokens / 1_000_000) * settings.llm_input_cost_per_1m
    out_cost = (completion_tokens / 1_000_000) * settings.llm_output_cost_per_1m
    return round(in_cost + out_cost, 6)


async def stream_chat_completion(
    *,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float = 0.2,
) -> AsyncIterator[tuple[str, Any]]:
    """Yield `("token", text)` deltas and finally `("result", LLMStreamResult)`."""
    settings = get_settings()
    if not settings.llm_api_key:
        logger.error("LLM_API_KEY is not configured; cannot serve Genie chat requests.")
        raise AssistantUnavailableError()

    url = f"{settings.llm_base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": temperature,
        # Cap output reservation so providers (e.g. OpenRouter) don't reject with 402
        # by defaulting to 65,536 reserved output tokens.
        "max_tokens": settings.llm_max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }

    result = LLMStreamResult()
    pending_calls: dict[int, ToolCallChunk] = {}

    async with httpx.AsyncClient(timeout=60.0) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                logger.error("Upstream LLM API error (%s): %s", resp.status_code, body[:500])
                raise AssistantUnavailableError()

            async for line in resp.aiter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    result.prompt_tokens = int(usage.get("prompt_tokens") or result.prompt_tokens)
                    result.completion_tokens = int(
                        usage.get("completion_tokens") or result.completion_tokens
                    )

                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}

                text_piece = delta.get("content")
                if text_piece:
                    result.content += text_piece
                    yield ("token", text_piece)

                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index", 0))
                    fn = tc.get("function") or {}
                    existing = pending_calls.get(idx)
                    if existing is None:
                        existing = ToolCallChunk(
                            id=tc.get("id") or f"call_{idx}",
                            name=fn.get("name") or "",
                            arguments_text="",
                        )
                        pending_calls[idx] = existing
                    else:
                        if tc.get("id"):
                            existing.id = tc["id"]
                        if fn.get("name"):
                            existing.name += fn["name"]
                    if fn.get("arguments"):
                        existing.arguments_text += fn["arguments"]

    result.tool_calls = [pending_calls[i] for i in sorted(pending_calls)]
    yield ("result", result)
