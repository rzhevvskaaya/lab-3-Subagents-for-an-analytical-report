"""Generic agent session: one isolated context, an allow-listed tool set, a step limit.

Each call of a subagent creates a new AgentSession, so a child sees only its own
system prompt and the assignment text, never the parent's conversation.
"""
from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from .llm import ChatBackend, LLMResponse, ToolCall, dumps
from .logging_utils import RunLogger


# --------------------------------------------------------------------------- tools
def _inline_refs(schema: dict) -> dict:
    """Inline $defs/$ref and drop titles: simpler schemas work better with most APIs."""
    defs = schema.get("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].split("/")[-1]
                return resolve(copy.deepcopy(defs[name]))
            return {k: resolve(v) for k, v in node.items() if k not in ("title", "$defs")}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)


@dataclass
class Tool:
    name: str
    description: str
    args_model: type[BaseModel]
    func: Callable[[BaseModel], Any]
    terminal: bool = False  # a successful call finishes the session (submit_* tools)
    max_result_chars: int = 14000  # how much of the result enters the model's context

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": _inline_refs(self.args_model.model_json_schema()),
            },
        }


class ToolRejected(Exception):
    """Raised by a tool to reject the call with a message for the model (not a crash)."""


# --------------------------------------------------------------------------- roles
@dataclass
class RoleConfig:
    name: str
    purpose: str
    system_prompt: str
    tools: list[str]
    max_steps: int
    requires_terminal_tool: bool = True
    parallel_tool_calls: bool = False


@dataclass
class SessionResult:
    session_id: str
    agent: str
    status: str  # completed | failed | step_limit
    termination_reason: str
    output: Any = None
    steps: int = 0
    tool_calls: int = 0
    errors: list[str] = field(default_factory=list)
    partial: list[dict] = field(default_factory=list)  # successful tool outputs, for recovery


