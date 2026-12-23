import pytest

from report_agent.runtime import ToolRejected
from report_agent.tools import data_tools as dt
from report_agent.tools.chart_tools import AreaArgs, BarArgs, ChangeChartArgs, ChartToolkit, LineArgs, ScatterArgs
from report_agent.tools.report_tools import unsupported_numbers, verify_report


def test_describe_dataset(ctx):
    tk = dt.DataToolkit(ctx)
    d = tk.describe_dataset(dt.NoArgs())
    assert d["rows"] == 56 and d["year_min"] == 2010 and d["year_max"] == 2023
    gas = next(c for c in d["columns"] if c["name"] == "gas_share_elec")
    assert gas["missing"] == 1 and gas["unit"] == "%"
    assert d["source_metadata"]["source_name"].startswith("SYNTHETIC")


def test_compute_change_matches_pandas(ctx):
    tk = dt.DataToolkit(ctx)
    out = tk.compute_change(dt.ChangeArgs(countries=["DEU"], columns=["coal_share_elec"], start_year=2010, end_year=2023))
    rec = out["changes"][0]
    df = tk.ds.df
    s = df[(df.country == "Germany") & (df.year == 2010)].coal_share_elec.iloc[0]
    e = df[(df.country == "Germany") & (df.year == 2023)].coal_share_elec.iloc[0]
    assert rec["abs_change"] == pytest.approx(e - s, abs=1e-3)
    assert rec["abs_change_unit"] == "percentage points"
    assert round(abs(e - s), 3) in ctx.computed_numbers


def test_country_resolution_and_errors(ctx):
    tk = dt.DataToolkit(ctx)
    assert tk.ds.resolve_countries(["pol", "France"]) == ["Poland", "France"]
    with pytest.raises(ToolRejected, match="Close matches"):
        tk.ds.resolve_countries(["Germny"])
    with pytest.raises(ToolRejected, match="Unknown column"):
        tk.ds.check_columns(["coal_shar_elec"])
    assert "Europe" not in tk.ds.resolve_countries(None)  # aggregates excluded by default


def test_other_tools_run(ctx):
    tk = dt.DataToolkit(ctx)
    tk.compare_years(dt.CompareYearsArgs(countries=["DEU", "FRA"], columns=["coal_share_elec", "gas_share_elec"], years=[2020, 2023]))
    sig = tk.find_significant_changes(dt.SignificantArgs(column="renewables_share_elec", countries=["POL"]))
    assert len(sig["by_country"]["Poland"]["largest_changes"]) == 3
    agg = tk.aggregate(dt.AggregateArgs(columns=["coal_share_elec"], countries=["DEU"], group_by="period"))
    assert {g["period"] for g in agg["groups"]} == {"2010-2014", "2015-2019", "2020-2024"}
    tk.correlation(dt.CorrelationArgs(x="coal_share_elec", y="renewables_share_elec", countries=["DEU", "POL"]))
    r = tk.rank_countries(dt.RankArgs(column="nuclear_share_elec", year=2023))
    assert r["ranking"][0]["country"] == "France"


def test_charts(ctx):
    ds = dt.Dataset(ctx)
    ct = ChartToolkit(ctx, ds)
    sh = ["coal_share_elec", "gas_share_elec", "nuclear_share_elec", "renewables_share_elec"]
    outs = [
        ct.line_chart(LineArgs(columns=["coal_share_elec"], countries=["DEU", "FRA", "POL"], title="Coal share",
                               highlight_periods=[{"start": 2015, "end": 2017, "label": "test"}])),
        ct.bar_chart(BarArgs(columns=sh, countries=["DEU", "FRA", "POL"], years=[2020, 2023], mode="stacked",
                             add_other=True, title="Mix 2020 vs 2023")),
        ct.bar_chart(BarArgs(columns=["renewables_share_elec"], countries=["DEU", "FRA", "POL"], years=[2010, 2023],
                             title="Renewables grouped")),
        ct.change_chart(ChangeChartArgs(columns=sh, countries=["DEU", "FRA", "POL"], start_year=2020, end_year=2023,
                                        title="Change 2020-2023")),
        ct.scatter_chart(ScatterArgs(x="coal_share_elec", y="renewables_share_elec", countries=["DEU", "POL"],
                                     title="Coal vs renewables")),
        ct.stacked_area_chart(AreaArgs(columns=sh, countries=["DEU", "FRA", "POL"], title="Mix over time")),
    ]
    for o in outs:
        assert (ctx.run_dir / o["path"]).stat().st_size > 10_000
    assert len({o["kind"] for o in outs}) >= 4
    with pytest.raises(ToolRejected, match="different units"):
        ct.line_chart(LineArgs(columns=["coal_share_elec", "electricity_generation"], countries=["DEU"], title="x"))


