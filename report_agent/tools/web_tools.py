"""Web-research tools for the web_researcher subagent.

Search: Tavily REST API (TAVILY_API_KEY) or DuckDuckGo via the optional `ddgs`
package (no key). Page reading: requests + BeautifulSoup with publication-date
extraction from common meta tags.
"""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from typing import Literal
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup
from pydantic import BaseModel, Field

from ..context import RunContext
from ..runtime import Tool, ToolRejected

UA = "Mozilla/5.0 (compatible; lab03-report-agent/1.0; educational research bot)"
TAVILY_URL = "https://api.tavily.com/search"


class SearchArgs(BaseModel):
    query: str = Field(description="Specific search query (English or the country's language)")
    max_results: int = Field(5, ge=1, le=10)
    topic: Literal["general", "news"] = "general"
    start_date: str | None = Field(None, description="Optional YYYY-MM-DD lower bound on publication date")
    end_date: str | None = Field(None, description="Optional YYYY-MM-DD upper bound on publication date")


class FetchArgs(BaseModel):
    url: str
    max_chars: int = Field(5000, ge=500, le=12000)
    focus_keywords: list[str] = Field(default_factory=list,
                                      description="Paragraphs containing these words are returned first")


DATE_META = [
    ("meta", {"property": "article:published_time"}),
    ("meta", {"name": "article:published_time"}),
    ("meta", {"property": "og:published_time"}),
    ("meta", {"name": "date"}),
    ("meta", {"name": "DC.date.issued"}),
    ("meta", {"name": "dc.date"}),
    ("meta", {"name": "citation_publication_date"}),
    ("meta", {"name": "pubdate"}),
    ("meta", {"itemprop": "datePublished"}),
    ("meta", {"property": "article:modified_time"}),
]


def _published_date(soup: BeautifulSoup) -> str | None:
    for tag, attrs in DATE_META:
        el = soup.find(tag, attrs=attrs)
        if el and el.get("content"):
            return el["content"][:25]
    t = soup.find("time", attrs={"datetime": True})
    if t:
        return t["datetime"][:25]
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', str(soup)[:200000])
    return m.group(1)[:25] if m else None


# Ranges that VPN/proxy clients hand out as "fake IPs" for public sites (Clash, sing-box, v2ray
# fake-ip mode; Tailscale/CGNAT). They are not the user's local network, so they are allowed.
_FAKE_IP_NETS = [ipaddress.ip_network("198.18.0.0/15"), ipaddress.ip_network("100.64.0.0/10"),
                 ipaddress.ip_network("fc00::/7")]
_LOCAL_NETS = [ipaddress.ip_network(n) for n in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16",
                "0.0.0.0/8", "::1/128", "fe80::/10")]


