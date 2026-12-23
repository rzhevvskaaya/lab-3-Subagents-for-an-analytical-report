"""Test fixtures. The CSV built here is SYNTHETIC (shape of the OWID file, made-up
values) and is used only to test the program offline; never for a report."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from report_agent.config import Settings  # noqa: E402
from report_agent.context import RunContext  # noqa: E402


def make_synthetic_csv(path: Path) -> Path:
    rng = np.random.default_rng(0)
    rows = []
    spec = {  # country: (iso, coal0, coal1, gas0, gas1, nuc0, nuc1, ren0, ren1, gen)
        "Germany": ("DEU", 42, 26, 14, 16, 22, 1.5, 17, 52, 600),
        "France": ("FRA", 4, 0.5, 4, 6, 76, 65, 14, 27, 550),
        "Poland": ("POL", 87, 61, 3, 9, 0, 0, 7, 27, 160),
        "Europe": (None, 25, 15, 20, 18, 25, 22, 22, 40, 4000),
    }
    for country, (iso, c0, c1, g0, g1, n0, n1, r0, r1, gen) in spec.items():
        for i, y in enumerate(range(2010, 2024)):
            t = i / 13
            noise = rng.normal(0, 0.4, 4)
            rows.append({
                "country": country, "iso_code": iso, "year": y,
                "electricity_generation": round(gen * (1 + 0.01 * rng.normal()), 2),
                "coal_share_elec": round(c0 + (c1 - c0) * t + noise[0], 2),
                "gas_share_elec": round(g0 + (g1 - g0) * t + noise[1], 2),
                "nuclear_share_elec": round(max(0, n0 + (n1 - n0) * t + noise[2]), 2),
                "renewables_share_elec": round(r0 + (r1 - r0) * t + noise[3], 2),
            })
    df = pd.DataFrame(rows)
    df.loc[(df.country == "Poland") & (df.year == 2012), "gas_share_elec"] = np.nan  # a missing value
    df.to_csv(path, index=False)
    Path(str(path) + ".meta.json").write_text(json.dumps({
        "source_name": "SYNTHETIC TEST DATA (OWID-shaped)", "source_url": "n/a",
        "download_date_utc": "n/a", "period": "2010-2023"}))
    return path


@pytest.fixture
def csv_path(tmp_path) -> Path:
    return make_synthetic_csv(tmp_path / "synthetic_energy.csv")


@pytest.fixture
def ctx(tmp_path, csv_path) -> RunContext:
    return RunContext.create(Settings(), csv_path, tmp_path / "runs", echo=False)
