"""Report verification and rendering (HTML with embedded images + Markdown copy)."""
from __future__ import annotations

import base64
import html
import json
import re
from datetime import datetime
from pathlib import Path

import markdown as md
from pydantic import BaseModel, Field

from ..context import RunContext
from ..runtime import Tool, ToolRejected
from .submission import number_supported

IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\((https?://[^)\s]+)\)|<(https?://[^>\s]+)>|(?<![(<\"'])\b(https?://[^\s)<>\]]+)")
NUM_RE = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%| ?pp| ?TWh| percentage points)?")

REQUIRED_SECTIONS = {
    "summary": ["summary", "key findings"],
    "data / dataset": ["data", "dataset"],
    "analysis": ["analysis"],
    "external information": ["external", "context", "background", "research"],
    "discussion": ["discussion", "interpretation", "relationship"],
    "conclusions": ["conclusion"],
    "limitations": ["limitation"],
    "sources": ["sources", "references"],
}


# ------------------------------------------------------------------ verification
def _strip_for_numbers(text: str) -> str:
    text = IMG_RE.sub(" ", text)
    text = re.sub(r"`[^`]*`", " ", text)  # inline code: file names, hashes
    text = re.sub(r"\b(?:SHA|MD|UTF|ISO|CO|PM|NO|SO)[- ]?\d+\b", " ", text, flags=re.I)  # names, not quantities
    text = re.sub(r"\]\([^)]*\)", "]", text)  # link targets
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?", " ", text)  # ISO dates/times
    text = re.sub(r"\b\d{1,2}:\d{2}\b", " ", text)  # clock times
    text = re.sub(r"\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}\b", " ", text)
    # drop the sources section: titles/dates of references are not claims
    m = re.search(r"^#{1,3}\s*(sources|references)\b.*$", text, flags=re.I | re.M)
    if m:
        text = text[: m.start()]
    text = re.sub(r"^\s*\d+[.)]\s", " ", text, flags=re.M)  # ordered-list markers
    text = re.sub(r"^#+.*$", " ", text, flags=re.M)  # headings
    return text


def unsupported_numbers(ctx: RunContext, text: str, external: bool = True) -> list[str]:
    allowed_literals = set(re.findall(r"\d+(?:\.\d+)?", ctx.user_request))
    pool = ctx.computed_numbers | ctx.external_numbers if external else ctx.computed_numbers
    bad = []
    for m in NUM_RE.finditer(_strip_for_numbers(text)):
        raw = m.group(1) + (m.group(2) or "")
        val = float(raw.replace(",", ""))
        unit = (m.group(3) or "").strip()
        is_int = m.group(2) is None
        if is_int and 1900 <= val <= 2100 and not unit:
            continue  # years
        if is_int and val <= 12 and not unit:
            continue  # small counts ("three countries", "2 charts")
        if raw in allowed_literals:
            continue
        if not number_supported(val, pool):
            bad.append(raw + (unit and f" {unit}"))
    return sorted(set(bad))


def verify_report(ctx: RunContext, body: str) -> dict:
    issues: list[str] = []
    warnings: list[str] = []

    # charts
    referenced = [p for _, p in IMG_RE.findall(body)]
    for p in referenced:
        if p not in ctx.charts or not (ctx.run_dir / p).exists():
            issues.append(f"image path does not exist / was not produced by the analyst: {p}")
    embedded_kinds = {ctx.charts[p]["kind"].split(" ")[0] for p in referenced if p in ctx.charts}
    if ctx.charts and len(embedded_kinds) < 2:
        issues.append("embed at least two charts of different types")
    not_used = [p for p in ctx.charts if p not in referenced]
    if not_used:
        warnings.append(f"charts produced but not embedded: {not_used}")

    # links
    urls = set()
    for g in LINK_RE.findall(body):
        for u in g:
            if u:
                urls.add(u.rstrip(".,;"))
    unknown = sorted(u for u in urls if not ctx.has_source(u))
    if unknown:
        issues.append(f"links not returned by web research: {unknown}")
    if ctx.search_ok and len(urls) < 3:
        warnings.append(f"only {len(urls)} source links in report (>=3 expected)")

    # numbers
    bad_nums = unsupported_numbers(ctx, body)
    if bad_nums:
        issues.append(
            "numbers not found in any calculation or source fact (recompute via data_analyst, quote exactly, "
            f"or remove): {bad_nums[:25]}"
        )

    # structure
    headings = " ".join(re.findall(r"^#{1,4}\s*(.+)$", body, flags=re.M)).lower()
    missing = [name for name, keys in REQUIRED_SECTIONS.items() if not any(k in headings for k in keys)]
    if missing:
        issues.append(f"missing report sections: {missing}")

    return {
        "ok": not issues,
        "issues": issues,
        "warnings": warnings,
        "n_numbers_checked": len(list(NUM_RE.finditer(_strip_for_numbers(body)))),
        "n_links": len(urls),
        "n_images": len(referenced),
    }


# ------------------------------------------------------------------ rendering
CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:920px;margin:40px auto;
padding:0 24px;color:#191919;line-height:1.6;background:#fff}
h1{font-size:2em;line-height:1.2;margin-bottom:.2em}h2{margin-top:1.8em;border-bottom:1px solid #e6e6e6;padding-bottom:.2em}
table{border-collapse:collapse;margin:1em 0;font-size:.92em;font-variant-numeric:tabular-nums}
th,td{border:1px solid #ddd;padding:6px 10px;text-align:left}th{background:#f6f6f6}
img{max-width:100%;height:auto;display:block;margin:1em auto;border:1px solid #eee}
figure{margin:1.5em 0}figcaption{color:#666;font-size:.9em;text-align:center}
.meta{color:#666;font-size:.88em;border:1px solid #e6e6e6;background:#fafafa;padding:10px 14px;border-radius:6px}
.verify{font-size:.85em;color:#666;margin-top:3em;border-top:1px solid #e6e6e6;padding-top:1em}
code{background:#f3f3f3;padding:1px 4px;border-radius:3px}
"""


def _embed_images(html_text: str, run_dir: Path) -> str:
    def repl(m):
        src = m.group(1)
        p = run_dir / src
        if p.exists():
            mime = "image/svg+xml" if p.suffix == ".svg" else "image/png"
            data = base64.b64encode(p.read_bytes()).decode()
            return f'src="data:{mime};base64,{data}"'
        return m.group(0)

    return re.sub(r'src="([^"]+)"', repl, html_text)


def _figures(body: str) -> str:
    """Turn standalone image lines into <figure> blocks with captions."""
    def repl(m):
        alt, src = m.group(1), m.group(2)
        return (f'\n<figure><img src="{html.escape(src)}" alt="{html.escape(alt)}">'
                f"<figcaption>{html.escape(alt)}</figcaption></figure>\n")

    return re.sub(r"^\s*!\[([^\]]*)\]\(([^)\s]+)\)\s*$", repl, body, flags=re.M)


def render_report(ctx: RunContext, title: str, body: str, verification: dict, model_name: str) -> dict:
    out = ctx.run_dir
    meta = (f"Generated {datetime.now():%Y-%m-%d %H:%M} by the report agent · run <code>{ctx.run_id}</code> · "
            f"model <code>{html.escape(model_name)}</code> · input <code>{html.escape(ctx.data_path.name)}</code>")
    body_html = md.markdown(_figures(body), extensions=["tables", "fenced_code", "sane_lists"])
    body_html = _embed_images(body_html, out)
    vtxt = "passed" if verification["ok"] else "issues: " + html.escape("; ".join(verification["issues"]))
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head><body>
<h1>{html.escape(title)}</h1>
<p class="meta">{meta}</p>
{body_html}
<div class="verify">Automatic verification: {vtxt}. Checked {verification['n_numbers_checked']} numbers,
{verification['n_links']} links, {verification['n_images']} embedded charts against the run log.</div>
</body></html>"""
    html_path = out / "report.html"
    html_path.write_text(page, encoding="utf-8")
    md_path = out / "report.md"
    md_path.write_text(f"# {title}\n\n_{re.sub('<[^>]+>', '', meta)}_\n\n{body}\n", encoding="utf-8")
    (out / "verification.json").write_text(json.dumps(verification, indent=2), encoding="utf-8")
    return {"html_path": str(html_path), "md_path": str(md_path)}


# ------------------------------------------------------------------ main-agent tool
class WriteSectionArgs(BaseModel):
    order: int = Field(description="Position of the section in the report (1, 2, 3, ...)")
    heading: str = Field(description="H2 heading, e.g. 'Data analysis'")
    markdown: str = Field(
        description="Section body in Markdown, without the heading. Embed charts with "
        "![caption](charts/<file>.png) using paths exactly as returned by the analyst. "
        "Use [title](url) links only for URLs returned by the researcher."
    )


class SaveReportArgs(BaseModel):
    title: str
    markdown_body: str = Field(
        "", description="Leave empty to assemble the report from the sections written with write_section."
    )


class ReportToolkit:
    def __init__(self, ctx: RunContext, model_name: str):
        self.ctx = ctx
        self.model_name = model_name

    def write_section(self, a: WriteSectionArgs) -> dict:
        with self.ctx.lock:
            self.ctx.report_sections[a.heading.strip()] = (a.order, a.markdown.strip())
            outline = [f"{o}. {h}" for h, (o, _) in sorted(self.ctx.report_sections.items(), key=lambda x: x[1][0])]
        return {"status": "stored", "sections_so_far": outline,
                "note": "Writing a section with the same heading replaces it. Call save_report when all are written."}

    def _assembled(self) -> str:
        items = sorted(self.ctx.report_sections.items(), key=lambda x: x[1][0])
        return "\n\n".join(f"## {h}\n\n{body}" for h, (_, body) in items)

    def save_report(self, a: SaveReportArgs) -> dict:
        if not a.markdown_body.strip():
            if not self.ctx.report_sections:
                raise ToolRejected("No sections written yet. Use write_section for each section first.")
            a = SaveReportArgs(title=a.title, markdown_body=self._assembled())
        if self.ctx.report_saves >= self.ctx.settings.max_report_saves:
            raise ToolRejected("Report save limit reached; the last saved version is final. Reply to the user now.")
        self.ctx.report_saves += 1
        v = verify_report(self.ctx, a.markdown_body)
        paths = render_report(self.ctx, a.title, a.markdown_body, v, self.model_name)
        self.ctx.report_paths = paths
        self.ctx.logger.log("report_saved", agent="main", session_id=None, attempt=self.ctx.report_saves,
                            verification=v, **paths)
        left = self.ctx.settings.max_report_saves - self.ctx.report_saves
        note = ("Report saved and verified." if v["ok"] else
                f"Report saved, but verification found issues. Fix them and call save_report again "
                f"({left} save(s) left), or explain remaining issues in the Limitations section.")
        return {"status": "saved", **paths, "verification": v, "saves_left": left, "note": note}

    def tools(self) -> list[Tool]:
        return [
            Tool("write_section", "Write (or rewrite) one section of the report. Write the report section by "
                 "section: one long call would be cut off by the output limit.", WriteSectionArgs, self.write_section),
            Tool("save_report", "Assemble the written sections, verify numbers/links/charts, and save the report as "
                 "HTML (charts embedded) and Markdown.", SaveReportArgs, self.save_report),
        ]


# ------------------------------------------------------------------ fallback
def fallback_markdown(ctx: RunContext) -> tuple[str, str]:
    """Programmatic report from whatever subagent results exist (used if the main agent fails)."""
    analysis = next((d["result"] for d in reversed(ctx.delegations)
                     if d["executor"] == "data_analyst" and d.get("result")), None)
    research = next((d["result"] for d in reversed(ctx.delegations)
                     if d["executor"] == "web_researcher" and d.get("result")), None)
    parts = ["> This report was assembled automatically from the available subagent results because the main "
             "agent did not finish within its limits.\n",
             f"## Research objective\n\n{ctx.user_request}\n"]
    if analysis:
        parts.append(f"## Dataset\n\n{analysis.get('data_description', '')}\n")
        parts.append("## Summary of key findings\n\n" + "\n".join(f"- {f}" for f in analysis.get("findings", [])))
        parts.append("## Data analysis\n\n" + "\n".join(
            f"- {m['statement']} ({m['group']}, {m['period']})" for m in analysis.get("key_metrics", [])))
        for ch in analysis.get("charts", []):
            parts.append(f"![{ch['title']}]({ch['path']})\n\n{ch['explanation']}\n")
    else:
        parts.append("## Data analysis\n\nNo data-analysis result is available.")
    if research:
        parts.append("## External information\n\n" + "\n".join(
            f"- {f['fact']} ([{f['source_title']}]({f['source_url']}))" for f in research.get("facts", [])))
        parts.append("## Discussion\n\n" + "\n".join(f"- Hypothesis: {h}" for h in research.get("hypotheses", [])))
    else:
        parts.append("## External information\n\nNo verified external information is available.")
        parts.append("## Discussion\n\nNot possible without external information.")
    errs = [f"{d['executor']}: {d['status']} ({d['termination_reason']})" for d in ctx.delegations if d["status"] != "completed"]
    parts.append("## Conclusions\n\nSee findings above; conclusions are limited to the available results.")
    parts.append("## Limitations\n\n" + ("\n".join(f"- {e}" for e in errs) or "- Automatically assembled report."))
    if research:
        parts.append("## Sources\n\n" + "\n".join(
            f"- [{f['source_title']}]({f['source_url']})" for f in research.get("facts", [])))
    else:
        parts.append("## Sources\n\n- Our World in Data - Energy dataset")
    return "Analytical report (automatic fallback)", "\n\n".join(parts)
