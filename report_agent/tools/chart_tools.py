"""Chart tools for the data_analyst subagent (matplotlib, static PNG).

Design rules applied to every chart: a title, axis labels with units, one y-axis,
thin marks, recessive grid, fixed categorical colors that follow the entity
(a country or energy source keeps its color across charts), a legend for 2+ series,
and a source line under the plot.
"""
from __future__ import annotations

import re
import threading
from typing import Literal

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from ..context import RunContext  # noqa: E402
from ..runtime import Tool, ToolRejected  # noqa: E402
from .data_tools import Dataset, _clean, change_unit, unit_for  # noqa: E402

_PLOT_LOCK = threading.Lock()  # matplotlib's pyplot state is not thread-safe

# Validated categorical palette (light surface), fixed order.
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER_GRAY = "#b5b5b5"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"

# Energy sources keep one color everywhere (canonical stack order = slot order).
# The four main sources take consecutive slots so stacked neighbours are a validated adjacent pair.
SOURCE_ORDER = ["coal", "gas", "nuclear", "renewables", "oil", "hydro", "wind", "solar"]


def _source_key(col: str) -> str | None:
    base = col.split("_")[0]
    return base if base in SOURCE_ORDER else None


def series_color(name: str, position: int) -> str:
    key = _source_key(name)
    if key:
        return PALETTE[SOURCE_ORDER.index(key)]
    return PALETTE[position % len(PALETTE)] if position < len(PALETTE) else OTHER_GRAY


