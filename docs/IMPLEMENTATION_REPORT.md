# Lab 3 - Subagents for an analytical report: implementation report

The per-run log summaries are in [`docs/run_summaries/`](run_summaries/). They were generated
from the JSONL files in `runs/` with `python scripts/summarize_log.py runs/<run_id>`.

## 1. Architecture

![Architecture: main agent, two subagents in isolated child sessions, verification and log](architecture.png)

_Diagram source (Mermaid): [`architecture.mmd`](architecture.mmd)._

**Implementation.** The delegation loop is written in Python (`report_agent/runtime.py`,
`report_agent/orchestrator.py`). LangChain `ChatOpenAI` connects to DeepSeek through its
OpenAI-compatible API (`deepseek-flash`, thinking mode off). Replies in this mode are limited to
8,192 output tokens. To stay within that limit, the report is written one section at a time and each
research submission is limited to 14 facts. API keys are read from `DEEPSEEK_API_KEY` and
`TAVILY_API_KEY`. Role prompts and tool permissions are in `config/roles.yaml`.

`delegate_task(executor, task, expected_output, inputs)` is available only to the main agent. Each call creates a new `AgentSession` whose message list is
`[system prompt of the role, assignment text]`. The assignment text contains the executor, the task, the
required output and the inputs (plus the dataset file name for the analyst). The child never sees the user
request or the main agent's history. Its structured result (`submit_analysis` / `submit_research`) is
returned to the parent as the result of the `delegate_task` call. Several assignments issued in one turn
run in parallel.

**Limits.** The main agent can take 24 steps, a subagent session 18. A run allows 8 delegations,
2 consecutive failed attempts per executor and 3 report saves. Each step can retry an LLM request
twice. Agents are told how many steps remain as they approach the limit.

**Tool checks.** At start-up each role's tool list is checked against the tool registry. At run time a call
to a tool outside the role's allow-list is refused and logged as `tool_denied`; invalid arguments are
rejected by pydantic validation and returned to the model as an error it can correct.

## 2. Tools

| Agent | Tool | What it does |
|---|---|---|
| data_analyst | `describe_dataset` | rows, columns, dtypes, missing values, units, countries, years, source metadata |
| | `get_series` | raw values for countries / columns / years |
| | `compute_change` | start, end, absolute (pp) and relative change between two years |
| | `compare_years` | side-by-side values for 2+ years and their differences (e.g. mix 2020 vs 2023) |
| | `find_significant_changes` | largest N-year changes, linear trend per year, largest 3-year swing |
| | `aggregate` | group by country / year / multi-year period: mean, median, min, max, range, sum, std |
| | `correlation` | Pearson r per country and pooled |
| | `derived_metrics` | sum of columns, HHI concentration index, cross-country spread, ratio, difference to a base country |
| | `rank_countries` | ranking in any year (works on the full OWID file, any country) |
| | `line_chart`, `bar_chart` (grouped / stacked), `change_chart`, `scatter_chart`, `stacked_area_chart` | PNG charts with title, axis labels with units, legend, source line |
| | `submit_analysis` | structured result; rejected if any number in it (values or text) was not produced by a tool, a chart path does not exist, or fewer than 2 chart types |
| web_researcher | `web_search` | Tavily API (DuckDuckGo fallback): title, URL, snippet, publication date |
| | `fetch_page` | page text, title, publication date from meta tags; only for URLs returned by `web_search` |
| | `submit_research` | facts with relevance, period, URL, title, date; hypotheses; unverified items; rejected if a URL was not returned by search or fewer than 3 sources |
| main | `delegate_task` | create a child session and return its result |
| | `write_section` | write one report section (the report is written section by section) |
| | `save_report` | assemble sections, verify numbers / links / charts / sections, render HTML with embedded images and Markdown |

**Report verification** (`save_report`): every number in the report must match a value returned by a data
tool or stated in a researcher fact; every link must have been returned by web research (or be the dataset's
own URL); every image must be a chart produced in this run; at least two chart types and all required
sections must be present. Problems are returned to the main agent, which fixes them and saves again.

## 3. Data

