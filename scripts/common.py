"""Utilitas bersama pipeline benchmarking (collect -> clean -> score -> report)."""
from __future__ import annotations

import calendar
import csv
import json
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import yaml

ROOT = Path(os.environ.get("BENCH_ROOT") or Path(__file__).resolve().parents[1])


def load_cfg() -> dict:
    return yaml.safe_load((ROOT / "config/scoring.yaml").read_text())


def raw_dir(period: str) -> Path:
    return ROOT / "data/raw" / period


def out_dir(period: str) -> Path:
    return ROOT / "data" / period


def clean_dir(period: str) -> Path:
    return out_dir(period) / "clean"


def period_end(period: str) -> date:
    y, m = map(int, period.split("-"))
    return date(y, m, calendar.monthrange(y, m)[1])


def shift_period(period: str, months: int) -> str:
    y, m = map(int, period.split("-"))
    idx = y * 12 + (m - 1) + months
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def month_range(end_period: str, n: int) -> list[str]:
    """n periode berurutan yang berakhir di end_period (urut lama -> baru)."""
    return [shift_period(end_period, -i) for i in range(n - 1, -1, -1)]


def read_funds() -> pd.DataFrame:
    return pd.read_csv(ROOT / "config/funds.csv", keep_default_na=False, dtype=str)


def allowed_domains(cfg: dict) -> list[str]:
    out = []
    for group in cfg["sources"]["allowed_domains"].values():
        out.extend(group)
    return out


def domain_allowed(url: str, cfg: dict) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in allowed_domains(cfg))


UPLOAD_PREFIX = "upload:"


def upload_source_ok(url: str, period: str) -> bool:
    """Sumber fact sheet hasil unggah dashboard: 'upload:<nama file>' yang ada di data/raw/<period>/factsheet_uploads/."""
    if not isinstance(url, str) or not url.startswith(UPLOAD_PREFIX):
        return False
    name = url[len(UPLOAD_PREFIX):]
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return False
    return (raw_dir(period) / "factsheet_uploads" / name).is_file()


def factsheet_source_ok(url: str, cfg: dict, period: str) -> bool:
    """Baris factsheet valid bila source_url di allowlist ATAU merujuk file fact sheet yang diunggah."""
    return domain_allowed(url, cfg) or upload_source_ok(url, period)


def source_type_of(url: str) -> str:
    if isinstance(url, str) and url.startswith(UPLOAD_PREFIX):
        return "fact_sheet_mi"   # fact sheet MI yang diunggah lewat dashboard
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("ojk.go.id"):
        return "ojk_prospektus"
    if host.endswith("bareksa.com"):
        return "bareksa"
    if host.endswith("pasardana.id"):
        return "pasardana"
    if host.endswith("infovesta.com"):
        return "infovesta"
    if host.endswith(("idx.co.id", "ksei.co.id")):
        return "pasar"
    return "fact_sheet_mi"


@dataclass
class Ledger:
    """Mengumpulkan provenance (sources) dan data gaps; ditulis ke CSV."""
    sources: list = field(default_factory=list)
    gaps: list = field(default_factory=list)

    def src(self, fund_id, fld, value, url, as_of, method="input"):
        self.sources.append(dict(fund_id=fund_id, field=fld, value=value, source_url=url,
                                 as_of_date=as_of, method=method))

    def gap(self, fund_id, fld, reason, tried=""):
        self.gaps.append(dict(fund_id=fund_id, field=fld, reason=reason, sources_tried=tried))

    def write(self, directory: Path, prefix: str = ""):
        directory.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(self.sources, columns=["fund_id", "field", "value", "source_url", "as_of_date",
                                            "method"]).to_csv(directory / f"{prefix}sources.csv", index=False)
        pd.DataFrame(self.gaps, columns=["fund_id", "field", "reason", "sources_tried"]).to_csv(
            directory / f"{prefix}data_gaps.csv", index=False)


def read_market(period: str) -> pd.DataFrame | None:
    """market.csv (input manual) + market/*.csv (dihasilkan fetch_market.py), kolom series,date,value,source_url."""
    d = raw_dir(period)
    parts = [read_csv_if(d / "market.csv")] + [read_csv_if(x) for x in sorted((d / "market").glob("*.csv"))]
    parts = [x for x in parts if x is not None]
    return pd.concat(parts, ignore_index=True) if parts else None


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def read_csv_if(path: Path, **kw) -> pd.DataFrame | None:
    if path.exists() and path.stat().st_size > 0:
        df = pd.read_csv(path, **kw)
        return df if len(df) else None
    return None


def write_template(path: Path, header: list[str], comment: str):
    """Tulis template CSV (hanya header) bila belum ada; README terpisah agar CSV tetap valid."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with open(path, "w", newline="") as f:
            csv.writer(f).writerow(header)
    readme = path.with_suffix(".README.md")
    if not readme.exists():
        readme.write_text(comment)