def ink_on(fill: str) -> str:
    """Dark text on light fills, white on dark fills."""
    r, g, b = (int(fill[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return TEXT if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.55 else "white"


def pretty(col: str) -> str:
    return col.replace("_share_elec", " share").replace("_", " ").capitalize()


def _style(ax, title, xlabel, ylabel):
    ax.set_title(title, loc="left", fontsize=13, color=TEXT, pad=12, fontweight="bold")
    ax.set_xlabel(xlabel, color=TEXT_2, fontsize=10)
    ax.set_ylabel(ylabel, color=TEXT_2, fontsize=10)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#cccccc")
    ax.tick_params(colors=TEXT_2, labelsize=9)


def _ensure_unit(label: str, unit: str) -> str:
    return label if "(" in label or unit.startswith("see") else f"{label} ({unit})"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:60] or "chart"


# ------------------------------------------------------------------ args
class LineArgs(BaseModel):
    columns: list[str] = Field(description="1-3 numeric columns sharing one unit")
    countries: list[str] = Field(description="1-8 countries (names or ISO3)")
    year_from: int | None = None
    year_to: int | None = None
    title: str
    y_label: str | None = Field(None, description="Axis label; unit is appended if missing")
    highlight_periods: list[dict] = Field(
        default_factory=list, description="Optional shaded spans: [{'start':2014,'end':2016,'label':'...'}]"
    )


class BarArgs(BaseModel):
    columns: list[str] = Field(description="Columns sharing one unit")
    countries: list[str]
    years: list[int] = Field(description="1-4 years")
    mode: Literal["grouped", "stacked"] = Field(
        "grouped",
        description="grouped: bars side by side (one column -> bars per year; one year -> bars per column). "
        "stacked: one bar per country-year, segments = columns (generation mix).",
    )
    add_other: bool = Field(False, description="stacked % shares only: add 'other' = 100 - sum")
    title: str
    y_label: str | None = None


class ChangeChartArgs(BaseModel):
    columns: list[str]
    countries: list[str]
    start_year: int
    end_year: int
    title: str


class ScatterArgs(BaseModel):
    x: str
    y: str
    countries: list[str] = Field(description="Up to 3 countries")
    year_from: int | None = None
    year_to: int | None = None
    title: str
    x_label: str | None = None
    y_label: str | None = None


class AreaArgs(BaseModel):
    columns: list[str] = Field(description="Share columns that do not overlap, e.g. coal, gas, nuclear, renewables")
    countries: list[str] = Field(description="1-4 countries, one panel each")
    year_from: int | None = None
    year_to: int | None = None
    add_other: bool = True
    title: str


# ------------------------------------------------------------------ toolkit
class ChartToolkit:
    def __init__(self, ctx: RunContext, dataset: Dataset):
        self.ctx = ctx
        self.ds = dataset

    def _save(self, fig, title: str, kind: str, description: str, plotted: dict) -> dict:
        name = _slug(title)
        path = self.ctx.charts_dir / f"{name}.png"
        i = 2
        while path.exists():
            path = self.ctx.charts_dir / f"{name}_{i}.png"
            i += 1
        meta = self.ds.meta()
        src = meta.get("source_name", "Our World in Data - Energy")
        fig.text(0.01, 0.01, f"Source: {src}", fontsize=8, color=TEXT_2, ha="left", va="bottom")
        fig.savefig(path, dpi=150, facecolor="white", bbox_inches="tight", pad_inches=0.25)
        plt.close(fig)
        rel = f"charts/{path.name}"
        info = {"path": rel, "title": title, "kind": kind, "auto_description": description}
        with self.ctx.lock:
            self.ctx.charts[rel] = info
        plotted = _clean(plotted)
        self.ctx.record_computed(plotted)
        return {**info, "plotted_values": plotted}

    def _units(self, cols):
        units = {unit_for(c) for c in cols}
        if len(units) > 1:
            raise ToolRejected(f"Columns have different units {units}; one chart = one y-axis. Make separate charts.")
        return units.pop()

    # line chart: change over time
    def line_chart(self, a: LineArgs) -> dict:
        if not 1 <= len(a.columns) <= 3:
            raise ToolRejected("Use 1-3 columns")
        unit = self._units(a.columns)
        sub = self.ds.subset(a.countries, a.columns, a.year_from, a.year_to)
        countries = list(dict.fromkeys(self.ds.resolve_countries(a.countries)))
        if len(countries) * len(a.columns) > 8:
            raise ToolRejected("More than 8 lines; reduce countries or columns")
        styles = ["-", "--", ":"]
        with _PLOT_LOCK:
            fig, ax = plt.subplots(figsize=(9, 5.2))
            fig.subplots_adjust(bottom=0.14, right=0.80)
            plotted = {}
            n_series = 0
            ends = []
            for ci, country in enumerate(countries):
                g = sub[sub["country"] == country]
                for k, col in enumerate(a.columns):
                    s = g[["year", col]].dropna()
                    if s.empty:
                        continue
                    color = PALETTE[ci] if len(a.columns) == 1 or len(countries) > 1 else series_color(col, k)
                    label = country if len(a.columns) == 1 else f"{country}: {pretty(col)}"
                    ax.plot(s["year"].astype(int), s[col], color=color, linewidth=2,
                            linestyle=styles[k] if len(countries) > 1 else "-",
                            marker="o", markersize=3.5, label=label)
                    plotted[label] = {int(y): v for y, v in zip(s["year"], s[col])}
                    ends.append((int(s["year"].iloc[-1]), float(s[col].iloc[-1]), label, color))
                    n_series += 1
            for p in a.highlight_periods:
                try:
                    ax.axvspan(float(p["start"]) - 0.5, float(p["end"]) + 0.5, color="#f2f2f2", zorder=0)
                    ax.text(float(p["start"]) - 0.4, ax.get_ylim()[1], str(p.get("label", ""))[:40],
                            fontsize=8, color=TEXT_2, va="top")
                except Exception:
                    pass
            # direct end labels when <= 4 series and they sit apart; legend otherwise / always for >= 2
            if 2 <= n_series <= 4:
                ys = sorted(e[1] for e in ends)
                span = (ax.get_ylim()[1] - ax.get_ylim()[0]) or 1
                if all(b - a_ >= 0.05 * span for a_, b in zip(ys, ys[1:])):
                    for x, y, label, color in ends:
                        ax.annotate(label, (x, y), xytext=(6, 0), textcoords="offset points",
                                    va="center", fontsize=9, color=TEXT)
            if n_series >= 2:
                ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
            ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(integer=True))
            ylab = _ensure_unit(a.y_label or (pretty(a.columns[0]) if len(a.columns) == 1 else "Value"), unit)
            _style(ax, a.title, "Year", ylab)
            desc = f"Line chart of {', '.join(a.columns)} for {', '.join(countries)}, {int(sub['year'].min())}-{int(sub['year'].max())}."
            return self._save(fig, a.title, "line", desc, plotted)

    # bar chart: comparison of categories
    def bar_chart(self, a: BarArgs) -> dict:
        unit = self._units(a.columns)
        if not 1 <= len(a.years) <= 4:
            raise ToolRejected("Use 1-4 years")
        sub = self.ds.subset(a.countries, a.columns, min(a.years), max(a.years))
        sub = sub[sub["year"].isin(a.years)]
        countries = self.ds.resolve_countries(a.countries)
        plotted = {}
        with _PLOT_LOCK:
            fig, ax = plt.subplots(figsize=(9, 5.2))
            fig.subplots_adjust(bottom=0.16, right=0.80)
            if a.mode == "grouped":
                if len(a.columns) == 1:
                    groups, series = countries, [str(y) for y in a.years]
                    val = lambda c, s: sub[(sub.country == c) & (sub.year == int(s))][a.columns[0]]
                    colors = [PALETTE[i] for i in range(len(series))]
                elif len(a.years) == 1:
                    groups, series = countries, a.columns
                    val = lambda c, s: sub[(sub.country == c)][s]
                    colors = [series_color(s, i) for i, s in enumerate(series)]
                else:
                    raise ToolRejected("grouped mode: give either one column or one year")
                n = len(series)
                width = 0.8 / n
                x = np.arange(len(groups))
                for i, s in enumerate(series):
                    vals = [float(val(c, s).iloc[0]) if len(val(c, s).dropna()) else np.nan for c in groups]
                    bars = ax.bar(x + (i - (n - 1) / 2) * width, vals, width * 0.92, color=colors[i],
                                  label=pretty(s) if s in a.columns else s, edgecolor="white", linewidth=1)
                    if len(groups) * n <= 16:
                        ax.bar_label(bars, fmt="%.1f", fontsize=8, color=TEXT, padding=2)
                    plotted[str(s)] = dict(zip(groups, vals))
                ax.set_xticks(x, groups)
                xlab = "Country"
            else:  # stacked mix
                cols = list(a.columns)
                rows = []
                for c in countries:
                    for y in a.years:
                        r = sub[(sub.country == c) & (sub.year == y)]
                        if r.empty:
                            continue
                        vals = {col: float(r[col].iloc[0]) if pd.notna(r[col].iloc[0]) else 0.0 for col in cols}
                        if a.add_other and unit == "%":
                            vals["other"] = max(0.0, 100 - sum(vals.values()))
                        rows.append((f"{c}\n{y}", vals))
                if not rows:
                    raise ToolRejected("No data for these countries/years")
                labels = [r[0] for r in rows]
                x = np.arange(len(rows))
                bottom = np.zeros(len(rows))
                seg_cols = cols + (["other"] if a.add_other and unit == "%" else [])
                for i, col in enumerate(seg_cols):
                    vals = np.array([r[1][col] for r in rows])
                    color = OTHER_GRAY if col == "other" else series_color(col, i)
                    bars = ax.bar(x, vals, 0.62, bottom=bottom, color=color, label=pretty(col),
                                  edgecolor="white", linewidth=1.5)
                    for xi, (v, b) in enumerate(zip(vals, bottom)):
                        if v >= 7:
                            ax.text(xi, b + v / 2, f"{v:.0f}", ha="center", va="center", fontsize=8,
                                    color=ink_on(color))
                    bottom += vals
                    plotted[col] = dict(zip([l.replace("\n", " ") for l in labels], vals.tolist()))
                ax.set_xticks(x, labels)
                xlab = "Country and year"
            if len(plotted) >= 2:
                ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
            ylab = _ensure_unit(a.y_label or (pretty(a.columns[0]) if len(a.columns) == 1 else "Share of electricity"), unit)
            _style(ax, a.title, xlab, ylab)
            kind = "bar (grouped)" if a.mode == "grouped" else "bar (stacked)"
            desc = f"{kind} chart of {', '.join(a.columns)} for {', '.join(countries)} in {', '.join(map(str, a.years))}."
            return self._save(fig, a.title, kind, desc, plotted)

    # diverging horizontal bars: change between two years
    def change_chart(self, a: ChangeChartArgs) -> dict:
        unit = self._units(a.columns)
        sub = self.ds.subset(a.countries, a.columns, a.start_year, a.end_year)
        countries = self.ds.resolve_countries(a.countries)
        plotted = {}
        with _PLOT_LOCK:
            fig, ax = plt.subplots(figsize=(9, 1.4 + 0.55 * len(countries) * len(a.columns) ** 0.5 + 2))
            fig.subplots_adjust(bottom=0.16, left=0.16, right=0.80)
            n = len(a.columns)
            h = 0.8 / n
            y = np.arange(len(countries))
            for i, col in enumerate(a.columns):
                vals = []
                for c in countries:
                    g = sub[sub.country == c].set_index("year")[col]
                    vals.append(float(g.get(a.end_year, np.nan) - g.get(a.start_year, np.nan)))
                bars = ax.barh(y + (i - (n - 1) / 2) * h, vals, h * 0.9, color=series_color(col, i),
                               label=pretty(col), edgecolor="white", linewidth=1)
                ax.bar_label(bars, fmt="%+.1f", fontsize=8, color=TEXT, padding=3)
                plotted[col] = dict(zip(countries, vals))
            ax.axvline(0, color="#999999", linewidth=1)
            ax.set_yticks(y, countries)
            ax.invert_yaxis()
            if n >= 2:
                ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
            _style(ax, a.title, f"Change {a.start_year}-{a.end_year} ({change_unit(a.columns[0])})", "")
            ax.grid(axis="x", color=GRID, linewidth=0.8)
            ax.grid(axis="y", visible=False)
            desc = f"Diverging bar chart: change of {', '.join(a.columns)} between {a.start_year} and {a.end_year}."
            return self._save(fig, a.title, "bar (change)", desc, plotted)

    # scatter: relationship between two metrics
    def scatter_chart(self, a: ScatterArgs) -> dict:
        sub = self.ds.subset(a.countries, [a.x, a.y], a.year_from, a.year_to).dropna()
        countries = self.ds.resolve_countries(a.countries)
        if len(countries) > 3:
            raise ToolRejected("Scatter supports up to 3 countries (colour distinguishability)")
        plotted = {}
        with _PLOT_LOCK:
            fig, ax = plt.subplots(figsize=(8, 5.6))
            fig.subplots_adjust(bottom=0.14, right=0.80)
            for i, c in enumerate(countries):
                g = sub[sub.country == c]
                ax.scatter(g[a.x], g[a.y], s=42, color=PALETTE[i], edgecolor="white", linewidth=1.5, label=c, zorder=3)
                ax.plot(g[a.x], g[a.y], color=PALETTE[i], linewidth=0.8, alpha=0.5)
                for _, r in g.iloc[[0, -1]].iterrows():
                    ax.annotate(str(int(r["year"])), (r[a.x], r[a.y]), xytext=(4, 4),
                                textcoords="offset points", fontsize=8, color=TEXT_2)
                plotted[c] = {int(y): [xv, yv] for y, xv, yv in zip(g["year"], g[a.x], g[a.y])}
            if len(countries) >= 2:
                ax.legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
            _style(ax, a.title, _ensure_unit(a.x_label or pretty(a.x), unit_for(a.x)),
                   _ensure_unit(a.y_label or pretty(a.y), unit_for(a.y)))
            ax.grid(axis="x", color=GRID, linewidth=0.8)
            desc = f"Scatter of {a.y} vs {a.x} by country; labels mark first and last year."
            return self._save(fig, a.title, "scatter", desc, plotted)

    # stacked area small multiples: structure of the mix over time
    def stacked_area_chart(self, a: AreaArgs) -> dict:
        unit = self._units(a.columns)
        if unit != "%":
            raise ToolRejected("stacked_area_chart is for % share columns")
        countries = self.ds.resolve_countries(a.countries)
        if not 1 <= len(countries) <= 4:
            raise ToolRejected("Use 1-4 countries")
        sub = self.ds.subset(countries, a.columns, a.year_from, a.year_to)
        plotted = {}
        with _PLOT_LOCK:
            fig, axes = plt.subplots(1, len(countries), figsize=(4.2 * len(countries) + 1.5, 4.8), sharey=True,
                                     squeeze=False)
            fig.subplots_adjust(bottom=0.18, top=0.82, right=0.86, wspace=0.08)
            for ax, c in zip(axes[0], countries):
                g = sub[sub.country == c].fillna(0)
                years = g["year"].astype(int).values
                layers = [g[col].values for col in a.columns]
                labels = [pretty(col) for col in a.columns]
                colors = [series_color(col, i) for i, col in enumerate(a.columns)]
                if a.add_other:
                    layers.append(np.clip(100 - np.sum(layers, axis=0), 0, None))
                    labels.append("Other")
                    colors.append(OTHER_GRAY)
                ax.stackplot(years, layers, labels=labels, colors=colors, edgecolor="white", linewidth=1)
                ax.set_title(c, fontsize=11, color=TEXT, loc="left")
                ax.set_ylim(0, 100)
                for side in ("top", "right"):
                    ax.spines[side].set_visible(False)
                ax.tick_params(colors=TEXT_2, labelsize=8)
                ax.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(5, integer=True))
                plotted[c] = {col: dict(zip(years.tolist(), g[col].tolist())) for col in a.columns}
            axes[0][0].set_ylabel("Share of electricity generation (%)", color=TEXT_2, fontsize=10)
            for ax in axes[0]:
                ax.set_xlabel("Year", color=TEXT_2, fontsize=9)
            axes[0][-1].legend(frameon=False, fontsize=9, loc="upper left", bbox_to_anchor=(1.0, 1.0))
            fig.suptitle(a.title, x=0.01, ha="left", fontsize=13, color=TEXT, fontweight="bold")
            desc = f"Stacked area small multiples of {', '.join(a.columns)} (+other) for {', '.join(countries)}."
            return self._save(fig, a.title, "stacked area", desc, plotted)

    def tools(self) -> list[Tool]:
        return [
            Tool("line_chart", "Line chart of 1-3 columns over time for up to 8 series; optional shaded periods. "
                 "Saves PNG and returns its path.", LineArgs, self.line_chart),
            Tool("bar_chart", "Bar chart comparing countries/years/columns, grouped or stacked (generation mix). "
                 "Saves PNG and returns its path.", BarArgs, self.bar_chart),
            Tool("change_chart", "Diverging horizontal bar chart of change between two years per country and column.",
                 ChangeChartArgs, self.change_chart),
            Tool("scatter_chart", "Scatter plot of two metrics (relationship), up to 3 countries.", ScatterArgs,
                 self.scatter_chart),
            Tool("stacked_area_chart", "Stacked-area small multiples showing the structure of the electricity mix "
                 "over time, one panel per country.", AreaArgs, self.stacked_area_chart),
        ]
