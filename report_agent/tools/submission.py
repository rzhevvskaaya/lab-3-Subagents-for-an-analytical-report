"""Terminal "submit" tools: the structured results subagents return to the main agent.

Submissions are validated against what the program actually did in this run:
- analysis numbers must come from data-tool outputs, chart paths must exist;
- research facts must cite URLs returned by web_search / fetch_page.
A first invalid submission is rejected with the reason; a repeated one is accepted
with the problems attached, so a subagent cannot loop forever.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field

from ..context import RunContext
from ..runtime import Tool, ToolRejected


def number_supported(value: float, pool: set[float]) -> bool:
    v = abs(value)
    tol = max(0.051, 0.006 * v)  # accepts rounding to 1 decimal / ~0.5 % relative
    return any(abs(v - p) <= tol for p in pool)


# --------------------------------------------------------------------- analysis
class Metric(BaseModel):
    statement: str = Field(description="One-sentence finding, e.g. 'Coal share in Germany fell by 17.6 pp'")
    value: float | None = Field(None, description="The key number as returned by a calculation tool")
    unit: str | None = None
    period: str = Field(description="e.g. '2010-2023' or '2022'")
    group: str = Field(description="Country / category the metric relates to")


class ChartRef(BaseModel):
    path: str = Field(description="Path exactly as returned by a chart tool, e.g. charts/x.png")
    title: str
    explanation: str = Field(description="What the chart shows and what to notice")


class AnalysisSubmission(BaseModel):
    data_description: str = Field(description="Dataset examined: file, countries, years, columns, units, source, download date")
    calculations_performed: list[str]
    key_metrics: list[Metric]
    findings: list[str] = Field(description="Analytical conclusions referencing periods/groups")
    charts: list[ChartRef]
    limitations: list[str]
    open_questions: list[str] = Field(description="Questions needing external information (for web research)")


# --------------------------------------------------------------------- research
class Fact(BaseModel):
    fact: str
    relevance: str = Field(description="Why this matters for the report / which data pattern it may explain")
    period: str = Field(description="Period the fact refers to, e.g. '2011' or '2014-2017'")
    source_url: str = Field(description="URL returned by web_search or fetch_page")
    source_title: str
    published_date: str | None = None


class ResearchSubmission(BaseModel):
    queries_used: list[str]
    facts: list[Fact] = Field(max_length=14, description="At most 14 facts, each 1-2 sentences")
    hypotheses: list[str] = Field(description="Possible explanations of data patterns, phrased as hypotheses")
    unverified: list[str] = Field(description="Information that could not be found or verified")


class SubmissionToolkit:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self._rejections = {"analysis": 0, "research": 0}

    def submit_analysis(self, a: AnalysisSubmission) -> dict:
        problems = []
        for ch in a.charts:
            if ch.path not in self.ctx.charts:
                problems.append(f"chart path not produced by a chart tool: {ch.path}")
        kinds = {self.ctx.charts[c.path]["kind"].split(" ")[0] for c in a.charts if c.path in self.ctx.charts}
        if self.ctx.charts and len(kinds) < 2:
            problems.append("at least two charts of different types are required (e.g. line + bar)")
        for m in a.key_metrics:
            if m.value is not None and not number_supported(m.value, self.ctx.computed_numbers):
                problems.append(f"value {m.value} ('{m.statement[:60]}') was not returned by any calculation tool")
        from .report_tools import unsupported_numbers  # same check as for the final report
        texts = [m.statement for m in a.key_metrics] + a.findings + [c.explanation for c in a.charts]
        bad = unsupported_numbers(self.ctx, "\n".join(texts), external=False)
        if bad:
            problems.append(f"numbers in the text not produced by any tool: {bad[:15]}. Compute them with a tool "
                            "(e.g. derived_metrics for sums, spreads, ratios, HHI) or remove them")
        if problems and self._rejections["analysis"] == 0:
            self._rejections["analysis"] += 1
            raise ToolRejected("Submission rejected, fix and resubmit: " + "; ".join(problems))
        result = a.model_dump()
        result["validation_problems"] = problems
        for ch in result["charts"]:
            meta = self.ctx.charts.get(ch["path"])
            ch["kind"] = meta["kind"] if meta else "unknown"
        return {"status": "accepted", "accepted_result": result}

    def submit_research(self, a: ResearchSubmission) -> dict:
        problems = []
        for f in a.facts:
            if not self.ctx.has_source(f.source_url):
                problems.append(f"URL not returned by web_search/fetch_page: {f.source_url}")
        distinct = {self.ctx.normalize_url(f.source_url) for f in a.facts}
        search_down = self.ctx.search_ok == 0 and self.ctx.search_failed > 0
        if len(distinct) < 3 and not search_down:
            problems.append(f"only {len(distinct)} distinct sources; at least 3 relevant sources are required")
        if problems and self._rejections["research"] == 0 and not search_down:
            self._rejections["research"] += 1
            raise ToolRejected("Submission rejected, fix and resubmit: " + "; ".join(problems))
        result = a.model_dump()
        for f in result["facts"]:
            src = self.ctx.sources.get(self.ctx.normalize_url(f["source_url"]), {})
            f["verified_by_fetch"] = bool(src.get("fetched"))  # set by the program, not the model
            f["published_date"] = f.get("published_date") or src.get("published_date")
            nums = re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", f["fact"])
            self.ctx.record_external(float(n.replace(",", "")) for n in nums)
        result["search_service_unavailable"] = search_down
        result["validation_problems"] = problems
        return {"status": "accepted", "accepted_result": result}

    def tools(self) -> list[Tool]:
        return [
            Tool("submit_analysis", "Return the final structured analysis to the main agent. Ends your session.",
                 AnalysisSubmission, self.submit_analysis, terminal=True),
            Tool("submit_research", "Return the final structured research result to the main agent. Ends your session.",
                 ResearchSubmission, self.submit_research, terminal=True),
        ]
