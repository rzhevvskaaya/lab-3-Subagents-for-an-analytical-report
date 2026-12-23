#!/usr/bin/env python3
"""Download the OWID energy dataset and prepare the input CSV for the lab.

    python data/prepare_data.py                       # DEU, FRA, POL, 2010-2023
    python data/prepare_data.py --countries DEU ESP ITA --start 2000 --end 2023
    python data/prepare_data.py --source data/raw/owid-energy-data.csv   # use a local copy

Writes <out>.csv and <out>.csv.meta.json (source URL, download date, sha256,
period, units). The analyst reads the metadata and puts it into the report.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

URL = "https://owid-public.owid.io/data/energy/owid-energy-data.csv"
CODEBOOK = "https://github.com/owid/energy-data/blob/master/owid-energy-codebook.csv"
HERE = Path(__file__).resolve().parent

REQUIRED = ["country", "iso_code", "year", "electricity_generation", "coal_share_elec",
            "gas_share_elec", "nuclear_share_elec", "renewables_share_elec"]
EXTRA = ["oil_share_elec", "hydro_share_elec", "wind_share_elec", "solar_share_elec",
         "fossil_share_elec", "low_carbon_share_elec", "coal_electricity", "gas_electricity",
         "nuclear_electricity", "renewables_electricity", "wind_electricity", "solar_electricity",
         "electricity_demand", "net_elec_imports", "carbon_intensity_elec", "per_capita_electricity",
         "population"]
UNITS = {"electricity_generation": "TWh", "*_share_elec": "% of electricity generation",
         "*_electricity": "TWh", "electricity_demand": "TWh", "net_elec_imports": "TWh",
         "carbon_intensity_elec": "gCO2 per kWh", "per_capita_electricity": "kWh per person",
         "population": "people"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--countries", nargs="+", default=["DEU", "FRA", "POL"], help="ISO3 codes")
    ap.add_argument("--start", type=int, default=2010)
    ap.add_argument("--end", type=int, default=2023)
    ap.add_argument("--source", help="Local copy of owid-energy-data.csv (skip download)")
    ap.add_argument("--out", help="Output CSV path")
    ap.add_argument("--all-columns", action="store_true", help="Keep every column of the dataset")
    a = ap.parse_args()

    raw_dir = HERE / "raw"
    raw_dir.mkdir(exist_ok=True)
    if a.source:
        raw_path = Path(a.source)
        downloaded_at = datetime.fromtimestamp(raw_path.stat().st_mtime, timezone.utc)
        source_note = f"local copy {raw_path.name} (file modified {downloaded_at:%Y-%m-%d})"
    else:
        print(f"Downloading {URL} ...")
        r = requests.get(URL, timeout=120)
        r.raise_for_status()
        raw_path = raw_dir / "owid-energy-data.csv"
        raw_path.write_bytes(r.content)
        downloaded_at = datetime.now(timezone.utc)
        source_note = "downloaded by data/prepare_data.py"

    sha = hashlib.sha256(raw_path.read_bytes()).hexdigest()
    df = pd.read_csv(raw_path)
    sub = df[df["iso_code"].isin(a.countries) & df["year"].between(a.start, a.end)]
    cols = list(df.columns) if a.all_columns else REQUIRED + [c for c in EXTRA if c in df.columns]
    sub = sub[cols].sort_values(["iso_code", "year"]).reset_index(drop=True)

    missing_countries = set(a.countries) - set(sub["iso_code"])
    if missing_countries:
        raise SystemExit(f"No rows for {missing_countries}")

    out = Path(a.out) if a.out else HERE / (
        f"energy_{'_'.join(c.lower() for c in a.countries)}_{a.start}_{a.end}.csv")
    sub.to_csv(out, index=False)
    meta = {
        "source_name": "Our World in Data - Energy dataset (owid/energy-data)",
        "source_url": URL,
        "repository": "https://github.com/owid/energy-data",
        "codebook": CODEBOOK,
        "download_date_utc": downloaded_at.strftime("%Y-%m-%d"),
        "download_note": source_note,
        "raw_sha256": sha,
        "countries_iso3": a.countries,
        "period": f"{a.start}-{a.end}",
        "rows": len(sub),
        "columns": cols,
        "units": UNITS,
    }
    Path(str(out) + ".meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"Wrote {out} ({len(sub)} rows, {len(cols)} columns) and metadata.")
    print(sub[REQUIRED].isna().sum().to_string())


if __name__ == "__main__":
    main()