def test_number_verification(ctx):
    ctx.record_computed({"a": 17.634, "b": -9.8})
    bad = unsupported_numbers(ctx, "Coal fell by 17.6 pp and 9.8 pp in 2019; then 42.0% appeared. Three countries.")
    assert bad == ["42.0 %"]
    assert unsupported_numbers(ctx, "Downloaded on 2026-12-21 at 16:27; law of 26 July 2017; gCO2/kWh.") == []


def test_verify_report_links_and_sections(ctx):
    ctx.register_source("https://example.org/a", title="A")
    v = verify_report(ctx, "## Summary\nSee [A](https://example.org/a) and [B](https://evil.example/b).")
    assert any("evil.example" in i for i in v["issues"])
    assert any("missing report sections" in i for i in v["issues"])


def test_placeholder_keys_ignored(monkeypatch):
    from report_agent.config import Settings
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-...")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-...")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    s = Settings.from_env()
    assert s.tavily_api_key is None and s.llm_api_key is None


def test_console_logging_survives_bad_encoding(ctx, monkeypatch):
    import io
    import sys
    buf = io.TextIOWrapper(io.BytesIO(), encoding="cp1251")
    monkeypatch.setattr(sys, "stderr", buf)
    ctx.logger.echo = True
    ctx.logger.log("tool_call", agent="web_researcher", session_id="x", tool="web_search",
                   args={"query": "Polska węgiel Atomausstieg ≥ 2023"})


def test_tavily_401_falls_back_to_ddg(ctx, monkeypatch):
    import requests
    from report_agent.tools import web_tools as wt

    def bad_tavily(self, a):
        resp = requests.Response()
        resp.status_code = 401
        raise requests.HTTPError("401 Unauthorized", response=resp)

    ctx.settings.tavily_api_key = "tvly-wrong"
    monkeypatch.setattr(wt.WebToolkit, "_tavily", bad_tavily)
    monkeypatch.setattr(wt.WebToolkit, "_ddg", lambda self, a: [{"title": "T", "url": "https://x.org/a",
                                                                 "snippet": "", "published_date": None}])
    monkeypatch.setitem(__import__("sys").modules, "ddgs", type(__import__("sys"))("ddgs"))
    out = wt.WebToolkit(ctx).web_search(wt.SearchArgs(query="q"))
    assert out["provider"] == "ddg" and ctx.settings.tavily_api_key is None and ctx.has_source("https://x.org/a")


def test_url_check_allows_vpn_fake_ip(monkeypatch):
    import socket
    from report_agent.tools import web_tools as wt
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: [(0, 0, 0, "", ("198.18.0.42", 0))])
    wt._check_public_url("https://www.iea.org/reports/x")  # fake-ip from a VPN client: allowed
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: [(0, 0, 0, "", ("192.168.1.1", 0))])
    with pytest.raises(ToolRejected, match="local-network"):
        wt._check_public_url("https://router.example/")
    with pytest.raises(ToolRejected, match="absolute"):
        wt._check_public_url("/go/v1/AT33I0ntZ")


