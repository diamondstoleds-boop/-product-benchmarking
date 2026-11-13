#!/usr/bin/env python3
"""Tahap 1 — collect: kumpulkan data mentah ke data/raw/<period>/.

    python scripts/collect.py --period 2026-10 [--fetch-snapshot]

Yang dilakukan:
1. (opsional) Mengunduh snapshot publik daftar reksa dana Pasardana (AUM, unit, NAB terakhir,
   fee maksimum, tanggal peluncuran). Snapshot ini bersifat "posisi terkini", jadi hanya
   diunduh bila posisi AUM-nya sesuai periode.
2. Menyiapkan template input untuk data yang TIDAK diambil otomatis:
     nav/*.csv      NAB historis harian/bulanan per produk  (fund_id,date,nav,source_url)
     market.csv     risk-free & indeks pasar/benchmark     (series,date,value,source_url)
     factsheet.csv  data fact sheet MI / prospektus          (fund_id,field,value,source_url,as_of_date)
   NAB historis tidak diambil dari API data berbayar tanpa lisensi; isi dari sumber berlisensi
   atau unduhan resmi MI (lihat README di masing-masing template).
3. Memvalidasi input: setiap baris wajib punya source_url (domain di allowlist) dan tanggal.
   Baris yang tidak valid ditolak dan dicatat di raw_data_gaps.csv.
"""
import argparse
import hashlib
import json
import ssl
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

import pandas as pd

from common import (Ledger, domain_allowed, factsheet_source_ok, load_cfg, raw_dir, read_csv_if, read_funds, read_market,
                    write_json, write_template)

SNAPSHOT_URL = "https://pasardana.id/api/FundSearchResult/GetAll"
SNAPSHOT_FILE = "pasardana_fundsearch_getall.json"

FACTSHEET_FIELDS = {
    "mgmt_fee": "% p.a. (angka, mis. 1.5)",
    "subscription_fee": "% (maksimum/aktual sesuai fact sheet)",
    "redemption_fee": "%",
    "total_expense": "% p.a. (TER / biaya total jika tersedia)",
    "aum": "AUM dalam mata uang produk (boleh beberapa bulan -> riwayat AUM)",
    "units": "jumlah unit penyertaan beredar",
    "portfolio_ytm": "% (Pendapatan Tetap)",
    "modified_duration": "tahun (Pendapatan Tetap)",
    "avg_credit_rating": "teks peringkat, mis. AA+ / idAA+ (Pendapatan Tetap)",
    "govt_share": "% obligasi pemerintah (Pendapatan Tetap)",
    "corp_share": "% obligasi korporasi (Pendapatan Tetap)",
    "equity_alloc": "% alokasi saham (Campuran; isi tiap bulan untuk konsistensi alokasi)",
    "bond_alloc": "% alokasi obligasi (Campuran)",
    "top5_placement_conc": "% 5 penempatan terbesar (Pasar Uang)",
    "top10_concentration": "% 10 efek terbesar (Saham)",
    "benchmark_series": "nama seri di market.csv yang menjadi benchmark resmi produk",
    "benchmark_name": "nama tolok ukur sesuai fact sheet (teks)",
    "benchmark_ret_1y": "% return tolok ukur 1 tahun (fact sheet)",
    "benchmark_ret_3y_cum": "% return tolok ukur 3 tahun kumulatif (fact sheet) -> excess return bila seri benchmark tidak ada",
    "fs_ret_1y": "% return produk 1 tahun menurut fact sheet (hanya rekonsiliasi)",
    "fs_ret_3y_cum": "% return produk 3 tahun kumulatif menurut fact sheet (hanya rekonsiliasi)",
    "fs_ret_5y_cum": "% return produk 5 tahun kumulatif menurut fact sheet (hanya rekonsiliasi)",
    "nav_last": "NAB/unit pada tanggal fact sheet",
    "mm_alloc": "% alokasi pasar uang/kas",
    "mi_total_aum_fs": "total dana kelolaan MI menurut fact sheet (mata uang sesuai teks)",
    "event_mi_change": "Y + uraian di kolom value, mis. 'Y: MI berganti dari X ke Y'",
    "event_fee_change": "Y: uraian perubahan fee",
    "event_policy_change": "Y: uraian perubahan kebijakan investasi",
}


