#!/usr/bin/env python3
"""Turn a delegation log into Markdown excerpts for the implementation report.

    python scripts/summarize_log.py runs/<run_id>                   # one run
    python scripts/summarize_log.py runs/<run_a> --compare runs/<run_b>   # scenario 2 comparison
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path


def load(run: Path) -> list[dict]:
    p = run / "delegation_log.jsonl" if run.is_dir() else run
    return [json.loads(line) for line in p.read_text(encoding="utf-8").split("\n") if line.strip()]


def short(text, n=400):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return text if len(text) <= n else text[:n] + " ..."


def facts(events: list[dict]) -> dict:
    run = next(e for e in events if e["event"] == "run_start")
    end = next((e for e in events if e["event"] == "run_end"), {})
    sessions = defaultdict(lambda: {"tools": Counter(), "calls": []})
    for e in events:
        sid = e.get("session_id")
        if e["event"] == "session_start":
            sessions[sid].update(agent=e["agent"], parent=e.get("parent_session_id"))
        elif e["event"] == "tool_call":
            sessions[sid]["tools"][e["tool"]] += 1
            sessions[sid]["calls"].append((e["tool"], e.get("args", {})))
        elif e["event"] == "session_end":
            sessions[sid].update(status=e["status"], reason=e["termination_reason"], steps=e.get("steps"))
    delegations = [e for e in events if e["event"] == "delegation_start"]
    ends = {e["child_session_id"]: e for e in events if e["event"] == "delegation_end"}
    return {"run": run, "end": end, "sessions": sessions, "delegations": delegations, "ends": ends,
            "denied": [e for e in events if e["event"] == "tool_denied"],
            "errors": [e for e in events if e["event"] in ("tool_error", "llm_error")],
            "saves": [e for e in events if e["event"] == "report_saved"]}


def summarize(events: list[dict]) -> str:
    f = facts(events)
    run, end, sessions = f["run"], f["end"], f["sessions"]
    out = [f"## Run `{run['run_id']}`", "",
           f"- **User request:** {short(run['user_request'], 600)}",
           f"- **Data:** `{run['data_file']}` · **LLM:** `{run.get('llm')}`",
           f"- **Status:** {end.get('status')} (main agent: {end.get('main_termination_reason')}), "
           f"delegations: {end.get('delegations')}", ""]

    out += ["### Session tree", "", "```"]
    main_id = run["session_id"]
    m = sessions[main_id]
    out.append(f"{main_id}  [main]  status={m.get('status')} reason={m.get('reason')} steps={m.get('steps')}")
    for d in f["delegations"]:
        c = sessions[d["child_session_id"]]
        tools = ", ".join(f"{k}x{v}" for k, v in c["tools"].items())
        out.append(f"  └─ {d['child_session_id']}  [{d['executor']}] {d['assignment_id']} attempt={d['attempt']} "
                   f"status={c.get('status')} reason={c.get('reason')} steps={c.get('steps')}")
        out.append(f"       tools: {tools}")
    out += ["```", ""]

    out += ["### Assignments and returned results", ""]
    for d in f["delegations"]:
        e = f["ends"].get(d["child_session_id"], {})
        ret = e.get("returned", {})
        res = ret.get("result") or {}
        out += [f"#### {d['assignment_id']} → `{d['executor']}` (child `{d['child_session_id']}`, parent `{d['session_id']}`)",
                "", "**Task:** " + short(d["assignment"]["task"], 900), "",
                "**Expected output:** " + short(d["assignment"]["expected_output"], 400), "",
                "**Inputs passed:** " + short(d["assignment"]["inputs"] or "(none)", 1200), "",
                f"**Status:** {e.get('status')} · termination: {e.get('termination_reason')}", ""]
        if d["executor"] == "data_analyst" and res:
            out.append("**Returned metrics:**")
            out += [f"- {m['statement']} — {m.get('value')} {m.get('unit') or ''} ({m['group']}, {m['period']})"
                    for m in res.get("key_metrics", [])[:10]]
            out.append("\n**Returned charts:** " + ", ".join(f"`{c['path']}` ({c.get('kind')})" for c in res.get("charts", [])))
            out.append("\n**Open questions:** " + "; ".join(res.get("open_questions", [])[:6]))
        if d["executor"] == "web_researcher" and res:
            out.append("**Queries:** " + "; ".join(res.get("queries_used", [])))
            out.append("\n**Facts / sources:**")
            out += [f"- {short(x['fact'], 160)} — [{x['source_title']}]({x['source_url']}) "
                    f"({x.get('published_date') or 'date n/a'}, fetched={x.get('verified_by_fetch')})"
                    for x in res.get("facts", [])[:10]]
            if res.get("unverified"):
                out.append("\n**Unverified:** " + "; ".join(res["unverified"]))
        if ret.get("errors"):
            out.append("**Errors:** " + "; ".join(ret["errors"]))
        out.append("")

    an_done = [d for d in f["delegations"] if d["executor"] == "data_analyst"]
    re_after = [d for d in f["delegations"] if d["executor"] == "web_researcher"
                and an_done and d["ts"] > an_done[0]["ts"]]
    if re_after:
        out += ["### What was passed to the researcher after the data analysis", "",
                "```text", re_after[0]["assignment_text"], "```", ""]

    if f["denied"] or f["errors"]:
        out += ["### Errors and denied tool calls", ""]
        out += [f"- `{e['agent']}` {e['event']}: {e.get('tool', '')} {short(e.get('error', ''), 200)}"
                for e in f["denied"] + f["errors"]]
        out.append("")
    for s in f["saves"]:
        v = s["verification"]
        out.append(f"- Report save #{s['attempt']}: verification {'passed' if v['ok'] else 'issues: ' + '; '.join(v['issues'])}")
    return "\n".join(out)


def compare(a: list[dict], b: list[dict]) -> str:
    fa, fb = facts(a), facts(b)

    def block(f):
        an = [c for d in f["delegations"] if d["executor"] == "data_analyst"
              for c in f["sessions"][d["child_session_id"]]["calls"]]
        rs = [c for d in f["delegations"] if d["executor"] == "web_researcher"
              for c in f["sessions"][d["child_session_id"]]["calls"]]
        return {
            "request": f["run"]["user_request"],
            "assignments": [f"{d['assignment_id']} {d['executor']}: {short(d['assignment']['task'], 250)}" for d in f["delegations"]],
            "calculations": [f"{t}({short(x, 150)})" for t, x in an if not t.endswith("_chart") and t != "submit_analysis"],
            "charts": [f"{t}: {x.get('title')}" for t, x in an if t.endswith("_chart")],
            "queries": [x.get("query") for t, x in rs if t == "web_search"],
        }

    A, B = block(fa), block(fb)
    out = ["## Scenario comparison", "", "| | Run A | Run B |", "|---|---|---|"]
    for k in ["request", "assignments", "calculations", "charts", "queries"]:
        va = A[k] if isinstance(A[k], str) else "<br>".join(A[k]) or "-"
        vb = B[k] if isinstance(B[k], str) else "<br>".join(B[k]) or "-"
        out.append(f"| **{k}** | {va.replace('|', '/')} | {vb.replace('|', '/')} |")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("run", type=Path)
    ap.add_argument("--compare", type=Path)
    args = ap.parse_args()
    if args.compare:
        print(compare(load(args.run), load(args.compare)))
    else:
        print(summarize(load(args.run)))
