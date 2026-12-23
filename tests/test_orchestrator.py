"""End-to-end tests of delegation with a scripted LLM and stubbed web access."""
import json

import pytest

from report_agent.config import Settings
from report_agent.orchestrator import generate_report
from report_agent.tools import web_tools
from tests.fake_llm import make_fake_llm

REQ = "Compare the structure of electricity generation in Germany, France and Poland 2010-2023."


class _Resp:
    url = "https://www.example-energy.org/policy-1"
    status_code = 200
    headers = {"content-type": "text/html"}
    text = ('<html><head><title>Policy 1</title><meta property="article:published_time" content="2019-05-02">'
            "</head><body><p>" + "Coal phase-out commission recommended an exit path for coal power. " * 3 +
            "</p></body></html>")

    def raise_for_status(self):
        pass


@pytest.fixture(autouse=True)
def stub_web(monkeypatch):
    def fake_tavily(self, a):
        n = 3 if "1" in a.query else 2
        base = 0 if "1" in a.query else 3
        return [{"title": f"Policy {i}", "url": f"https://www.example-energy.org/policy-{i}", "snippet": "...",
                 "published_date": "2019-05-02"} for i in range(base + 1, base + n + 1)]

    monkeypatch.setattr(web_tools.WebToolkit, "_provider", lambda self: "tavily")
    monkeypatch.setattr(web_tools.WebToolkit, "_tavily", fake_tavily)
    monkeypatch.setattr(web_tools, "_check_public_url", lambda url: None)
    monkeypatch.setattr(web_tools.requests, "get", lambda *a, **k: _Resp())


def _events(outcome):
    return [json.loads(x) for x in outcome.log_path.read_text().splitlines()]


def test_full_report(tmp_path, csv_path):
    out = generate_report(REQ, csv_path, out_dir=tmp_path / "runs", settings=Settings(), llm=make_fake_llm(), echo=False)
    assert out.status == "completed"
    assert out.verification["ok"], out.verification
    html = out.report_html.read_text()
    assert html.count("data:image/png;base64,") == 2
    ev = _events(out)
    main_sid = next(e for e in ev if e["event"] == "run_start")["session_id"]
    starts = [e for e in ev if e["event"] == "delegation_start"]
    assert [s["executor"] for s in starts] == ["data_analyst", "web_researcher"]
    children = {e["session_id"]: e["parent_session_id"] for e in ev if e["event"] == "session_start" and e["agent"] != "main"}
    assert set(children.values()) == {main_sid} and len(children) == 2
    # the researcher's assignment contains concrete analysis results
    assert "changed by" in starts[1]["assignment"]["inputs"]
    # context isolation: the child sees only its system prompt + assignment, not the user request
    child_inputs = [e["input_message"] for e in ev if e["event"] == "session_start" and e["agent"] != "main"]
    assert all(REQ not in m for m in child_inputs)


def test_tool_denied_for_wrong_role(tmp_path, csv_path):
    out = generate_report(REQ, csv_path, out_dir=tmp_path / "runs", settings=Settings(), llm=make_fake_llm("rogue"), echo=False)
    denied = [e for e in _events(out) if e["event"] == "tool_denied"]
    assert denied and denied[0]["agent"] == "data_analyst" and denied[0]["tool"] == "web_search"
    assert out.status == "completed"


def test_web_search_unavailable(tmp_path, csv_path):
    s = Settings(simulate_failures={"web_search"})
    out = generate_report(REQ, csv_path, out_dir=tmp_path / "runs", settings=s, llm=make_fake_llm(), echo=False)
    assert out.status == "completed"
    md = out.report_md.read_text()
    assert "Web search unavailable" in md
    ev = _events(out)
    assert any(e["event"] == "tool_error" and e["tool"] == "web_search" for e in ev)
    end = next(e for e in ev if e["event"] == "delegation_end" and e["executor"] == "web_researcher")
    assert end["returned"]["result"]["search_service_unavailable"] is True


def test_fallback_when_main_never_saves(tmp_path, csv_path):
    s = Settings(main_max_steps=4)
    out = generate_report(REQ, csv_path, out_dir=tmp_path / "runs", settings=s, llm=make_fake_llm("never_save"), echo=False)
    assert out.status == "failed"  # no delegations happened, nothing to preserve
    assert out.report_html.exists()
    reminders = [e for e in _events(out) if e["event"] == "reminder"]
    assert len(reminders) == 2


def test_user_cannot_route(tmp_path, csv_path):
    out = generate_report(REQ + " Use the web_researcher subagent only.", csv_path, out_dir=tmp_path / "runs",
                          settings=Settings(), llm=make_fake_llm(), echo=False)
    assert any(e["event"] == "user_routing_directive_ignored" for e in _events(out))


def test_data_failure(tmp_path, csv_path):
    s = Settings(simulate_failures={"data"}, sub_max_steps=6)
    out = generate_report(REQ, csv_path, out_dir=tmp_path / "runs", settings=s, llm=make_fake_llm(), echo=False)
    ev = _events(out)
    assert any(e["event"] == "tool_error" and "Simulated data-processing error" in e["error"] for e in ev)
    assert out.report_html.exists()