def fetch_snapshot(period: str, ledger: Ledger, status: dict):
    d = raw_dir(period)
    target = d / SNAPSHOT_FILE
    if target.exists():
        status["snapshot"] = "sudah ada"
        return
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(SNAPSHOT_URL, timeout=120, context=ctx) as r:
            body = r.read()
    except (urllib.error.URLError, TimeoutError) as e:
        host = urlparse(SNAPSHOT_URL).hostname
        ledger.gap("*", "snapshot_pasardana", f"Gagal mengakses host {host}: {e}", SNAPSHOT_URL)
        status["snapshot"] = f"gagal: {e}"
        return
    data = json.loads(body)
    dates = Counter((x.get("AumPublishedDate") or "")[:7] for x in data)
    top = dates.most_common(1)[0][0] if dates else ""
    if top != period:
        ledger.gap("*", "snapshot_pasardana",
                   f"Snapshot saat ini berposisi {top}, bukan {period}; tidak disimpan", SNAPSHOT_URL)
        status["snapshot"] = f"tidak sesuai periode ({top})"
        return
    d.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    man = d / "manifest.csv"
    row = pd.DataFrame([dict(file=SNAPSHOT_FILE, source_url=SNAPSHOT_URL,
                             retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                             sha256=hashlib.sha256(body).hexdigest(),
                             note="Snapshot publik daftar reksa dana Pasardana")])
    old = read_csv_if(man)
    pd.concat([old, row] if old is not None else [row]).to_csv(man, index=False)
    status["snapshot"] = "diunduh"


def make_templates(period: str):
    d = raw_dir(period)
    write_template(d / "nav" / "nav.csv", ["fund_id", "date", "nav", "source_url"], f"""# nav/*.csv — NAB historis

Satu atau beberapa CSV dengan kolom `fund_id,date,nav,source_url`.
- `fund_id` mengikuti config/funds.csv (mis. PD1943).
- `date` YYYY-MM-DD; NAB per unit dalam mata uang produk (disesuaikan dividen bila ada).
- Minimal 61 bulan terakhir (5Y + 1) agar seluruh metrik bisa dihitung; harian lebih baik untuk max drawdown.
- `source_url` wajib dan domainnya harus ada di allowlist (config/scoring.yaml).
- Sumber: data berlisensi (mis. langganan data Pasardana/Infovesta/Bareksa) atau unduhan resmi situs MI.
  Jangan menyalin dari sumber yang tidak jelas.
""")
    write_template(d / "market.csv", ["series", "date", "value", "source_url"], """# market.csv — risk-free, indeks pasar, benchmark

Kolom `series,date,value,source_url`.
- `RF_IDR`: yield SPN 3 bulan (% p.a., mis. 6.25), akhir bulan.
- `RF_USD`: yield US T-bill 3 bulan (% p.a.), akhir bulan.
- `IHSG`: level indeks akhir bulan (untuk beta Saham-IDR).
- Benchmark resmi produk / MSCI: pakai nama seri bebas (mis. `MSCI_ACAXJ_USD`), lalu
  rujuk dari factsheet.csv field `benchmark_series`.
- `RF_USD` diisi otomatis oleh scripts/fetch_market.py ke market/rf_usd.csv (US Treasury, CSV resmi);
  tidak perlu diisi di sini.
- Catatan jaringan (2026-11-12): djppr.kemenkeu.go.id bisa diakses tetapi belum ada unduhan data resmi
  yang terdokumentasi (RF_IDR diisi manual); idx.co.id HTTP 403; msci.com diblokir.
""")
    fields = "\n".join(f"- `{k}`: {v}" for k, v in FACTSHEET_FIELDS.items())
    write_template(d / "factsheet.csv", ["fund_id", "field", "value", "source_url", "as_of_date"],
                   f"""# factsheet.csv — data fact sheet MI / prospektus / agregator

Format panjang: satu baris per angka, kolom `fund_id,field,value,source_url,as_of_date`.
Prioritas: fact sheet MI → OJK/prospektus → Bareksa/Pasardana (ditentukan dari domain source_url).

Field yang dikenali:
{fields}
""")


