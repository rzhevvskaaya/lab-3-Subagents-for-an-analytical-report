# Lab 3 - Subagents for an analytical report

A main agent plans the work and delegates it to two subagents with their own
system prompts, tools and isolated contexts:

| Role | Purpose | Tools |
|---|---|---|
| `main` | interpret the request, write assignments, evaluate results, request follow-ups, compile and save the report | `delegate_task`, `save_report` |
| `data_analyst` | inspect the CSV, compute metrics with pandas, find significant changes, draw charts | `describe_dataset`, `get_series`, `compute_change`, `compare_years`, `find_significant_changes`, `aggregate`, `correlation`, `rank_countries`, `line_chart`, `bar_chart`, `change_chart`, `scatter_chart`, `stacked_area_chart`, `submit_analysis` |
| `web_researcher` | search the web, read pages, return facts with links and dates | `web_search`, `fetch_page`, `submit_research` |

Roles (purpose, system prompt, tools) live in [`config/roles.yaml`](config/roles.yaml).
The delegation loop is our own Python code using LangChain's `ChatOpenAI` for model
access; the LLM is DeepSeek (`deepseek-flash`) through its OpenAI-compatible API.

## Submission contents

| Requirement | Where it is |
|---|---|
| Source code | `main.py` (CLI), `app_streamlit.py` (optional web UI), `report_agent/` (agents, delegation loop, tools), `scripts/`, `tests/` |
| Role configurations | `config/roles.yaml` (purpose, system prompt and tools of `main`, `data_analyst`, `web_researcher`) |
| Dependencies | `requirements.txt` |
| Launch instructions | this README (Setup, Run); settings template `.env.example` |
| Input CSV | `data/energy_deu_fra_pol_2010_2023.csv` (DEU, FRA, POL, 2010-2023) |
| Data source description | `data/energy_deu_fra_pol_2010_2023.csv.meta.json` (source URL, download date, units); section 3 of the implementation report |
| Examples of user requests | `examples/requests.md`, `examples/request_1_full.txt`, `examples/request_2_mix_2020_2023.txt` |
| Final report, scenario 1 (complete report) | `runs/20261222-133356-ceb91e/report.html` (charts embedded); `report.md` + `charts/` |
| Final report, scenario 2 (generation mix 2020 vs 2023) | `runs/20261221-183615-7c6014/report.html` (charts embedded); `report.md` + `charts/` |
| Scenario 3 run (web search unavailable) | `runs/20261221-184411-fff7a9/` (report, charts, log) |
| Implementation report | `docs/IMPLEMENTATION_REPORT.md` (also `docs/IMPLEMENTATION_REPORT.html`); architecture diagram `docs/architecture.png` |
| Delegation logs | `runs/<run_id>/delegation_log.jsonl`; readable summaries in `docs/run_summaries/` |

Each run folder also contains `verification.json`, the automatic check of the report's numbers, links and charts.

## Setup

