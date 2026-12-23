"""Run-wide state shared by tools (not by agent contexts).

Agents never see this object. It is the program's own record of what was
actually computed, plotted and retrieved, used to verify the final report.
"""
from __future__ import annotations

import math
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Settings
from .logging_utils import RunLogger


def _iter_numbers(obj: Any):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        if not (isinstance(obj, float) and (math.isnan(obj) or math.isinf(obj))):
            yield float(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iter_numbers(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _iter_numbers(v)


@dataclass
class RunContext:
    settings: Settings
    data_path: Path
    run_dir: Path
    logger: RunLogger
    run_id: str
    user_request: str = ""
    computed_numbers: set[float] = field(default_factory=set)  # every number a data tool returned
    external_numbers: set[float] = field(default_factory=set)  # numbers stated in researcher facts
    charts: dict[str, dict] = field(default_factory=dict)  # rel path -> metadata
    sources: dict[str, dict] = field(default_factory=dict)  # normalized url -> metadata
    delegations: list[dict] = field(default_factory=list)
    report_paths: dict[str, str] = field(default_factory=dict)
    report_saves: int = 0
    report_sections: dict[str, tuple[int, str]] = field(default_factory=dict)  # heading -> (order, body)
    search_ok: int = 0
    search_failed: int = 0
    lock: threading.RLock = field(default_factory=threading.RLock)

    @classmethod
    def create(cls, settings: Settings, data_path: Path, out_root: Path, echo: bool = True) -> "RunContext":
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        run_dir = Path(out_root) / run_id
        (run_dir / "charts").mkdir(parents=True, exist_ok=True)
        return cls(
            settings=settings,
            data_path=Path(data_path),
            run_dir=run_dir,
            logger=RunLogger(run_dir, run_id, echo=echo),
            run_id=run_id,
        )

    @property
    def charts_dir(self) -> Path:
        return self.run_dir / "charts"

    def record_computed(self, payload: Any) -> None:
        with self.lock:
            for x in _iter_numbers(payload):
                self.computed_numbers.add(abs(x))

    def record_external(self, values) -> None:
        with self.lock:
            for x in values:
                self.external_numbers.add(abs(float(x)))

    @staticmethod
    def normalize_url(url: str) -> str:
        u = url.strip().split("#")[0]
        if u.endswith("/"):
            u = u[:-1]
        return u.replace("http://", "https://", 1).lower()  # case-insensitive match (e.g. github.com/OWID vs /owid)

    def register_source(self, url: str, **meta: Any) -> None:
        key = self.normalize_url(url)
        with self.lock:
            entry = self.sources.setdefault(key, {"url": url, "fetched": False, "queries": []})
            q = meta.pop("query", None)
            if q and q not in entry["queries"]:
                entry["queries"].append(q)
            for k, v in meta.items():
                if v not in (None, "", []):
                    entry[k] = v

    def has_source(self, url: str) -> bool:
        return self.normalize_url(url) in self.sources
