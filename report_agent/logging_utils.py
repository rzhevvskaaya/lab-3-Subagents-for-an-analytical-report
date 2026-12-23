"""Structured JSONL delegation log.

Every record carries run_id, session_id, parent_session_id and agent, so the
parent/child tree of sessions can be reconstructed (see scripts/summarize_log.py).
"""
from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_FIELD_CHARS = 6000  # long tool outputs (web pages) are truncated in the log


def _truncate(value: Any, limit: int = MAX_FIELD_CHARS) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"... [truncated {len(value) - limit} chars]"
    if isinstance(value, dict):
        return {k: _truncate(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v, limit) for v in value]
    return value


class RunLogger:
    def __init__(self, run_dir: Path, run_id: str, echo: bool = True):
        self.run_id = run_id
        self.path = Path(run_dir) / "delegation_log.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.echo = echo
        self._lock = threading.Lock()

    @staticmethod
    def new_session_id(agent: str) -> str:
        return f"{agent}-{uuid.uuid4().hex[:8]}"

    def log(
        self,
        event: str,
        *,
        agent: str,
        session_id: str | None,
        parent_session_id: str | None = None,
        **data: Any,
    ) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "event": event,
            "agent": agent,
            "session_id": session_id,
            "parent_session_id": parent_session_id,
            **_truncate(data),
        }
        line = json.dumps(record, ensure_ascii=False, default=str)
        # characters that some readers (str.splitlines) treat as line breaks must stay escaped in JSONL
        line = line.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").replace("\x85", "\\u0085")
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            if self.echo:
                self._echo(self._console_line(record))

    @staticmethod
    def _echo(text: str) -> None:
        try:
            print(text, file=sys.stderr, flush=True)
        except UnicodeEncodeError:
            enc = getattr(sys.stderr, "encoding", None) or "ascii"
            print(text.encode(enc, errors="replace").decode(enc, errors="replace"), file=sys.stderr, flush=True)
        except Exception:
            pass  # the console is a convenience; the JSONL file is the real log

    @staticmethod
    def _console_line(r: dict) -> str:
        ev = r["event"]
        who = f"[{r['agent']}:{(r.get('session_id') or '-')[-8:]}]"
        if ev == "tool_call":
            args = json.dumps(r.get("args", {}), ensure_ascii=False, default=str)
            return f"{who} -> {r.get('tool')}({args[:160]})"
        if ev == "tool_result":
            return f"{who} <- {r.get('tool')}: {r.get('status')}"
        if ev in ("tool_denied", "tool_error"):
            return f"{who} !! {ev}: {r.get('tool')} {str(r.get('error', ''))[:160]}"
        if ev == "delegation_start":
            return f"{who} => delegate to {r.get('executor')} (child {r.get('child_session_id')})"
        if ev == "delegation_end":
            return (
                f"{who} <= {r.get('executor')} finished: {r.get('status')} "
                f"({r.get('termination_reason')})"
            )
        if ev == "session_end":
            return f"{who} session end: {r.get('status')} ({r.get('termination_reason')})"
        if ev == "llm_response":
            txt = (r.get("content") or "").replace("\n", " ")
            return f"{who} llm step {r.get('step')}: {len(r.get('tool_calls') or [])} tool call(s) {txt[:100]}"
        return f"{who} {ev}"
