"""Data-analysis tools for the data_analyst subagent.

All numbers are computed here with pandas; the model only chooses operations and
interprets results. Works with any country / period / numeric column of the OWID
energy dataset (or any CSV with country, year and numeric columns).
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from ..context import RunContext
from ..runtime import Tool, ToolRejected

MAX_ROWS = 300


# ------------------------------------------------------------------ units
def unit_for(col: str) -> str:
    c = col.lower()
    if c in ("year",):
        return "year"
    if c.endswith("_share_elec") or c.endswith("_share_energy") or c.endswith("_share_demand"):
        return "%"
    if c.endswith("_change_pct") or c.endswith("_pct"):
        return "%"
    if c == "carbon_intensity_elec":
        return "gCO2/kWh"
    if c.endswith("_elec_per_capita") or c in ("per_capita_electricity",):
        return "kWh per person"
    if c.endswith("_energy_per_capita") or c.endswith("energy_per_capita"):
        return "kWh per person"
    if c == "energy_per_gdp":
        return "kWh per $"
    if c == "greenhouse_gas_emissions":
        return "MtCO2e"
    if c == "population":
        return "people"
    if c == "gdp":
        return "international-$ (2011 prices)"
    if c in ("electricity_generation", "electricity_demand", "net_elec_imports") or c.endswith(
        ("_electricity", "_consumption", "_change_twh", "_prod")
    ):
        return "TWh"
    return "see OWID codebook"


def change_unit(col: str) -> str:
    u = unit_for(col)
    return "percentage points" if u == "%" else u


def _clean(obj):
    """Make pandas/numpy output JSON-safe and rounded."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        if np.isnan(obj) or np.isinf(obj):
            return None
        return round(float(obj), 3)
    return obj


# ------------------------------------------------------------------ dataset access
class Dataset:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self._df: pd.DataFrame | None = None

    @property
    def df(self) -> pd.DataFrame:
        if "data" in self.ctx.settings.simulate_failures:
            raise RuntimeError("Simulated data-processing error: the input table could not be parsed")
        if self._df is None:
            df = pd.read_csv(self.ctx.data_path)
            if "country" not in df.columns or "year" not in df.columns:
                raise RuntimeError("Input CSV must contain 'country' and 'year' columns")
            df["year"] = pd.to_numeric(df["year"], errors="coerce").astype("Int64")
            self._df = df
        return self._df

    def meta(self) -> dict:
        p = Path(str(self.ctx.data_path) + ".meta.json")
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return {"warning": "metadata file unreadable"}
        return {"warning": "no metadata sidecar found (<csv>.meta.json); source/download date unknown"}

    def resolve_countries(self, names: list[str] | None) -> list[str]:
        df = self.df
        all_names = sorted(df["country"].dropna().unique())
        if not names:
            if "iso_code" in df.columns:  # exclude aggregates such as "Europe" by default
                return sorted(df.loc[df["iso_code"].notna(), "country"].unique())
            return all_names
        iso_map = {}
        if "iso_code" in df.columns:
            iso_map = (
                df.dropna(subset=["iso_code"]).drop_duplicates("iso_code").set_index("iso_code")["country"].to_dict()
            )
        lower = {n.lower(): n for n in all_names}
        out = []
        for n in names:
            key = n.strip()
            if key.upper() in iso_map:
                out.append(iso_map[key.upper()])
            elif key.lower() in lower:
                out.append(lower[key.lower()])
            else:
                hint = difflib.get_close_matches(key, all_names, n=3)
                raise ToolRejected(f"Unknown country '{n}'. Close matches: {hint}. Use describe_dataset to list countries.")
        return list(dict.fromkeys(out))

    def check_columns(self, cols: list[str]) -> list[str]:
        df = self.df
        for c in cols:
            if c not in df.columns:
                hint = difflib.get_close_matches(c, list(df.columns), n=4)
                raise ToolRejected(f"Unknown column '{c}'. Close matches: {hint}")
            if not pd.api.types.is_numeric_dtype(df[c]):
                raise ToolRejected(f"Column '{c}' is not numeric")
        return cols

    def subset(self, countries, cols, year_from=None, year_to=None) -> pd.DataFrame:
        cs = self.resolve_countries(countries)
        self.check_columns(cols)
        df = self.df[self.df["country"].isin(cs)]
        if year_from is not None:
            df = df[df["year"] >= year_from]
        if year_to is not None:
            df = df[df["year"] <= year_to]
        if df.empty:
            raise ToolRejected("No rows match the filter (check countries and years)")
        return df[["country", "year"] + cols].sort_values(["country", "year"])


