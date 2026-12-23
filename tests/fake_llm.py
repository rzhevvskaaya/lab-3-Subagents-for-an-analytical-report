"""A scripted stand-in for the LLM that plays all three roles deterministically.

It reads its own conversation (exactly what a real model would see) and decides
the next tool call. Used only to test the program logic offline.
"""
from __future__ import annotations

import json
import uuid

from report_agent.llm import LLMResponse, ScriptedBackend, ToolCall


def _call(name, **args):
    return LLMResponse(content="", tool_calls=[ToolCall(id=f"c_{uuid.uuid4().hex[:8]}", name=name, args=args)])


def tool_results(messages):
    names = {}
    for m in messages:
        if m["role"] == "assistant":
            for tc in m.get("tool_calls", []):
                names[tc["id"]] = tc["name"]
    out = []
    for m in messages:
        if m["role"] == "tool":
            out.append((names.get(m["tool_call_id"]), json.loads(m["content"])))
    return out


SHARES = ["coal_share_elec", "gas_share_elec", "nuclear_share_elec", "renewables_share_elec"]
C3 = ["DEU", "FRA", "POL"]


def analyst(messages, mode):
    res = tool_results(messages)
    done = [n for n, _ in res]
    if mode == "rogue" and "web_search" not in done:
        return _call("web_search", query="should be denied")  # tool not in the analyst's set
    if "describe_dataset" not in done:
        return _call("describe_dataset")
    if "compute_change" not in done:
        return _call("compute_change", countries=C3, columns=SHARES, start_year=2010, end_year=2023)
    if "find_significant_changes" not in done:
        return _call("find_significant_changes", column="renewables_share_elec", countries=C3, top_n=2)
    if "line_chart" not in done:
        return _call("line_chart", columns=["renewables_share_elec"], countries=C3,
                     title="Renewables share of electricity, 2010-2023")
    if "bar_chart" not in done:
        return _call("bar_chart", columns=SHARES, countries=C3, years=[2010, 2023], mode="stacked",
                     add_other=True, title="Electricity mix 2010 vs 2023")
    change = next(p for n, p in res if n == "compute_change")["changes"]
    charts = [p for n, p in res if n in ("line_chart", "bar_chart") and "path" in p]
    metrics = [{"statement": f"{c['column']} in {c['country']} changed by {c['abs_change']} pp",
                "value": c["abs_change"], "unit": "pp", "period": "2010-2023", "group": c["country"]}
               for c in change if c["column"] in ("coal_share_elec", "renewables_share_elec")]
    return _call("submit_analysis",
                 data_description="Synthetic test file, 3 countries, 2010-2023, shares in %",
                 calculations_performed=["compute_change", "find_significant_changes"],
                 key_metrics=metrics, findings=["Renewables rose in all three countries."],
                 charts=[{"path": c["path"], "title": c["title"], "explanation": "test"} for c in charts],
                 limitations=["Synthetic data"], open_questions=["Why did coal fall in Poland after 2015?"])


def researcher(messages):
    res = tool_results(messages)
    searches = [p for n, p in res if n == "web_search" and "results" in p]
    if len(searches) < 2 and not any("error" in p for n, p in res if n == "web_search"):
        return _call("web_search", query=f"energy policy query {len(searches) + 1}")
    if searches and "fetch_page" not in [n for n, _ in res]:
        return _call("fetch_page", url=searches[0]["results"][0]["url"])
    facts = []
    for s in searches:
        for r in s["results"]:
            facts.append({"fact": f"Event described in {r['title']}", "relevance": "explains change",
                          "period": "2015-2020", "source_url": r["url"], "source_title": r["title"]})
    return _call("submit_research", queries_used=[s["query"] for s in searches], facts=facts[:4],
                 hypotheses=["Policy X may explain the coal decline (hypothesis)."],
                 unverified=[] if facts else ["Web search unavailable; no external facts collected."])


def main(messages, mode):
    res = tool_results(messages)
    delegs = [p for n, p in res if n == "delegate_task"]
    saves = [p for n, p in res if n == "save_report"]
    if mode == "never_save":
        return LLMResponse(content="I think we're done.")
    if not delegs:
        return _call("delegate_task", executor="data_analyst",
                     task="Compute 2010-2023 changes of coal, gas, nuclear, renewables shares for DEU, FRA, POL; "
                          "find significant changes; line + stacked bar chart.",
                     expected_output="metrics, charts, open questions", inputs="dataset as attached")
    if len(delegs) == 1:
        a = delegs[0]["result"] or {}
        qs = "; ".join(a.get("open_questions", []))
        nums = "; ".join(m["statement"] for m in a.get("key_metrics", []))
        return _call("delegate_task", executor="web_researcher",
                     task=f"Find policies/events explaining: {qs}",
                     expected_output=">=3 sources with dates", inputs=f"Analyst findings: {nums}")
    if not saves:
        a = delegs[0]["result"] or {}
        r = delegs[1]["result"] or {}
        metrics = "\n".join(f"- {m['statement']}" for m in a.get("key_metrics", []))
        charts = "\n\n".join(f"![{c['title']}]({c['path']})" for c in a.get("charts", []))
        ext = "\n".join(f"- {f['fact']} ([{f['source_title']}]({f['source_url']}))" for f in r.get("facts", []))
        body = (f"## Research objective\nTest.\n\n## Dataset\n{a.get('data_description')}\n\n"
                f"## Summary of key findings\n{metrics}\n\n## Data analysis\n{metrics}\n\n{charts}\n\n"
                f"## External information\n{ext or 'Web search was unavailable.'}\n\n"
                f"## Discussion\nHypotheses only.\n\n## Conclusions\nDone.\n\n"
                f"## Limitations\n{'; '.join(r.get('unverified', [])) or 'Synthetic data.'}\n\n"
                f"## Further research\nMore.\n\n## Sources\n{ext or '- OWID'}\n")
        return _call("save_report", title="Test report", markdown_body=body)
    return LLMResponse(content="Report saved; key findings summarized.")


def make_fake_llm(mode: str = "normal") -> ScriptedBackend:
    def policy(messages, tools):
        sp = messages[0]["content"]
        if sp.startswith("You are the lead analyst"):
            return main(messages, mode)
        if sp.startswith("You are a data analyst"):
            return analyst(messages, mode)
        if sp.startswith("You are a web researcher"):
            return researcher(messages)
        raise AssertionError("unknown role")

    return ScriptedBackend(policy, name="fake-llm")
