"""Checks the LangChain backend's message conversion and response parsing with stub classes
(so it runs without langchain installed). With langchain installed, the real classes are used."""
import sys
import types
from dataclasses import dataclass, field

from report_agent.config import Settings
from report_agent.llm import LangChainChatBackend


def _install_stubs(monkeypatch, captured):
    try:
        import langchain_core.messages  # noqa: F401
        import langchain_openai  # noqa: F401
        real = True
    except ImportError:
        real = False

    @dataclass
    class Msg:
        content: str = ""
        tool_calls: list = field(default_factory=list)
        tool_call_id: str | None = None

    msgs = types.ModuleType("langchain_core.messages")
    for n in ("AIMessage", "HumanMessage", "SystemMessage", "ToolMessage"):
        setattr(msgs, n, type(n, (Msg,), {}))

    class FakeChat:
        def __init__(self, **kw):
            captured["init"] = kw

        def bind_tools(self, tools):
            captured["tools"] = tools
            return self

        def invoke(self, messages):
            captured["messages"] = messages
            return types.SimpleNamespace(
                content=[{"type": "text", "text": "ok"}],
                tool_calls=[{"name": "describe_dataset", "args": {}, "id": "call_1"}],
                invalid_tool_calls=[{"name": "get_series", "args": "{bad", "id": "call_2", "error": "JSON"}],
                usage_metadata={"input_tokens": 10},
            )

    openai_mod = types.ModuleType("langchain_openai")
    openai_mod.ChatOpenAI = FakeChat
    if not real:
        monkeypatch.setitem(sys.modules, "langchain_core", types.ModuleType("langchain_core"))
    monkeypatch.setitem(sys.modules, "langchain_core.messages", msgs)
    monkeypatch.setitem(sys.modules, "langchain_openai", openai_mod)


def test_adapter(monkeypatch):
    captured = {}
    _install_stubs(monkeypatch, captured)
    b = LangChainChatBackend(Settings(llm_api_key="k"))
    assert captured["init"]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert captured["init"]["base_url"] == "https://api.deepseek.com"
    history = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c0", "name": "t", "args": {"a": 1}}]},
        {"role": "tool", "tool_call_id": "c0", "content": "{}"},
    ]
    r = b.invoke(history, [{"type": "function", "function": {"name": "t"}}])
    kinds = [type(m).__name__ for m in captured["messages"]]
    assert kinds == ["SystemMessage", "HumanMessage", "AIMessage", "ToolMessage"]
    assert captured["messages"][2].tool_calls[0]["args"] == {"a": 1}
    assert r.content == "ok"
    assert r.tool_calls[0].name == "describe_dataset"
    assert r.tool_calls[1].parse_error and "JSON" in r.tool_calls[1].parse_error