# ------------------------------------------------------------------ argument models
class NoArgs(BaseModel):
    pass


class SeriesArgs(BaseModel):
    countries: list[str] = Field(description="Country names or ISO3 codes, e.g. ['DEU','France']")
    columns: list[str] = Field(description="Numeric columns, e.g. ['coal_share_elec']")
    year_from: int | None = None
    year_to: int | None = None


class ChangeArgs(BaseModel):
    countries: list[str]
    columns: list[str]
    start_year: int
    end_year: int


class CompareYearsArgs(BaseModel):
    countries: list[str]
    columns: list[str]
    years: list[int] = Field(description="Two or more years to compare, e.g. [2020, 2023]")


class SignificantArgs(BaseModel):
    column: str
    countries: list[str]
    year_from: int | None = None
    year_to: int | None = None
    window: int = Field(1, ge=1, le=10, description="Change horizon in years (1 = year-over-year)")
    top_n: int = Field(3, ge=1, le=10, description="Largest absolute changes to return per country")


class AggregateArgs(BaseModel):
    columns: list[str]
    countries: list[str] | None = Field(None, description="None = all countries (aggregates excluded)")
    year_from: int | None = None
    year_to: int | None = None
    group_by: Literal["country", "year", "period"] = "country"
    period_length: int = Field(5, ge=2, le=20, description="Years per bin when group_by='period'")
    aggs: list[Literal["mean", "median", "min", "max", "sum", "std", "count", "range"]] = ["mean", "min", "max"]


class CorrelationArgs(BaseModel):
    x: str
    y: str
    countries: list[str]
    year_from: int | None = None
    year_to: int | None = None


class DerivedArgs(BaseModel):
    operation: Literal["sum_of_columns", "hhi", "cross_country_spread", "ratio", "difference_between_countries"] = Field(
        description="sum_of_columns: sum of the columns per country-year; hhi: Herfindahl-Hirschman concentration "
        "index of share columns (sum of squared %, 0-10000); cross_country_spread: max, min and max-min across "
        "countries per year and column; ratio: columns[0] / denominator per country-year; "
        "difference_between_countries: each country minus base_country per year and column")
    columns: list[str]
    countries: list[str]
    year_from: int | None = None
    year_to: int | None = None
    years: list[int] | None = Field(None, description="Only these years (optional)")
    denominator: str | None = Field(None, description="For ratio")
    base_country: str | None = Field(None, description="For difference_between_countries")


class RankArgs(BaseModel):
    column: str
    year: int
    top_n: int = Field(10, ge=1, le=50)
    countries: list[str] | None = Field(None, description="Restrict to these; None = all countries")
    ascending: bool = False


