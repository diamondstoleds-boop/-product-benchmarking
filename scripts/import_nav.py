#!/usr/bin/env python3
"""Impor NAB historis dari file ekspor (mis. unduhan akun Pasardana OCBC) -> data/raw/<period>/nav/.

    python scripts/import_nav.py --period 2026-10 --file "unduhan/NAV Batavia Dana Saham.xlsx"
    python scripts/import_nav.py --period 2026-10 --file export.csv --fund-id PD253   # file 1 produk

Format yang dikenali (CSV / XLS / XLSX), header dicari otomatis di 20 baris pertama:
  1. Satu produk  : kolom Tanggal/Date + NAB/NAV (nama produk dari --fund-id, nama file, atau sel judul)
  2. Lebar (wide) : kolom Tanggal + satu kolom per produk (header = nama produk)
  3. Panjang      : kolom Nama/Fund + Tanggal + NAB/NAV

Nama produk dicocokkan ke snapshot Pasardana periode tsb (persis, lalu versi dinormalisasi).
source_url tiap baris = https://pasardana.id/fund/<id> (halaman produk), atau --source-url.
Nama yang tidak cocok TIDAK ditebak: dicatat di nav/import_unmatched.csv.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from common import ROOT, domain_allowed, load_cfg, raw_dir, read_funds
from fetch_factsheets import BULAN, to_float

DATE_COL = re.compile(r"^(tanggal|tgl|date|periode|as of)\b", re.I)
NAV_COL = re.compile(r"\b(nab|nav)\b(?!.*(total|aum))|nab\s*/\s*unit|nav\s*/\s*unit|nilai\s+aktiva\s+bersih\s+per", re.I)
NAME_COL = re.compile(r"^(nama|fund|reksa\s*dana|produk|product)", re.I)
OUT_FILE = "pasardana_export.csv"


def norm(s: str) -> str:
    s = str(s).lower()
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\b(reksa\s*dana|rd|nab|nav|per\s*unit|unit)\b", " ", s)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def parse_date(v):
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return None
    if isinstance(v, (pd.Timestamp, datetime)):
        return pd.Timestamp(v).date()
    if isinstance(v, (int, float)) and 20000 < float(v) < 80000:      # serial Excel
        return (datetime(1899, 12, 30) + timedelta(days=float(v))).date()
    s = str(v).strip()
    m = re.match(r"(\d{1,2})[\s\-/]+([A-Za-z]+)[\s\-/]+(\d{2,4})$", s)
    if m and m.group(2).lower()[:3] in {k[:3] for k in BULAN}:
        mon = next(n for k, n in BULAN.items() if k[:3] == m.group(2).lower()[:3])
        y = int(m.group(3))
        return datetime(y + 2000 if y < 100 else y, mon, int(m.group(1))).date()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            pass
    return None


def read_any(path: Path) -> list[tuple[str, pd.DataFrame]]:
    suf = path.suffix.lower()
    if suf in (".xls", ".xlsx", ".xlsm"):
        sheets = pd.read_excel(path, sheet_name=None, header=None, engine="xlrd" if suf == ".xls" else None)
        return list(sheets.items())
    for sep in (",", ";", "\t"):
        df = pd.read_csv(path, header=None, sep=sep, dtype=str, engine="python")
        if df.shape[1] > 1:
            return [(path.stem, df)]
    return [(path.stem, df)]


def find_header(raw: pd.DataFrame):
    for i in range(min(20, len(raw))):
        cells = [str(c).strip() for c in raw.iloc[i].tolist()]
        if any(DATE_COL.search(c) for c in cells):
            return i, cells
    return None, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--file", required=True, nargs="+")
    ap.add_argument("--fund-id", help="fund_id (mis. PD253) bila file hanya berisi satu produk")
    ap.add_argument("--source-url", help="override source_url (default halaman produk Pasardana)")
    args = ap.parse_args()
    cfg = load_cfg()

    snap = json.loads((raw_dir(args.period) / "pasardana_fundsearch_getall.json").read_text())
    names = {}
    for x in snap:
        if x.get("InvestmentManagerName") and x.get("Name"):
            names.setdefault(x["Name"].strip().lower(), f"PD{x['Id']}")
            names.setdefault(norm(x["Name"]), f"PD{x['Id']}")
    universe = set(read_funds()["fund_id"])

    def match(label: str):
        return names.get(str(label).strip().lower()) or names.get(norm(label))

    def url_for(fid):
        u = args.source_url or f"https://pasardana.id/fund/{fid[2:]}"
        if not domain_allowed(u, cfg):
            raise SystemExit(f"source_url di luar allowlist: {u}")
        return u

    rows, unmatched = [], []
    for f in args.file:
        path = Path(f)
        for sheet, raw in read_any(path):
            h, cells = find_header(raw)
            if h is None:
                unmatched.append((path.name, sheet, "Header Tanggal/Date tidak ditemukan"))
                continue
            df = raw.iloc[h + 1:].reset_index(drop=True)
            df.columns = [c if c and c != "nan" else f"_c{i}" for i, c in enumerate(cells)]
            dcol = next(c for c in df.columns if DATE_COL.search(c))
            ncol = next((c for c in df.columns if NAME_COL.search(c)), None)
            navcols = [c for c in df.columns if NAV_COL.search(c)]

            if ncol and navcols:                                      # format panjang
                for _, r in df.iterrows():
                    fid = match(r[ncol])
                    if fid is None:
                        unmatched.append((path.name, sheet, f"Nama tidak cocok: {r[ncol]}"))
                        continue
                    rows.append((fid, parse_date(r[dcol]), to_float(str(r[navcols[0]]))))
            elif navcols and len(navcols) == 1:                       # satu produk
                fid = args.fund_id
                if fid is None:
                    title = " ".join(str(c) for c in raw.iloc[:h].values.ravel() if str(c) != "nan")
                    fid = match(path.stem) or match(sheet) or (match(title) if title else None)
                if fid is None:
                    unmatched.append((path.name, sheet, "Produk tidak dikenali; pakai --fund-id"))
                    continue
                rows += [(fid, parse_date(r[dcol]), to_float(str(r[navcols[0]]))) for _, r in df.iterrows()]
            else:                                                     # lebar: kolom = produk
                for c in df.columns:
                    if c == dcol or c.startswith("_c"):
                        continue
                    fid = match(c)
                    if fid is None:
                        unmatched.append((path.name, sheet, f"Kolom tidak cocok: {c}"))
                        continue
                    rows += [(fid, parse_date(r[dcol]), to_float(str(r[c]))) for _, r in df.iterrows()]

    out = pd.DataFrame(rows, columns=["fund_id", "date", "nav"]).dropna()
    out = out[out["nav"] > 0]
    outside = sorted(set(out["fund_id"]) - universe)
    out = out[out["fund_id"].isin(universe)]
    out["date"] = out["date"].astype(str)
    out["source_url"] = out["fund_id"].map(url_for)

    d = raw_dir(args.period) / "nav"
    d.mkdir(parents=True, exist_ok=True)
    target = d / OUT_FILE
    if target.exists():
        old = pd.read_csv(target, dtype={"fund_id": str, "date": str})
        out = pd.concat([old, out], ignore_index=True)
    out = out.drop_duplicates(["fund_id", "date"], keep="last").sort_values(["fund_id", "date"])
    out.to_csv(target, index=False)
    pd.DataFrame(unmatched, columns=["file", "sheet", "reason"]).to_csv(d / "import_unmatched.csv", index=False)

    span = out.groupby("fund_id")["date"].agg(["min", "max", "count"])
    print(f"{target.relative_to(ROOT)}: {len(out)} baris, {len(span)} produk")
    print(span.tail(20).to_string())
    if outside:
        print(f"Diabaikan (tidak ada di config/funds.csv): {len(outside)} produk")
    if unmatched:
        print(f"Tidak cocok: {len(unmatched)} -> nav/import_unmatched.csv")


if __name__ == "__main__":
    main()