- **Source:** Our World in Data - Energy dataset (legacy), https://owid-public.owid.io/data/energy/owid-energy-data.csv,
  repository https://github.com/owid/energy-data, codebook `owid-energy-codebook.csv`.
- **Download date:** 2026-12-21 (prepared with `data/prepare_data.py`; SHA-256 of the raw file `77b3db513f02f5ff...`).
- **Input file:** `data/energy_deu_fra_pol_2010_2023.csv`: Germany (DEU), France (FRA), Poland (POL), 2010-2023,
  42 rows x 25 columns, no missing values. Required columns plus wind/solar/hydro/oil/fossil/low-carbon shares,
  generation by source (TWh), demand, net imports, carbon intensity, per-capita electricity, population.
- **Units:** generation, demand and net imports in TWh; `*_share_elec` in % of electricity generation; changes of
  shares in percentage points (pp); carbon intensity in gCO2/kWh.

## 4. Test runs

All three runs used `deepseek-flash` and Tavily. The input consisted of a request and a dataset path;
users did not select subagents.

| # | Scenario | Run ID | Time | Delegations | Charts embedded | Source links | Report check |
|---|---|---|---|---|---|---|---|
| 1 | Complete report (`examples/request_1_full.txt`) | `20261222-133356-ceb91e` | 5 min | analyst x1, researcher x1 | 6 (stacked bar, change, line x2, stacked area, scatter) | 15 | passed on first save |
| 2 | Mix 2020 vs 2023 (`examples/request_2_mix_2020_2023.txt`) | `20261221-183615-7c6014` | 8 min | analyst x2, researcher x2 | 13 (grouped/stacked bar, change, line, stacked area, scatter) | 23 | passed |
| 3 | Web search unavailable (`--simulate-failure web_search`) | `20261221-184411-fff7a9` | 3.5 min | analyst x2, researcher x2 | 5 (grouped bar, change, line, stacked area, scatter) | 2 (dataset URLs only) | passed |

### 4.1 Scenario 1 - manual verification

**Numbers** (report vs. independent pandas calculation on the input CSV):

| Metric in report | Value in report | Calculated from CSV | Match |
|---|---|---|---|
| Germany renewables share 2010 → 2023 | +37.798 pp to 54.685% | 16.887 → 54.685 (+37.798) | ✓ |
| Germany nuclear share 2010 → 2023 | −21.093 pp to 1.425% | 22.518 → 1.425 (−21.093) | ✓ |
| Germany coal share 2010 → 2023 | −17.491 pp to 24.625% | 42.116 → 24.625 (−17.491) | ✓ |
| Poland coal share 2010 → 2023 | −27.356 pp to 59.721% | 87.077 → 59.721 (−27.356) | ✓ |

**Charts** (values read from the chart vs. CSV):

| Chart | Point checked | Chart shows | CSV |
|---|---|---|---|
| Electricity generation mix by source, 2010 vs 2023 (stacked bar) | Germany coal / nuclear / renewables 2010; Germany coal and renewables 2023; France nuclear 2010 / 2023; Poland coal 2010 / 2023 | 42 / 23 / 17; 25 and 55; 76 / 65; 87 / 60 | 42.116 / 22.518 / 16.887; 24.625 and 54.685; 76.200 / 65.195; 87.077 / 59.721 |
| Coal share of electricity generation, 2010-2023 (line, 2022-2023 highlighted) | Poland 2022 → 2023 (annotated −10.1 pp); Germany 2019 | ~70 → 60, "−10.1 pp"; ~28.6 | 69.838 → 59.721 (−10.117); 28.571 |

**Links** (opened and compared with the fact stated in the report):