def validate(period: str, cfg: dict, ledger: Ledger, status: dict):
    d = raw_dir(period)
    funds = set(read_funds().fund_id)

    def check(df: pd.DataFrame, name: str, date_col: str, id_col: str | None, ok=lambda u: domain_allowed(u, cfg)):
        bad = df["source_url"].isna() | df[date_col].isna()
        bad |= ~df["source_url"].fillna("").map(ok)
        if id_col:
            unknown = ~df[id_col].isin(funds)
            for fid in sorted(set(df.loc[unknown, id_col])):
                ledger.gap(fid, name, "fund_id tidak ada di config/funds.csv")
            bad |= unknown
        for _, r in df[bad].iterrows():
            ledger.gap(r.get(id_col, "*") if id_col else "*", name,
                       "Baris ditolak: source_url kosong/di luar allowlist atau tanggal kosong",
                       str(r.get("source_url", "")))
        return int((~bad).sum()), int(bad.sum())

    nav_ok = nav_bad = 0
    nav_funds = set()
    for p in sorted((d / "nav").glob("*.csv")):
        df = read_csv_if(p, dtype={"fund_id": str})
        if df is None:
            continue
        ok, bad = check(df, "nav", "date", "fund_id")
        nav_ok, nav_bad = nav_ok + ok, nav_bad + bad
        nav_funds |= set(df["fund_id"])
    status["nav_rows_valid"], status["nav_rows_rejected"] = nav_ok, nav_bad
    status["nav_funds"] = len(nav_funds)
    if not nav_funds:
        ledger.gap("*", "nav_history",
                   "Belum ada NAB historis di data/raw/<period>/nav/ — metrik return/risiko/"
                   "risk-adjusted/konsistensi NA", "nav/*.csv")

    m = read_market(period)
    if m is not None:
        status["market_rows_valid"], status["market_rows_rejected"] = check(m, "market", "date", None)
        series = set(m["series"])
    else:
        series = set()
    for s in ("RF_IDR", "RF_USD", "IHSG"):
        if s not in series:
            ledger.gap("*", s, "Seri tidak tersedia di market.csv / market/*.csv", "market.csv")
    status["market_series"] = sorted(series)

    fs = read_csv_if(d / "factsheet.csv", dtype={"fund_id": str})
    if fs is not None:
        unknown = sorted(set(fs["field"]) - set(FACTSHEET_FIELDS))
        for u in unknown:
            ledger.gap("*", u, "Field factsheet tidak dikenali")
        status["factsheet_rows_valid"], status["factsheet_rows_rejected"] = check(
            fs, "factsheet", "as_of_date", "fund_id", ok=lambda u: factsheet_source_ok(u, cfg, period))
    else:
        ledger.gap("*", "factsheet", "factsheet.csv kosong — fee aktual, YTM, durasi, rating, "
                   "alokasi, konsentrasi, benchmark & event NA", "factsheet.csv")

    for h in cfg["sources"].get("blocked_hosts", []):
        ledger.gap("*", "network", f"Host diblokir jaringan: {h['host']} ({h['purpose']})",
                   f"cek {h['checked']}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--fetch-snapshot", action="store_true",
                    help="unduh snapshot Pasardana bila posisinya sesuai periode")
    args = ap.parse_args()
    cfg = load_cfg()
    ledger, status = Ledger(), {"period": args.period}
    raw_dir(args.period).mkdir(parents=True, exist_ok=True)
    if args.fetch_snapshot:
        fetch_snapshot(args.period, ledger, status)
    if not (raw_dir(args.period) / SNAPSHOT_FILE).exists():
        ledger.gap("*", "snapshot_pasardana", "Snapshot periode ini tidak tersedia")
    make_templates(args.period)
    validate(args.period, cfg, ledger, status)
    ledger.write(raw_dir(args.period), prefix="raw_")
    write_json(raw_dir(args.period) / "collect_status.json", status)
    print(json.dumps(status, indent=1, ensure_ascii=False))
    print(f"data gaps (raw): {len(ledger.gaps)}")


if __name__ == "__main__":
    main()