def _check_public_url(url: str) -> None:
    """Refuse non-http(s) URLs and URLs that point into the local network (e.g. a router page)."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ToolRejected("Only absolute http(s) URLs are allowed (use a URL returned by web_search)")
    if os.getenv("ALLOW_PRIVATE_URLS", "").lower() in ("1", "true", "yes"):
        return
    try:
        infos = socket.getaddrinfo(p.hostname, None)
    except socket.gaierror:
        raise ToolRejected(f"Cannot resolve host {p.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if any(ip in n for n in _FAKE_IP_NETS if n.version == ip.version):
            continue
        if any(ip in n for n in _LOCAL_NETS if n.version == ip.version):
            raise ToolRejected(f"{p.hostname} resolves to a local-network address ({ip}); not allowed. "
                               "If this is wrong for your network, set ALLOW_PRIVATE_URLS=1")


class WebToolkit:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx

    # ---------------------------------------------------------------- search
    def _provider(self) -> str:
        p = self.ctx.settings.search_provider
        if p == "tavily" and not self.ctx.settings.tavily_api_key:
            p = "auto"
        if p == "auto":
            if self.ctx.settings.tavily_api_key:
                return "tavily"
            try:
                import ddgs  # noqa: F401
                return "ddg"
            except ImportError:
                return "none"
        return p

    def _tavily(self, a: SearchArgs) -> list[dict]:
        body = {
            "query": a.query, "max_results": a.max_results, "topic": a.topic,
            "search_depth": "basic", "include_published_date": True,
        }
        if a.start_date:
            body["start_date"] = a.start_date
        if a.end_date:
            body["end_date"] = a.end_date
        r = requests.post(TAVILY_URL, json=body, timeout=30,
                          headers={"Authorization": f"Bearer {self.ctx.settings.tavily_api_key}"})
        r.raise_for_status()
        return [
            {"title": x.get("title"), "url": x.get("url"), "snippet": (x.get("content") or "")[:600],
             "published_date": x.get("published_date"), "score": x.get("score")}
            for x in r.json().get("results", [])
        ]

    @staticmethod
    def _real_url(url: str | None) -> str | None:
        """Unwrap DuckDuckGo redirect links; return None for links that are not absolute URLs."""
        if not url:
            return None
        if "uddg=" in url:
            q = parse_qs(urlparse(url if "://" in url else "https://duckduckgo.com" + url).query)
            if q.get("uddg"):
                url = unquote(q["uddg"][0])
        if url.startswith("//"):
            url = "https:" + url
        return url if url.startswith(("http://", "https://")) else None

    @staticmethod
    def _ddg_clean(rows: list[dict]) -> list[dict]:
        out = []
        for r in rows:
            u = WebToolkit._real_url(r.get("url"))
            if u:
                out.append({**r, "url": u})
        return out

    def _ddg(self, a: SearchArgs) -> list[dict]:
        from ddgs import DDGS

        with DDGS() as d:
            if a.topic == "news":
                res = d.news(a.query, max_results=a.max_results)
                return [{"title": x.get("title"), "url": x.get("url"), "snippet": x.get("body", "")[:600],
                         "published_date": x.get("date")} for x in res]
            res = d.text(a.query, max_results=a.max_results)
            return [{"title": x.get("title"), "url": x.get("href"), "snippet": x.get("body", "")[:600],
                     "published_date": None} for x in res]

    def web_search(self, a: SearchArgs) -> dict:
        if "web_search" in self.ctx.settings.simulate_failures:
            self.ctx.search_failed += 1
            raise ConnectionError("Simulated failure: web search service unavailable (HTTP 503)")
        provider = self._provider()
        try:
            if provider == "tavily":
                try:
                    results = self._tavily(a)
                except requests.HTTPError as exc:
                    code = exc.response.status_code if exc.response is not None else None
                    if code not in (401, 403):
                        raise
                    # key rejected: stop using Tavily in this run and fall back to DuckDuckGo
                    self.ctx.settings.tavily_api_key = None
                    self.ctx.settings.search_provider = "auto"
                    provider = self._provider()
                    self.ctx.logger.log("search_provider_fallback", agent="web_researcher", session_id=None,
                                        reason=f"Tavily returned HTTP {code} (API key rejected)", new_provider=provider)
                    if provider != "ddg":
                        raise RuntimeError(f"Tavily rejected the API key (HTTP {code}) and DuckDuckGo "
                                           "(pip install ddgs) is not available") from exc
                    results = self._ddg_clean(self._ddg(a))
            elif provider == "ddg":
                raw = self._ddg(a)
                results = self._ddg_clean(raw)
                if raw and not results:
                    raise RuntimeError("DuckDuckGo returned only redirect links without real URLs; "
                                       "rephrase the query")
            else:
                raise RuntimeError("No search provider configured: set TAVILY_API_KEY or `pip install ddgs`")
        except Exception:
            self.ctx.search_failed += 1
            raise
        self.ctx.search_ok += 1
        for r in results:
            if r.get("url"):
                self.ctx.register_source(r["url"], title=r.get("title"), published_date=r.get("published_date"),
                                         query=a.query, found_by="search")
        return {"provider": provider, "query": a.query, "n_results": len(results), "results": results}

    # ---------------------------------------------------------------- fetch
    def fetch_page(self, a: FetchArgs) -> dict:
        if "fetch_page" in self.ctx.settings.simulate_failures:
            raise ConnectionError("Simulated failure: page retrieval unavailable")
        if not self.ctx.has_source(a.url):
            raise ToolRejected("fetch_page only opens URLs returned by web_search in this run "
                               "(do not type URLs from memory). Search first, then open a result.")
        _check_public_url(a.url)
        r = requests.get(a.url, timeout=25, headers={"User-Agent": UA}, allow_redirects=True)
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "pdf" in ctype:
            text, title, date = self._pdf_text(r.content), a.url.rsplit("/", 1)[-1], None
        else:
            soup = BeautifulSoup(r.text, "html.parser")
            title = (soup.title.string or "").strip() if soup.title else ""
            date = _published_date(soup)
            for t in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript"]):
                t.decompose()
            paras = [p.get_text(" ", strip=True) for p in soup.find_all(["p", "li", "h1", "h2", "h3", "td"])]
            paras = [p for p in paras if len(p) > 40]
            if a.focus_keywords:
                kw = [k.lower() for k in a.focus_keywords]
                hit = [p for p in paras if any(k in p.lower() for k in kw)]
                paras = hit + [p for p in paras if p not in hit]
            text = "\n".join(paras) or soup.get_text(" ", strip=True)
        self.ctx.register_source(a.url, title=title, published_date=date, fetched=True, found_by="fetch")
        if r.url != a.url:
            self.ctx.register_source(r.url, title=title, published_date=date, fetched=True, found_by="fetch")
        return {"url": a.url, "final_url": r.url, "title": title, "published_date": date,
                "n_chars": len(text), "text": text[: a.max_chars]}

    @staticmethod
    def _pdf_text(content: bytes) -> str:
        try:
            import io
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            return "\n".join((p.extract_text() or "") for p in reader.pages[:15])
        except ImportError:
            raise ToolRejected("PDF reading needs `pip install pypdf`; choose an HTML source instead")

    def tools(self) -> list[Tool]:
        return [
            Tool("web_search", "Search the web. Returns titles, URLs, snippets and publication dates when known.",
                 SearchArgs, self.web_search),
            Tool("fetch_page", "Download a web page (or PDF) and return its title, publication date and main text.",
                 FetchArgs, self.fetch_page),
        ]