| Link | Fact in report | Result |
|---|---|---|
| [BMUV press release "Germany brings era of nuclear power to an end"](https://www.bundesumweltministerium.de/en/pressrelease/germany-brings-era-of-nuclear-power-to-an-end) | Last three reactors (Emsland, Isar 2, Neckarwestheim 2) shut down 15 April 2023 | Confirmed: press release of 13 April 2023 names the three reactors and the 15 April 2023 shutdown |
| [Library of Congress: Germany: Law on Phasing-Out Coal-Powered Energy by 2038 Enters into Force](https://www.loc.gov/item/global-legal-monitor/2020-08-31/germany-law-on-phasing-out-coal-powered-energy-by-2038-enters-into-force) | Coal Phase-Out Act entered into force in August 2020, coal exit by 2038 at the latest | Confirmed: in force 14 August 2020, coal-fired generation must end by 2038 at the latest (article of 31 August 2020) |
| [World Nuclear News: EDF posts record loss in France due to reactor outages](https://www.world-nuclear-news.org/articles/edf-posts-record-loss-in-france-due-to-reactor-out) | EDF's French nuclear output fell 30% to 279 TWh in 2022 because of stress-corrosion outages; record loss | Confirmed: output fell 30% to 279 TWh, record loss of EUR 17.9 billion, stress corrosion named as the cause (17 February 2023). Matches EDF's own 2022 results release: 279 TWh, 81.7 TWh less than 2021 |

### 4.2 What was passed to the researcher after the data analysis (scenario 1)

The main agent received the analyst's result and wrote the researcher's assignment around the concrete
numbers. Excerpt of assignment A2 (full text in `run_summaries/scenario1_full_report_20261222-133356-ceb91e.md`):

```text
ASSIGNMENT A2 from the lead analyst
Executor: web_researcher

## Task
Find external information (events, policies, market developments) that may explain the specific
electricity-generation changes found in the data for Germany, France and Poland, 2010-2023. ...

Specific data findings to explain (use these as search anchors):

GERMANY
1. Renewables share of electricity rose from 16.887% (2010) to 54.685% (2023), +37.798 pp - the largest
   change in the dataset. Wind 6.176% -> 27.735%, solar 1.916% -> 12.605%. Find the key policies: EEG ...
2. Nuclear share fell 22.518% (2010) -> 1.425% (2023), -21.093 pp; nuclear generation 140.56 TWh -> 7.22 TWh.
   Biggest single-year drops 2021->2022 (-5.82 pp) and 2022->2023 (-4.698 pp). Find: the 2011 Fukushima-driven
   nuclear moratorium and Atomausstieg ... and the final closure of the last three reactors ...
3. Coal share: 42.116% (2010) -> 23.749% (2020) -> rebounded to 28.445% (2021) and 31.74% (2022) -> 24.625% (2023).
   Find: the 2020 Coal Phase-out Act, the 2021-2022 energy crisis / gas price spike ...
FRANCE
5. Nuclear share 76.2% (2010) -> 65.195% (2023), -11.005 pp; largest single-year drop 2021->2022 (-6.02 pp to
   62.916%), generation fell to 468.45 TWh (series minimum) and net imports turned positive (+14.94 TWh) ...
POLAND
8. Coal share 87.077% (2010) -> 59.721% (2023), -27.356 pp; the largest single-year drop 2022->2023
   (-10.117 pp, 69.838% -> 59.721%). ...
...
Requirements: at least 12 distinct sources ... Do not invent URLs - only return URLs you actually retrieved.
```

The researcher turned these anchors into 25 searches (e.g. "Germany 2022 coal generation rebound gas prices
energy crisis coal-to-gas reversal", "Poland coal share electricity generation 2023 drop renewables record
Ember"), opened 5 pages and returned 14 facts from 14 distinct sources.

### 4.3 Scenario 2 - comparison with scenario 1

Same dataset, different objective ("compare the generation mix in 2020 and 2023"). Full table:
`run_summaries/scenario1_vs_scenario2_comparison.md`.

| | Scenario 1: structure 2010-2023 | Scenario 2: mix 2020 vs 2023 |
|---|---|---|
| Analyst assignment | whole 2010-2023 period, significant year-over-year changes, trends | only 2020 and 2023, change of each fuel's share and TWh, differences between countries |
| Calculations | `compute_change` 2010→2023, `find_significant_changes` x3 (coal, renewables, nuclear), `derived_metrics` x3 (HHI), `aggregate`, `correlation` | `compute_change` 2020→2023 x3, `derived_metrics` x4 (sums of shares, cross-country spread, HHI concentration index), `rank_countries` x4 |
| Example metrics | Germany renewables +37.798 pp (2010-2023); Poland coal −27.356 pp | Germany generation −60.03 TWh (2020-2023, −10.592%); Germany coal share +0.876 pp (2020-2023) |
| Charts | 2010 vs 2023 stacked bar, 2010-2023 change chart, line charts of renewables and coal shares, stacked area of the mix over time, scatter fossil share vs carbon intensity | 2020 vs 2023 grouped and stacked bars, 2020→2023 change chart, per-country line charts |
| Search queries | whole period, long-run policy: "Germany 2011 Fukushima nuclear moratorium eight reactors shut down Atomausstieg decision", "Germany coal phase-out act 2020 Kohleausstiegsgesetz 2038 compensation", "Poland wind distance law 10H 2016 liberalisation", "France Fessenheim closure 2020" | crisis years: "Germany coal power comeback 2022 gas crisis coal reserve reactivation", "France nuclear output 2022 lowest since 1988 stress corrosion cracking", "EU ETS carbon price 2022 2023", "RTE bilan électrique 2023" |

The 2020-2023 comparison focused on the crisis years rather than long-term changes. The research
therefore covered the 2022 gas crisis, outages at French nuclear plants and the 2023 recovery, rather
than the German phase-out decisions made in 2011 and 2020. In scenario 2 the main agent also
issued two short follow-ups (A2 to the analyst for the exact chart paths, A4 to the researcher for the
full hypothesis list) because long subagent results were shortened in its context. After this run the
limit was raised so subagent results reach the main agent in full.

### 4.4 Scenario 3 - web search unavailable

Started with `--simulate-failure web_search`, so every `web_search` call raises
`ConnectionError: Simulated failure: web search service unavailable (HTTP 503)`.

1. The analyst completed normally (assignments A1, A2).
2. Researcher A3 tried 13 queries, all failed (17 `tool_error` events in total), and submitted 0 facts with
   `search_service_unavailable: true` and the explanation in `unverified`.
3. The main agent decided on one retry ("The web search service failed. I'll retry once with the
   researcher."). A4 was a narrowed assignment ("RETRY after a search-service outage ... prioritise these 6
   queries only"). It also failed and reported that the service was still unavailable.
4. The main agent stopped calling the researcher (within the attempt limit), kept the full data analysis
   and wrote the report with the gap stated. From the "External information" section:
   *"This section contains no sourced external facts. The web-research workstream failed: every web-search
   call returned HTTP 503 ... No links are provided in this report, because a link that was not returned by
   a verified search cannot be checked by the reader."* Candidate explanations appear only in the Discussion
   and are labelled as hypotheses. Page fetching cannot be used as a workaround, because `fetch_page` only
   opens URLs returned by `web_search`.

## 5. Subagents are controlled by the main agent

- **Interface:** `main.py` accepts only `--data` and `--request` / `--request-file` (plus `--out`, `--quiet` and
  the test-only `--simulate-failure`). `python main.py --help` lists no option to choose, configure or run an
  executor. The optional web UI (`app_streamlit.py`) has only a file upload and a text box.
- **Application logic:** the only public entry point is `generate_report(request, data_path)`. Subagent
  sessions are created only inside the main agent's `delegate_task` tool. The user's text goes to the main
  agent only; subagents receive only the main agent's assignments (verified in the tests:
  `test_full_report` checks that no child session's input contains the user request). If a request tries to
  route work ("use the web_researcher subagent ..."), this is logged as `user_routing_directive_ignored`
  and the main agent is told to decide itself (`test_user_cannot_route`).
- **Evidence from the log:** in all three runs the user request names no executor. The main agent chose
  the executors and their order itself, wrote assignments of about 1,300-6,000 characters from the user's
  one-paragraph request, and decided on retries and follow-ups (sections 4.3-4.4).

## 6. Excerpts from the delegation log

Session trees (`summarize_log.py`). Each child's `parent_session_id` in the log is the main session ID.

**Scenario 1** (`20261222-133356-ceb91e`)
```
main-9e81fff0  [main]  status=completed reason=final_answer steps=11
  └─ data_analyst-2ac2c9f6  [data_analyst] A1 attempt=1 status=completed reason=terminal_tool_called steps=12
       tools: describe_dataset, get_series x3, compute_change, derived_metrics x3, find_significant_changes x3,
              aggregate, correlation, compare_years, line_chart x2, bar_chart, change_chart, stacked_area_chart,
              scatter_chart, submit_analysis x3
  └─ web_researcher-741a401b  [web_researcher] A2 attempt=1 status=completed reason=terminal_tool_called steps=12
       tools: web_search x25, fetch_page x5, submit_research x4
```

**Scenario 2** (`20261221-183615-7c6014`)
```
main-bc94acbb  [main]  status=completed reason=final_answer steps=23
  └─ data_analyst-c7ec77f5  [data_analyst] A1 attempt=1 status=completed reason=terminal_tool_called steps=14
  └─ data_analyst-32c558ae  [data_analyst] A2 attempt=1 status=completed reason=terminal_tool_called steps=8
  └─ web_researcher-459620fc  [web_researcher] A3 attempt=1 status=completed reason=terminal_tool_called steps=10
       tools: web_search x19, fetch_page x8, submit_research x3
  └─ web_researcher-438aa07f  [web_researcher] A4 attempt=1 status=completed reason=terminal_tool_called steps=6
```

**Scenario 3** (`20261221-184411-fff7a9`)
```
main-a5580993  [main]  status=completed reason=final_answer steps=19
  └─ data_analyst-d770e967  [data_analyst] A1 attempt=1 status=completed reason=terminal_tool_called steps=10
  └─ data_analyst-02b5202e  [data_analyst] A2 attempt=1 status=completed reason=terminal_tool_called steps=7
  └─ web_researcher-3b121627  [web_researcher] A3 attempt=1 status=completed reason=terminal_tool_called steps=11
       tools: web_search x13 (all failed), submit_research
  └─ web_researcher-e415a84a  [web_researcher] A4 attempt=1 status=completed reason=terminal_tool_called steps=3
       tools: web_search x4 (all failed), submit_research
```

Examples of the checks at work. Scenario 1: the analyst's first `submit_analysis` was cut off at the
8,192-token reply limit and returned as invalid JSON; the second was rejected because its text contained a
number no tool had produced; the third was accepted. The researcher's first two `submit_research` calls were
rejected for listing 23 and 15 facts (limit 14), the third for citing a URL not returned by search; the
fourth was accepted. Scenario 2: the analyst's first `submit_analysis` was rejected because its
text contained numbers no tool had produced; it computed them with `derived_metrics` and resubmitted. The
main agent's first two `save_report` attempts were flagged by verification (an unsupported number, then a
chart path that did not exist); it rewrote the affected sections and the third save passed.

## 7. Issues found in testing

| Problem seen in a run | Fix |
|---|---|
| Placeholder `TAVILY_API_KEY=tvly-...` used as a key → HTTP 401 | placeholder keys ignored; a rejected key switches to DuckDuckGo |
| Windows console could not print non-ASCII log text | UTF-8 console output; logging can never stop a run |
| DuckDuckGo returned redirect stubs instead of URLs and was rate-limited | redirect links unwrapped or dropped; Tavily used as the main provider |
| Pages behind a VPN with "fake-IP" DNS were refused as local addresses | VPN fake-IP ranges allowed; only real local networks blocked |
| Long `save_report` / `submit_research` calls cut off at DeepSeek's 8,192-token reply limit | report written section by section (`write_section`); at most 14 facts per research submission; cut-off calls are returned to the model with advice to split them |
| Analyst computed spreads and an HHI in its head | `derived_metrics` tool; numbers in the text of a submission are checked too |
| With search down, the researcher fetched URLs typed from memory (404 errors) | `fetch_page` opens only URLs returned by `web_search` |
| Main agent saw only the first 14,000 characters of a subagent result | subagent results reach the main agent in full |
| Checker flagged "256" from "SHA-256" and missed URLs differing only in letter case | names like SHA-256 and inline code ignored; URL matching case-insensitive |