def test_ddg_links_cleaned():
    from report_agent.tools.web_tools import WebToolkit
    rows = [{"url": "/go/v1/AT33I0ntZEbz"}, {"url": "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.iea.org%2Fa&rut=x"},
            {"url": "https://ember-energy.org/b"}]
    assert [r["url"] for r in WebToolkit._ddg_clean(rows)] == ["https://www.iea.org/a", "https://ember-energy.org/b"]


def test_report_written_in_sections(ctx):
    from report_agent.tools.report_tools import ReportToolkit, SaveReportArgs, WriteSectionArgs
    tk = ReportToolkit(ctx, "m")
    with pytest.raises(ToolRejected):
        tk.save_report(SaveReportArgs(title="T"))
    for i, h in enumerate(["Summary", "Dataset", "Data analysis", "External information", "Discussion",
                           "Conclusions", "Limitations", "Sources"], 1):
        tk.write_section(WriteSectionArgs(order=i, heading=h, markdown=f"text {h}"))
    tk.write_section(WriteSectionArgs(order=1, heading="Summary", markdown="rewritten"))
    out = tk.save_report(SaveReportArgs(title="T"))
    md = (ctx.run_dir / "report.md").read_text()
    assert "rewritten" in md and md.index("## Summary") < md.index("## Sources")
    assert out["verification"]["ok"], out["verification"]


def test_derived_metrics(ctx):
    tk = dt.DataToolkit(ctx)
    sh = ["coal_share_elec", "gas_share_elec", "nuclear_share_elec", "renewables_share_elec"]
    h = tk.derived_metrics(dt.DerivedArgs(operation="hhi", columns=sh, countries=["POL"], years=[2023]))
    df = tk.ds.df
    r = df[(df.country == "Poland") & (df.year == 2023)][sh]
    assert h["rows"][0]["value"] == pytest.approx(float((r ** 2).sum(axis=1).iloc[0]), abs=1e-3)
    s = tk.derived_metrics(dt.DerivedArgs(operation="cross_country_spread", columns=["coal_share_elec"],
                                          countries=["DEU", "FRA", "POL"], years=[2020]))
    assert s["rows"][0]["max_country"] == "Poland" and s["rows"][0]["spread"] > 50
    d = tk.derived_metrics(dt.DerivedArgs(operation="difference_between_countries", columns=["coal_share_elec"],
                                          countries=["DEU", "POL"], years=[2023], base_country="DEU"))
    assert d["rows"][0]["country"] == "Poland"
    g = tk.aggregate(dt.AggregateArgs(columns=["coal_share_elec"], countries=["DEU"], aggs=["min", "max", "range"]))
    assert "coal_share_elec__range" in g["groups"][0]


def test_analysis_text_numbers_checked(ctx):
    from report_agent.tools.submission import AnalysisSubmission, SubmissionToolkit
    tk = dt.DataToolkit(ctx)
    tk.compute_change(dt.ChangeArgs(countries=["DEU"], columns=["coal_share_elec"], start_year=2010, end_year=2023))
    sub = SubmissionToolkit(ctx)
    a = AnalysisSubmission(data_description="d", calculations_performed=[], key_metrics=[], charts=[],
                           findings=["HHI for Poland was 7648.47 in 2010"], limitations=[], open_questions=[])
    with pytest.raises(ToolRejected, match="7648.47"):
        sub.submit_analysis(a)


def test_fetch_only_search_results(ctx):
    from report_agent.tools.web_tools import FetchArgs, WebToolkit
    with pytest.raises(ToolRejected, match="only opens URLs returned by web_search"):
        WebToolkit(ctx).fetch_page(FetchArgs(url="https://www.iea.org/guessed"))


def test_checker_false_positives(ctx):
    ctx.register_source("https://x.org/a", title="A")
    ctx.record_external([28500])
    txt = "Raw file SHA-256 `77b3db513f02f5fffb69fe0283`; about 28,500 turbines; CO2 intensity."
    assert unsupported_numbers(ctx, txt) == []
