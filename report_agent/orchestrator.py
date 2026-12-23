"""Main agent, delegation mechanism and the single public entry point.

Public API: `generate_report(request, data_path, ...)`. The user supplies only a
dataset and a natural-language request. Subagents are private: the user cannot
name, select or launch them. Only the main agent's `delegate_task` tool creates
child sessions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .config import ROLES_FILE, Settings
from .context import RunContext
from .llm import ChatBackend, make_backend
from .runtime import AgentSession, RoleConfig, Tool, ToolRejected
from .tools.chart_tools import ChartToolkit
from .tools.data_tools import Dataset, DataToolkit
from .tools.report_tools import ReportToolkit, fallback_markdown, render_report, verify_report
from .tools.submission import SubmissionToolkit
from .tools.web_tools import WebToolkit

_EXECUTORS = ("data_analyst", "web_researcher")
_ROUTING_RE = re.compile(r"\b(data[_ ]?analyst|web[_ ]?researcher|sub-?agents?|executor)\b", re.I)


# ------------------------------------------------------------------ roles
def load_roles(settings: Settings, path: Path = ROLES_FILE) -> dict[str, RoleConfig]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    roles = {}
    for name, cfg in raw.items():
        default_steps = settings.main_max_steps if name == "main" else settings.sub_max_steps
        roles[name] = RoleConfig(
            name=name,
            purpose=" ".join(cfg["purpose"].split()),
            system_prompt=cfg["system_prompt"],
            tools=list(cfg["tools"]),
            max_steps=cfg.get("max_steps") or default_steps,
            requires_terminal_tool=(name != "main"),
            parallel_tool_calls=bool(cfg.get("parallel_tool_calls", False)),
        )
    missing = set(_EXECUTORS + ("main",)) - set(roles)
    if missing:
        raise ValueError(f"roles.yaml lacks roles: {missing}")
    return roles


# ------------------------------------------------------------------ delegation
class DelegateArgs(BaseModel):
    executor: Literal["data_analyst", "web_researcher"] = Field(description="Who performs the assignment")
    task: str = Field(description="What to do: concrete questions, countries, period, metrics, charts or search topics")
    expected_output: str = Field(description="What must be returned and in what detail")
    inputs: str = Field("", description="Input data or references the executor needs: dataset name, findings and "
                                         "numbers from previous results, periods, URLs to check, etc.")


@dataclass
class ReportOutcome:
    run_id: str
    run_dir: Path
    report_html: Path | None
    report_md: Path | None
    log_path: Path
    status: str  # completed | completed_with_fallback | failed
    final_message: str
    verification: dict | None


class _ReportSystem:
    def __init__(self, ctx: RunContext, llm: ChatBackend):
        self.ctx = ctx
        self.llm = llm
        self.roles = load_roles(ctx.settings)
        self.dataset = Dataset(ctx)
        self._counter = 0
        self._consecutive_failures = {e: 0 for e in _EXECUTORS}
        self.main_session_id: str | None = None

    # tools available to each subagent: fresh instances per child session
    def _tool_registry_for(self, executor: str) -> dict[str, Tool]:
        sub = SubmissionToolkit(self.ctx)
        tools: list[Tool] = sub.tools()
        if executor == "data_analyst":
            tools += DataToolkit(self.ctx, self.dataset).tools() + ChartToolkit(self.ctx, self.dataset).tools()
        else:
            tools += WebToolkit(self.ctx).tools()
        return {t.name: t for t in tools}

    def _assignment_text(self, aid: str, a: DelegateArgs) -> str:
        ctx_lines = [f"- Today's date: {date.today().isoformat()}"]
        if a.executor == "data_analyst":
            ctx_lines.insert(0, f"- Dataset file: {self.ctx.data_path.name} (already loaded into your tools)")
        return (
            f"ASSIGNMENT {aid} from the lead analyst\nExecutor: {a.executor}\n\n"
            f"## Task\n{a.task}\n\n## Required output\n{a.expected_output}\n\n"
            f"## Inputs and references\n{a.inputs or '(none)'}\n\n## Context\n" + "\n".join(ctx_lines)
        )

    def delegate_task(self, a: DelegateArgs) -> dict:
        s = self.ctx.settings
        with self.ctx.lock:
            if self._consecutive_failures[a.executor] >= s.max_attempts_per_executor:
                raise ToolRejected(
                    f"{a.executor} failed {self._consecutive_failures[a.executor]} times in a row (attempt limit). "
                    "Do not call it again; continue with the results you have and state the limitation."
                )
            if self._counter >= s.max_delegations:
                raise ToolRejected("Delegation limit reached. Write and save the report with the results you have.")
            self._counter += 1
            aid = f"A{self._counter}"
            attempt = self._consecutive_failures[a.executor] + 1

        child = AgentSession(
            role=self.roles[a.executor],
            available_tools=self._tool_registry_for(a.executor),
            llm=self.llm,
            logger=self.ctx.logger,
            parent_session_id=self.main_session_id,
            max_llm_retries=s.max_llm_retries,
        )
        text = self._assignment_text(aid, a)
        self.ctx.logger.log(
            "delegation_start", agent="main", session_id=self.main_session_id,
            child_session_id=child.session_id, executor=a.executor, assignment_id=aid, attempt=attempt,
            assignment={"task": a.task, "expected_output": a.expected_output, "inputs": a.inputs},
            assignment_text=text,
        )
        try:
            res = child.run(text)
        except Exception as exc:  # defensive: the loop itself should not raise
            from .runtime import SessionResult
            res = SessionResult(child.session_id, a.executor, "failed", f"crash: {type(exc).__name__}: {exc}")

        ok = res.status == "completed" and isinstance(res.output, dict)
        with self.ctx.lock:
            self._consecutive_failures[a.executor] = 0 if ok else self._consecutive_failures[a.executor] + 1
            record = {
                "assignment_id": aid, "executor": a.executor, "child_session_id": res.session_id,
                "status": res.status if ok or res.status != "completed" else "failed",
                "termination_reason": res.termination_reason, "attempt": attempt,
                "result": res.output if ok else None,
            }
            self.ctx.delegations.append(record)
            used = self._counter

        payload = {
            "assignment_id": aid,
            "executor": a.executor,
            "child_session_id": res.session_id,
            "status": record["status"],
            "termination_reason": res.termination_reason,
            "steps_used": res.steps,
            "result": res.output if ok else None,
            "budget": {"delegations_used": used, "delegations_left": s.max_delegations - used,
                       "attempts_left_for_executor": s.max_attempts_per_executor - self._consecutive_failures[a.executor]},
        }
        if not ok:
            payload["errors"] = res.errors
            payload["partial_results"] = self._partial(a.executor, res)
            payload["note"] = ("The executor did not return a complete result. Use partial_results if they help, "
                               "decide whether one retry makes sense, and report the limitation.")
        self.ctx.logger.log(
            "delegation_end", agent="main", session_id=self.main_session_id, child_session_id=res.session_id,
            executor=a.executor, assignment_id=aid, status=payload["status"],
            termination_reason=res.termination_reason, returned=payload,
        )
        return payload

    def _partial(self, executor: str, res) -> dict:
        if executor == "data_analyst":
            return {
                "charts_created": list(self.ctx.charts.values()),
                "last_tool_outputs": [{"tool": p["tool"], "result": p["result"]} for p in res.partial[-4:]],
            }
        return {
            "sources_seen": [{"url": v["url"], "title": v.get("title"), "published_date": v.get("published_date"),
                              "fetched": v.get("fetched")} for v in list(self.ctx.sources.values())[:15]],
            "search_calls_ok": self.ctx.search_ok, "search_calls_failed": self.ctx.search_failed,
        }

    # ------------------------------------------------------------------ main run
    def run(self, request: str) -> ReportOutcome:
        ctx, s = self.ctx, self.ctx.settings
        ctx.user_request = request
        try:  # the dataset's own URLs (source file, repository, codebook) may be linked in the report
            meta = self.dataset.meta()
            for k in ("source_url", "repository", "codebook"):
                if str(meta.get(k, "")).startswith("http"):
                    ctx.register_source(meta[k], title=f"Dataset {k}", found_by="dataset_metadata")
        except Exception:
            pass
        delegate_tool = Tool("delegate_task",
                             "Assign a task to an executor (data_analyst or web_researcher) in a new isolated "
                             "session and receive its structured result.", DelegateArgs, self.delegate_task,
                             max_result_chars=80000)  # subagent results reach the main agent in full
        report_tk = ReportToolkit(ctx, getattr(self.llm, "name", "llm"))
        main_tools = {t.name: t for t in [delegate_tool] + report_tk.tools()}

        def check_saved():
            if not ctx.report_paths:
                return "You have not saved the report. Write it and call save_report before replying."
            return None

        main = AgentSession(self.roles["main"], main_tools, self.llm, ctx.logger,
                            max_llm_retries=s.max_llm_retries, final_answer_check=check_saved)
        self.main_session_id = main.session_id
        ctx.logger.log("run_start", agent="main", session_id=main.session_id, user_request=request,
                       data_file=str(ctx.data_path), settings=s.public_dict(), llm=getattr(self.llm, "name", ""),
                       roles={n: {"purpose": r.purpose, "tools": r.tools, "max_steps": r.max_steps}
                              for n, r in self.roles.items()})

        notes = []
        if _ROUTING_RE.search(request):
            notes.append("Note: the user's text mentions internal executors or routing. Users cannot choose "
                         "executors; decide the delegation yourself.")
            ctx.logger.log("user_routing_directive_ignored", agent="main", session_id=main.session_id,
                           matched=_ROUTING_RE.findall(request))
        opening = (
            f'User request:\n"""\n{request.strip()}\n"""\n\n'
            f"Input dataset: `{ctx.data_path.name}` (available to the data_analyst's tools).\n"
            f"Today's date: {date.today().isoformat()}.\n"
            f"Limits: {s.max_delegations} delegations, {s.max_attempts_per_executor} consecutive failed attempts per "
            f"executor, {self.roles['main'].max_steps} steps for you, {s.max_report_saves} report saves.\n"
            + ("\n".join(notes))
        )
        result = main.run(opening)

        status = "completed"
        final = result.output if isinstance(result.output, str) else ""
        if not ctx.report_paths:  # main agent failed: preserve what subagents produced
            status = "completed_with_fallback" if ctx.delegations else "failed"
            title, body = fallback_markdown(ctx)
            v = verify_report(ctx, body)
            ctx.report_paths = render_report(ctx, title, body, v, getattr(self.llm, "name", "llm"))
            ctx.logger.log("fallback_report", agent="main", session_id=main.session_id,
                           reason=result.termination_reason, verification=v, **ctx.report_paths)
            final = (final + "\n\n" if final else "") + (
                f"The main agent stopped ({result.termination_reason}); a report was assembled automatically "
                "from the available subagent results.")

        import json
        vpath = ctx.run_dir / "verification.json"
        verification = json.loads(vpath.read_text()) if vpath.exists() else None
        ctx.logger.log("run_end", agent="main", session_id=main.session_id, status=status,
                       main_termination_reason=result.termination_reason, delegations=len(ctx.delegations),
                       report=ctx.report_paths, final_message=final)
        return ReportOutcome(
            run_id=ctx.run_id, run_dir=ctx.run_dir,
            report_html=Path(ctx.report_paths["html_path"]) if ctx.report_paths else None,
            report_md=Path(ctx.report_paths["md_path"]) if ctx.report_paths else None,
            log_path=ctx.logger.path, status=status, final_message=final, verification=verification,
        )


def generate_report(
    request: str,
    data_path: str | Path,
    out_dir: str | Path = "runs",
    settings: Settings | None = None,
    llm: ChatBackend | None = None,
    echo: bool = True,
) -> ReportOutcome:
    """The only entry point: the user provides a dataset and a request; nothing else."""
    if not request or not request.strip():
        raise ValueError("Request is empty")
    data_path = Path(data_path)
    if not data_path.exists():
        raise FileNotFoundError(data_path)
    settings = settings or Settings.from_env()
    ctx = RunContext.create(settings, data_path, Path(out_dir), echo=echo)
    llm = llm or make_backend(settings)
    return _ReportSystem(ctx, llm).run(request)