# --------------------------------------------------------------------------- session
class AgentSession:
    def __init__(
        self,
        role: RoleConfig,
        available_tools: dict[str, Tool],
        llm: ChatBackend,
        logger: RunLogger,
        parent_session_id: str | None = None,
        max_llm_retries: int = 2,
        final_answer_check: Callable[[], str | None] | None = None,
    ):
        # final_answer_check: called when the model answers without tool calls; a returned
        # string is sent back as a reminder (e.g. "save the report first"), None accepts.
        self.final_answer_check = final_answer_check
        # Tool availability check, part 1: the role may only get tools that exist.
        missing = [t for t in role.tools if t not in available_tools]
        if missing:
            raise ValueError(f"Role {role.name} references unknown tools: {missing}")
        self.role = role
        self.tools = {name: available_tools[name] for name in role.tools}
        self.llm = llm
        self.logger = logger
        self.parent_session_id = parent_session_id
        self.session_id = RunLogger.new_session_id(role.name)
        self.max_llm_retries = max_llm_retries
        self.messages: list[dict] = []
        self._partial: list[dict] = []
        self._errors: list[str] = []
        self._tool_calls = 0

    # -- logging helper
    def _log(self, event: str, **data):
        self.logger.log(
            event,
            agent=self.role.name,
            session_id=self.session_id,
            parent_session_id=self.parent_session_id,
            **data,
        )

    # -- main loop
    def run(self, user_message: str) -> SessionResult:
        self.messages = [
            {"role": "system", "content": self.role.system_prompt},
            {"role": "user", "content": user_message},
        ]
        schemas = [t.schema() for t in self.tools.values()]
        self._log(
            "session_start",
            tools=list(self.tools),
            max_steps=self.role.max_steps,
            input_message=user_message,
        )
        nudges = 0
        step = 0
        for step in range(1, self.role.max_steps + 1):
            remaining = self.role.max_steps - step
            resp = self._call_llm(schemas, step)
            if resp is None:
                return self._finish("failed", "llm_error", step=step)

            self.messages.append(
                {
                    "role": "assistant",
                    "content": resp.content,
                    "tool_calls": [{"id": c.id, "name": c.name, "args": c.args} for c in resp.tool_calls],
                }
            )

            if not resp.tool_calls:
                if not self.role.requires_terminal_tool:
                    reminder = self.final_answer_check() if self.final_answer_check else None
                    if reminder and nudges < 2:
                        nudges += 1
                        self._log("reminder", text=reminder)
                        self.messages.append({"role": "user", "content": f"[system] {reminder}"})
                        continue
                    return self._finish("completed", "final_answer", output=resp.content, step=step)
                nudges += 1
                if nudges > 2:
                    return self._finish("failed", "no_terminal_tool_call", output=resp.content, step=step)
                terminal = [n for n, t in self.tools.items() if t.terminal]
                self.messages.append(
                    {
                        "role": "user",
                        "content": f"[system] You must finish by calling {terminal}. Do it now.",
                    }
                )
                continue

            finished, output = self._run_tool_calls(resp.tool_calls)
            if finished:
                return self._finish("completed", "terminal_tool_called", output=output, step=step)

            if 0 < remaining <= 2:
                terminal = [n for n, t in self.tools.items() if t.terminal]
                hint = (
                    f"[system] Step budget: {remaining} step(s) left. "
                    + (f"Call {terminal} now with what you have." if terminal else "Wrap up now.")
                )
                self.messages.append({"role": "user", "content": hint})

        return self._finish("step_limit", "max_steps_reached", step=step)

    def _call_llm(self, schemas: list[dict], step: int) -> LLMResponse | None:
        for attempt in range(1, self.max_llm_retries + 2):
            try:
                resp = self.llm.invoke(self.messages, schemas)
                self._log(
                    "llm_response",
                    step=step,
                    content=resp.content,
                    tool_calls=[{"name": c.name, "args": c.args} for c in resp.tool_calls],
                    usage=resp.usage,
                )
                return resp
            except Exception as exc:  # network/API errors
                msg = f"{type(exc).__name__}: {exc}"
                self._errors.append(msg)
                self._log("llm_error", step=step, attempt=attempt, error=msg)
        return None

    def _run_tool_calls(self, calls: list[ToolCall]) -> tuple[bool, Any]:
        if self.role.parallel_tool_calls and len(calls) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
                results = list(pool.map(self._execute, calls))
        else:
            results = [self._execute(c) for c in calls]

        finished, output = False, None
        for call, (payload, is_terminal_ok) in zip(calls, results):
            limit = self.tools[call.name].max_result_chars if call.name in self.tools else 14000
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": dumps(payload, limit)})
            if is_terminal_ok:
                finished, output = True, payload.get("accepted_result", payload)
        return finished, output

    def _execute(self, call: ToolCall) -> tuple[dict, bool]:
        try:
            return self._execute_inner(call)
        except Exception as exc:
            err = f"internal error while running {call.name}: {type(exc).__name__}: {exc}"
            self._errors.append(err)
            try:
                self._log("tool_error", tool=call.name, error=err)
            except Exception:
                pass
            return {"error": err}, False

    def _execute_inner(self, call: ToolCall) -> tuple[dict, bool]:
        self._tool_calls += 1
        self._log("tool_call", tool=call.name, tool_call_id=call.id, args=call.args)

        # Tool availability check, part 2: at run time, against this role's allow-list.
        if call.name not in self.tools:
            err = (
                f"Tool '{call.name}' is not available to role '{self.role.name}'. "
                f"Available tools: {sorted(self.tools)}"
            )
            self._log("tool_denied", tool=call.name, error=err)
            return {"error": err}, False
        if call.parse_error:
            err = (f"Invalid JSON arguments: {call.parse_error[:300]}. If the arguments were long they were "
                   "probably cut off by the output-length limit: split the content into several smaller calls.")
            self._log("tool_error", tool=call.name, error=err)
            return {"error": err}, False

        tool = self.tools[call.name]
        try:
            args = tool.args_model.model_validate(call.args)
        except ValidationError as exc:
            err = f"Argument validation failed: {exc.errors(include_url=False)}"
            self._log("tool_error", tool=call.name, error=err)
            return {"error": err}, False

        try:
            result = tool.func(args)
        except ToolRejected as exc:
            self._log("tool_result", tool=call.name, status="rejected", result=str(exc))
            return {"error": str(exc)}, False
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            self._errors.append(f"{call.name}: {err}")
            self._log("tool_error", tool=call.name, error=err)
            return {"error": err, "hint": "Adjust arguments or continue with other tools."}, False

        payload = result if isinstance(result, dict) else {"result": result}
        self._log("tool_result", tool=call.name, status="ok", result=payload)
        if not tool.terminal:
            self._partial.append({"tool": call.name, "args": call.args, "result": payload})
        return payload, tool.terminal

    def _finish(self, status: str, reason: str, output: Any = None, step: int = 0) -> SessionResult:
        res = SessionResult(
            session_id=self.session_id,
            agent=self.role.name,
            status=status,
            termination_reason=reason,
            output=output,
            steps=step,
            tool_calls=self._tool_calls,
            errors=self._errors[-10:],
            partial=self._partial[-8:],
        )
        self._log(
            "session_end",
            status=status,
            termination_reason=reason,
            steps=step,
            tool_calls=self._tool_calls,
            errors=res.errors,
            output=output if isinstance(output, (dict, str)) else json.dumps(output, default=str),
        )
        return res
