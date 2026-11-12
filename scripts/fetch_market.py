#!/usr/bin/env python3
"""Tahap 0c — fetch_market: unduh seri pasar dari sumber resmi yang menyediakan file unduhan publik.

    python scripts/fetch_market.py --period 2026-10 [--years 6]

Seri yang diambil:
    RF_USD   US T-bill 3 bulan, kolom "13 WEEKS COUPON EQUIVALENT" (% p.a.) dari file CSV resmi
             "Daily Treasury Bill Rates" di home.treasury.gov (data pemerintah AS, public domain).

Belum otomatis (isi manual ke data/raw/<period>/market.csv dari sumber resmi):
    RF_IDR   yield SPN 3 bulan — DJPPR belum menyediakan unduhan data yang terdokumentasi
    IHSG     idx.co.id menolak akses otomatis (HTTP 403)

Hasil:
    data/raw/<period>/market_raw/treasury/daily_treasury_bill_rates_<tahun>.csv   file mentah apa adanya
    data/raw/<period>/market/rf_usd.csv                                           series,date,value,source_url
    manifest.csv (sha256), fetch_market_status.json
"""
import argparse
import hashlib
import io
import json
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import pandas as pd

from common import domain_allowed, load_cfg, period_end, raw_dir, read_csv_if

UA = "Mozilla/5.0 (compatible; fund-benchmark-research/0.1)"
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{year}/all?type=daily_treasury_bill_rates"
                "&field_tdr_date_value={year}&page&_format=csv")
TBILL_COL = "13 WEEKS COUPON EQUIVALENT"


def get(url, cfg):
    if not domain_allowed(url, cfg):
        raise PermissionError(f"domain tidak ada di allowlist: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context()) as r:
        return r.read()


def parse_treasury(raw: bytes, url: str) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(raw))
    if TBILL_COL not in df.columns:
        raise ValueError(f"kolom '{TBILL_COL}' tidak ada; kolom: {list(df.columns)[:6]}…")
    out = pd.DataFrame({"series": "RF_USD",
                        "date": pd.to_datetime(df["Date"], format="%m/%d/%Y").dt.date.astype(str),
                        "value": pd.to_numeric(df[TBILL_COL], errors="coerce"),
                        "source_url": url})
    return out.dropna(subset=["value"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--years", type=int, default=6, help="jumlah tahun kalender ke belakang (default 6)")
    args = ap.parse_args()
    cfg, d = load_cfg(), raw_dir(args.period)
    end = period_end(args.period)
    status, manifest, frames = {"RF_USD": {}}, [], []
    for year in range(end.year - args.years + 1, end.year + 1):
        url = TREASURY_URL.format(year=year)
        try:
            raw = get(url, cfg)
            frames.append(parse_treasury(raw, url))
        except (urllib.error.URLError, TimeoutError, PermissionError, ValueError) as e:
            status["RF_USD"][str(year)] = f"gagal: {e}"
            continue
        f = d / "market_raw" / "treasury" / f"daily_treasury_bill_rates_{year}.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        manifest.append(dict(file=str(f.relative_to(d)), source_url=url,
                             retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                             sha256=hashlib.sha256(raw).hexdigest(),
                             note=f"US Treasury Daily Treasury Bill Rates {year}; RF_USD = {TBILL_COL}"))
        status["RF_USD"][str(year)] = f"{len(frames[-1])} baris"
        time.sleep(1)
    gaps = []
    if frames:
        rf = pd.concat(frames).query("date <= @end.isoformat()").sort_values("date")
        (d / "market").mkdir(parents=True, exist_ok=True)
        rf.to_csv(d / "market" / "rf_usd.csv", index=False)
        status["RF_USD"]["rentang"] = f"{rf['date'].min()} s.d. {rf['date'].max()}"
    else:
        gaps.append(dict(fund_id="*", field="RF_USD", reason="Unduhan US Treasury gagal untuk semua tahun",
                         sources_tried="home.treasury.gov"))
    if manifest:
        man = d / "manifest.csv"
        old = read_csv_if(man)
        allm = pd.concat([old, pd.DataFrame(manifest)]) if old is not None else pd.DataFrame(manifest)
        allm.drop_duplicates("file", keep="last").to_csv(man, index=False)
    if gaps:
        p = d / "fetch_data_gaps.csv"
        old = read_csv_if(p)
        pd.concat([old, pd.DataFrame(gaps)] if old is not None else [pd.DataFrame(gaps)]).drop_duplicates().to_csv(p, index=False)
    (d / "fetch_market_status.json").write_text(json.dumps(status, indent=2, ensure_ascii=False))
    print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()