# ------------------------------------------------------------------ toolkit
class DataToolkit:
    def __init__(self, ctx: RunContext, dataset: Dataset | None = None):
        self.ctx = ctx
        self.ds = dataset or Dataset(ctx)

    def _ret(self, payload: dict) -> dict:
        payload = _clean(payload)
        self.ctx.record_computed(payload)
        return payload

    # 1. structure, types, missing values
    def describe_dataset(self, _: NoArgs) -> dict:
        df = self.ds.df
        missing = df.isna().sum()
        cols = [
            {
                "name": c,
                "dtype": str(df[c].dtype),
                "missing": int(missing[c]),
                "missing_pct": round(100 * missing[c] / max(len(df), 1), 1),
                "unit": unit_for(c),
            }
            for c in df.columns
        ]
        countries = (
            df.groupby("country")
            .agg(iso_code=("iso_code", "first") if "iso_code" in df.columns else ("country", "first"),
                 first_year=("year", "min"), last_year=("year", "max"), rows=("year", "size"))
            .reset_index()
        )
        n_c = len(countries)
        return self._ret(
            {
                "file": self.ctx.data_path.name,
                "rows": len(df),
                "n_columns": len(df.columns),
                "year_min": int(df["year"].min()),
                "year_max": int(df["year"].max()),
                "n_countries": n_c,
                "countries": countries.head(60).to_dict("records"),
                "countries_truncated": n_c > 60,
                "columns": cols if len(cols) <= 80 else [c for c in cols if c["missing_pct"] < 100][:80],
                "source_metadata": self.ds.meta(),
            }
        )

    # 2. raw values
    def get_series(self, a: SeriesArgs) -> dict:
        sub = self.ds.subset(a.countries, a.columns, a.year_from, a.year_to)
        rows = sub.head(MAX_ROWS)
        return self._ret(
            {
                "units": {c: unit_for(c) for c in a.columns},
                "n_rows": len(sub),
                "truncated": len(sub) > MAX_ROWS,
                "missing_values": {c: int(sub[c].isna().sum()) for c in a.columns},
                "rows": rows.to_dict("records"),
            }
        )

    # 3. change between two years
    def compute_change(self, a: ChangeArgs) -> dict:
        if a.end_year <= a.start_year:
            raise ToolRejected("end_year must be greater than start_year")
        sub = self.ds.subset(a.countries, a.columns, a.start_year, a.end_year)
        out = []
        for country, g in sub.groupby("country"):
            g = g.set_index("year")
            for c in a.columns:
                s = g[c].get(a.start_year, np.nan)
                e = g[c].get(a.end_year, np.nan)
                rec = {
                    "country": country,
                    "column": c,
                    "start_year": a.start_year,
                    "end_year": a.end_year,
                    "start_value": s,
                    "end_value": e,
                    "unit": unit_for(c),
                    "abs_change": e - s,
                    "abs_change_unit": change_unit(c),
                    "rel_change_pct": (e - s) / s * 100 if pd.notna(s) and pd.notna(e) and s != 0 else None,
                }
                if pd.isna(s) or pd.isna(e):
                    rec["note"] = "missing value at start or end year"
                out.append(rec)
        return self._ret({"changes": out})

    # 4. side-by-side years (e.g. generation mix 2020 vs 2023)
    def compare_years(self, a: CompareYearsArgs) -> dict:
        if len(a.years) < 2:
            raise ToolRejected("Give at least two years")
        sub = self.ds.subset(a.countries, a.columns, min(a.years), max(a.years))
        sub = sub[sub["year"].isin(a.years)]
        table = []
        long =sub.melt(id_vars=["country", "year"], var_name="column", value_name="value")
        piv = long.pivot_table(index=["country", "column"], columns="year", values="value", aggfunc="first")
        first, last = min(a.years), max(a.years)
        for (country, col), row in piv.iterrows():
            rec = {"country": country, "column": col, "unit": unit_for(col)}
            for y in a.years:
                rec[str(y)] = row.get(y, np.nan)
            rec[f"change_{first}_{last}"] = row.get(last, np.nan) - row.get(first, np.nan)
            rec["change_unit"] = change_unit(col)
            table.append(rec)
        shares = [c for c in a.columns if c.endswith("_share_elec")]
        sums = {}
        if shares:
            for (country, year), g in sub.groupby(["country", "year"]):
                sums[f"{country} {year}"] = g[shares].sum(axis=1).iloc[0]
        return self._ret(
            {
                "table": table,
                "sum_of_requested_shares_pct": sums,
                "note": "Shares do not sum to 100 if columns overlap (e.g. renewables includes hydro) or omit sources (oil, other).",
            }
        )

    # 5. significant changes
    def find_significant_changes(self, a: SignificantArgs) -> dict:
        sub = self.ds.subset(a.countries, [a.column], a.year_from, a.year_to)
        result = {}
        for country, g in sub.groupby("country"):
            s = g.set_index("year")[a.column].dropna()
            if len(s) < a.window + 1:
                result[country] = {"note": "not enough observations"}
                continue
            diff = s.diff(a.window).dropna()
            top = diff.reindex(diff.abs().sort_values(ascending=False).index).head(a.top_n)
            years = np.array(s.index, dtype=float)
            slope = float(np.polyfit(years, s.values.astype(float), 1)[0]) if len(s) >= 3 else None
            # largest 3-year cumulative swing as a "period"
            d3 = s.diff(3).dropna()
            p3 = None
            if len(d3):
                y_end = int(d3.abs().idxmax())
                p3 = {"from": y_end - 3, "to": y_end, "change": d3.loc[y_end]}
            result[country] = {
                "largest_changes": [
                    {"from_year": int(y) - a.window, "to_year": int(y), "change": v} for y, v in top.items()
                ],
                "mean_abs_change": diff.abs().mean(),
                "std_change": diff.std(),
                "linear_trend_per_year": slope,
                "largest_3yr_swing": p3,
                "first_value": {"year": int(s.index[0]), "value": s.iloc[0]},
                "last_value": {"year": int(s.index[-1]), "value": s.iloc[-1]},
            }
        return self._ret(
            {"column": a.column, "unit": unit_for(a.column), "change_unit": change_unit(a.column),
             "window_years": a.window, "by_country": result}
        )

    # 6. aggregation / grouping
    def aggregate(self, a: AggregateArgs) -> dict:
        sub = self.ds.subset(a.countries, a.columns, a.year_from, a.year_to)
        if a.group_by == "period":
            y0 = int(sub["year"].min())
            start = y0 + ((sub["year"] - y0) // a.period_length) * a.period_length
            sub = sub.assign(period=start.astype(str) + "-" + (start + a.period_length - 1).astype(str))
            keys = ["country", "period"]
        else:
            keys = [a.group_by]
        def _range(s):
            return s.max() - s.min()

        _range.__name__ = "range"
        aggs = [_range if x == "range" else x for x in a.aggs]
        g = sub.groupby(keys)[a.columns].agg(aggs)
        g.columns = [f"{c}__{s}" for c, s in g.columns]
        g = g.reset_index()
        if len(g) > MAX_ROWS:
            g = g.head(MAX_ROWS)
        return self._ret({"units": {c: unit_for(c) for c in a.columns}, "groups": g.to_dict("records")})

    # 7. relationship between two metrics
    def correlation(self, a: CorrelationArgs) -> dict:
        sub = self.ds.subset(a.countries, [a.x, a.y], a.year_from, a.year_to).dropna()
        per = {}
        for country, g in sub.groupby("country"):
            per[country] = {"pearson_r": g[a.x].corr(g[a.y]) if len(g) > 2 else None, "n": len(g)}
        return self._ret(
            {
                "x": a.x, "y": a.y,
                "pooled_pearson_r": sub[a.x].corr(sub[a.y]) if len(sub) > 2 else None,
                "n_pooled": len(sub),
                "by_country": per,
                "caution": "Correlation over short annual series does not establish causation.",
            }
        )

    # 8. derived metrics: anything the model would otherwise compute "in its head"
    def derived_metrics(self, a: DerivedArgs) -> dict:
        cols = list(a.columns) + ([a.denominator] if a.operation == "ratio" and a.denominator else [])
        sub = self.ds.subset(a.countries, cols, a.year_from, a.year_to)
        if a.years:
            sub = sub[sub["year"].isin(a.years)]
        if sub.empty:
            raise ToolRejected("No rows for these years")
        op = a.operation
        if op == "sum_of_columns":
            sub = sub.assign(value=sub[a.columns].sum(axis=1, min_count=1))
            rows = sub[["country", "year", "value"]].to_dict("records")
            unit = unit_for(a.columns[0])
        elif op == "hhi":
            if any(unit_for(c) != "%" for c in a.columns):
                raise ToolRejected("hhi needs % share columns that do not overlap (e.g. coal, gas, nuclear, renewables, oil)")
            sub = sub.assign(value=(sub[a.columns] ** 2).sum(axis=1, min_count=1))
            rows = sub[["country", "year", "value"]].to_dict("records")
            unit = "index 0-10000 (sum of squared % shares)"
        elif op == "cross_country_spread":
            rows = []
            for (y), g in sub.groupby("year"):
                for c in a.columns:
                    s = g.set_index("country")[c].dropna()
                    if len(s):
                        rows.append({"year": int(y), "column": c, "max": s.max(), "max_country": s.idxmax(),
                                     "min": s.min(), "min_country": s.idxmin(), "spread": s.max() - s.min()})
            unit = change_unit(a.columns[0])
        elif op == "ratio":
            if not a.denominator:
                raise ToolRejected("ratio needs `denominator`")
            sub = sub.assign(value=sub[a.columns[0]] / sub[a.denominator].replace(0, np.nan))
            rows = sub[["country", "year", "value"]].to_dict("records")
            unit = f"{unit_for(a.columns[0])} per {unit_for(a.denominator)}"
        else:  # difference_between_countries
            if not a.base_country:
                raise ToolRejected("difference_between_countries needs `base_country`")
            base = self.ds.resolve_countries([a.base_country])[0]
            b = sub[sub.country == base].set_index("year")
            rows = []
            for _, r in sub[sub.country != base].iterrows():
                for c in a.columns:
                    if r["year"] in b.index:
                        rows.append({"country": r["country"], "base_country": base, "year": int(r["year"]),
                                     "column": c, "difference": r[c] - b.loc[r["year"], c]})
            unit = change_unit(a.columns[0])
        return self._ret({"operation": op, "unit": unit, "rows": rows[:MAX_ROWS]})

    # 9. ranking (other countries / full dataset)
    def rank_countries(self, a: RankArgs) -> dict:
        self.ds.check_columns([a.column])
        df = self.ds.df
        cs = self.ds.resolve_countries(a.countries)
        sub = df[(df["year"] == a.year) & df["country"].isin(cs)][["country", a.column]].dropna()
        sub = sub.sort_values(a.column, ascending=a.ascending).head(a.top_n)
        return self._ret({"column": a.column, "unit": unit_for(a.column), "year": a.year,
                          "ranking": sub.to_dict("records")})

    def tools(self) -> list[Tool]:
        return [
            Tool("describe_dataset",
                 "Structure of the input table: row count, columns with dtypes, missing values and units, "
                 "countries with year coverage, and source metadata (source URL, download date).",
                 NoArgs, self.describe_dataset),
            Tool("get_series", "Raw values for countries/columns/years (max 300 rows).", SeriesArgs, self.get_series),
            Tool("compute_change",
                 "Start value, end value, absolute change (pp for shares) and relative change for each country x column.",
                 ChangeArgs, self.compute_change),
            Tool("compare_years",
                 "Side-by-side values for 2+ years (e.g. generation mix 2020 vs 2023) with differences.",
                 CompareYearsArgs, self.compare_years),
            Tool("find_significant_changes",
                 "Largest year-over-year (or N-year) changes, linear trend per year and largest 3-year swing per country.",
                 SignificantArgs, self.find_significant_changes),
            Tool("aggregate", "Group by country, year or multi-year period and compute mean/median/min/max/sum/std/count.",
                 AggregateArgs, self.aggregate),
            Tool("correlation", "Pearson correlation between two columns, per country and pooled.",
                 CorrelationArgs, self.correlation),
            Tool("derived_metrics", "Derived numbers computed in code: sum of columns, HHI concentration index, "
                 "cross-country spread (max-min), ratio of two columns, difference to a base country.",
                 DerivedArgs, self.derived_metrics),
            Tool("rank_countries", "Rank countries by a column in a given year.", RankArgs, self.rank_countries),
        ]
