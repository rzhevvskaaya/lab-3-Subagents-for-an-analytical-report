"""LLM access layer.

The agent loop works with OpenAI-style message dicts and tool schemas. The
production backend wraps LangChain's ChatOpenAI pointed at DeepSeek's
OpenAI-compatible endpoint; tests use a scripted backend with the same interface.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from .config import Settings


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]
    parse_error: str | None = None  # set when the model produced invalid JSON arguments


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] | None = None


class ChatBackend(Protocol):
    name: str

    def invoke(self, messages: list[dict], tools: list[dict]) -> LLMResponse: ...


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # content blocks
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
        return "".join(parts)
    return "" if content is None else str(content)


class LangChainChatBackend:
    """ChatOpenAI (langchain-openai) configured for DeepSeek or any OpenAI-compatible API."""

    def __init__(self, settings: Settings):
        if not settings.llm_api_key:
            raise RuntimeError(
                "LLM API key is not set. Export DEEPSEEK_API_KEY (or LLM_API_KEY)."
            )
        from langchain_openai import ChatOpenAI

        kwargs: dict[str, Any] = dict(
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            base_url=settings.llm_base_url,
            temperature=settings.llm_temperature,
            timeout=settings.llm_timeout,
            max_retries=2,
        )
        if settings.llm_max_tokens:
            kwargs["max_tokens"] = settings.llm_max_tokens
        if settings.llm_thinking in ("enabled", "disabled"):
            kwargs["extra_body"] = {"thinking": {"type": settings.llm_thinking}}
        self._model = ChatOpenAI(**kwargs)
        self.name = f"langchain-openai:{settings.llm_model}@{settings.llm_base_url}"

    @staticmethod
    def _to_langchain(messages: list[dict]):
        from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

        out = []
        for m in messages:
            role = m["role"]
            if role == "system":
                out.append(SystemMessage(content=m["content"]))
            elif role == "user":
                out.append(HumanMessage(content=m["content"]))
            elif role == "assistant":
                calls = [
                    {"name": tc["name"], "args": tc["args"], "id": tc["id"], "type": "tool_call"}
                    for tc in m.get("tool_calls", [])
                ]
                out.append(AIMessage(content=m.get("content") or "", tool_calls=calls))
            elif role == "tool":
                out.append(ToolMessage(content=m["content"], tool_call_id=m["tool_call_id"]))
            else:  # pragma: no cover
                raise ValueError(f"unknown role {role}")
        return out

    def invoke(self, messages: list[dict], tools: list[dict]) -> LLMResponse:
        runnable = self._model.bind_tools(tools) if tools else self._model
        ai = runnable.invoke(self._to_langchain(messages))
        calls = [
            ToolCall(id=tc.get("id") or f"call_{uuid.uuid4().hex[:10]}", name=tc["name"], args=tc.get("args") or {})
            for tc in (ai.tool_calls or [])
        ]
        for bad in getattr(ai, "invalid_tool_calls", None) or []:
            calls.append(
                ToolCall(
                    id=bad.get("id") or f"call_{uuid.uuid4().hex[:10]}",
                    name=bad.get("name") or "unknown",
                    args={},
                    parse_error=f"{bad.get('error')}; raw args: {str(bad.get('args'))[:300]}",
                )
            )
        return LLMResponse(
            content=_text_of(ai.content),
            tool_calls=calls,
            usage=getattr(ai, "usage_metadata", None),
        )


class ScriptedBackend:
    """Deterministic backend for offline tests: a policy function decides each reply."""

    def __init__(self, policy: Callable[[list[dict], list[dict]], LLMResponse], name: str = "scripted"):
        self._policy = policy
        self.name = name

    def invoke(self, messages: list[dict], tools: list[dict]) -> LLMResponse:
        return self._policy(messages, tools)


def make_backend(settings: Settings) -> ChatBackend:
    return LangChainChatBackend(settings)


def dumps(obj: Any, limit: int = 14000) -> str:
    """Serialize a tool result for the model's context, keeping it bounded."""
    text = json.dumps(obj, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[:limit] + f' ... [truncated {len(text) - limit} chars]"'
    return text