Linux / macOS:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python data/prepare_data.py
```

Without `TAVILY_API_KEY` the researcher uses DuckDuckGo through the `ddgs` package (no key).

Windows (PowerShell):

```powershell
python -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # put DEEPSEEK_API_KEY and TAVILY_API_KEY in .env
python data/prepare_data.py
```

## Run

```bash
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_1_full.txt
python main.py --data data/energy_deu_fra_pol_2010_2023.csv --request-file examples/request_2_mix_2020_2023.txt
streamlit run app_streamlit.py   # optional web UI with the same two inputs
```

Each run writes `runs/<run_id>/`:

- `report.html` - the report with charts embedded as base64 (single self-contained file)
- `report.md` + `charts/*.png` - Markdown version with images
- `delegation_log.jsonl` - full log (session IDs, parent IDs, assignments, tool calls, statuses, results, termination reasons)
- `verification.json` - automatic check of numbers, links and charts in the report

Summaries for the implementation report:

```bash
python scripts/summarize_log.py runs/<run_id>                       # session tree, assignments, results
python scripts/summarize_log.py runs/<run_1> --compare runs/<run_2>  # scenario 2 comparison table
```

## How the requirements are met

**Delegation and isolation (Part 1).** `delegate_task(executor, task, expected_output, inputs)`
creates a new `AgentSession` for every call. The child's context holds only its own system
prompt and the assignment text; it never sees the user request or the main agent's history.
Its structured result (`submit_analysis` / `submit_research`) is returned as the tool result
into the main agent's context. Tools are checked at start-up (a role may reference only
registered tools) and at every call (calls outside the role's allow-list are refused and
logged as `tool_denied`). Limits: steps per session, total delegations, consecutive failed
attempts per executor, report saves, LLM retries (`.env`).

**Programmatic numbers (Part 2).** All metrics come from pandas tools; every number any data
tool returns is recorded. `submit_analysis` rejects metric values that no tool produced and
chart paths that no chart tool created, and requires two chart types. Charts have titles, axis
labels with units, one y-axis, a fixed colour per country / energy source, and a source line.

**Verifiable sources (Part 3).** Every URL seen by `web_search` / `fetch_page` is recorded.
`submit_research` rejects facts citing URLs the tools never returned and asks for at least
three distinct sources; `verified_by_fetch` is set by the program, not by the model.

**Main agent and report (Part 4).** The main agent decides who to call, writes the assignments
(the researcher's assignment carries concrete analysis results), may issue follow-ups, and calls
`save_report`. Before saving, the report is checked: every number must match a computed value or a
researcher fact, every link must come from the research, every image must be a produced chart,
two chart types must be embedded, and all required sections must be present. Problems are sent
back to the main agent to fix (up to `MAX_REPORT_SAVES`). If the main agent fails, the program
assembles a fallback report from whatever results the subagents returned.

**The user talks only to the main agent.** Interface level: the CLI and the web UI accept only
a dataset and a request; there is no option to choose or run a subagent. Logic level: the only
public function is `generate_report(request, data_path)`; executors are created only inside the
main agent's `delegate_task` tool; the user's text never reaches a subagent; routing instructions
in the request ("use the web_researcher...") are detected, logged as
`user_routing_directive_ignored`, and the main agent is told to decide on its own.

**Error handling (scenario 3).** `--simulate-failure web_search | fetch_page | data` injects
failures. Tool errors are returned to the model, a failing subagent returns its partial results
(charts produced, sources seen), the main agent may retry within the attempt limit, and the report
states the limitation.

## Tests (offline)

```bash
pytest -q
```

The tests use a synthetic OWID-shaped CSV and a scripted stand-in for the LLM that plays all three
roles, with web access stubbed. They cover the data and chart tools, report verification, the full
delegation pipeline with parent/child session IDs, context isolation, a denied tool call, web-search
and data failures, the fallback report and the ignored routing directive.

## Project layout

```
main.py                     CLI (user -> main agent only)
app_streamlit.py            optional web UI (same two inputs)
config/roles.yaml           role purposes, system prompts, tool sets
report_agent/
  orchestrator.py           main agent, delegate_task, generate_report()
  runtime.py                AgentSession loop, tool checks, limits
  llm.py                    LangChain ChatOpenAI backend for DeepSeek; scripted backend for tests
  context.py                run state: computed numbers, charts, sources
  logging_utils.py          JSONL delegation log
  tools/data_tools.py       pandas analysis tools
  tools/chart_tools.py      matplotlib chart tools
  tools/web_tools.py        Tavily / DuckDuckGo search, page reader
  tools/submission.py       structured results of subagents + validation
  tools/report_tools.py     report verification, HTML/MD rendering, fallback
data/prepare_data.py        builds the input CSV + metadata from OWID
scripts/summarize_log.py    log excerpts and scenario comparison
docs/IMPLEMENTATION_REPORT.md  implementation report (also as .html with the diagram embedded)
examples/                   user requests for the three scenarios
tests/                      offline tests
```
