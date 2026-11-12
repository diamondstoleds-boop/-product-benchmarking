#!/usr/bin/env python3
"""Bangun config/funds.csv (universe OCBC + peer) dari snapshot Pasardana.

Contoh:
    python scripts/build_universe.py --period 2026-10

Input : data/raw/<period>/pasardana_fundsearch_getall.json, config/ocbc_candidates.csv,
        config/scoring.yaml
Output: config/funds.csv, data/<period>/universe_log.csv (produk yang dikeluarkan + alasannya)

AUM di sini hanya untuk SCREENING universe. Nilai AUM yang dipakai di skor diambil ulang
di tahap collect sesuai prioritas sumber (fact sheet MI dulu).
"""
import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE_URL = "https://pasardana.id/api/FundSearchResult/GetAll"

# Kode Type Pasardana -> kategori (disimpulkan dari ConservativeCategory pada data yang sama)
TYPE_MAP = {0: "Campuran", 1: "Saham", 2: "Pendapatan Tetap", 3: "Pasar Uang"}
EXCLUDED_TYPES = {
    4: "Terproteksi (di luar cakupan)",
    5: "Penyertaan Terbatas (di luar cakupan)",
    6: "DIRE/DINFRA (di luar cakupan)",
    8: "ETF komoditas/emas (di luar cakupan)",
}
CURRENCY_MAP = {0: "IDR", 1: "USD"}


def classify_offshore(name: str) -> str:
    """Type 7 (efek luar negeri): kategori diturunkan dari nama -> wajib diverifikasi."""
    n = name.lower()
    if re.search(r"mixed asset|balanced|campuran", n):
        return "Campuran"
    if re.search(r"sukuk|fixed income|bond|obligasi", n):
        return "Pendapatan Tetap"
    if re.search(r"money market|pasar uang|kas", n):
        return "Pasar Uang"
    return "Saham"


def yn(b) -> str:
    return "Y" if b else "N"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True, help="YYYY-MM")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config/scoring.yaml").read_text())
    min_aum = cfg["peer_groups"]["min_aum"]
    raw = json.loads((ROOT / f"data/raw/{args.period}/pasardana_fundsearch_getall.json").read_text())

    cands = {}
    with open(ROOT / "config/ocbc_candidates.csv", newline="") as f:
        for r in csv.DictReader(f):
            cands[r["pasardana_name"].strip().lower()] = r
    matched = set()

    rows, log = [], []
    for x in raw:
        name = (x.get("Name") or "").strip()
        key = name.lower()
        is_cand = key in cands
        mi = x.get("InvestmentManagerName")
        t = x.get("Type")
        notes, verify = [], False

        if not mi:
            log.append((x.get("Id"), name, "Tanpa MI (seri indeks, bukan produk)"))
            continue
        if t in EXCLUDED_TYPES:
            log.append((x["Id"], name, EXCLUDED_TYPES[t]))
            continue
        if t in TYPE_MAP:
            category = TYPE_MAP[t]
        elif t == 7:
            category = classify_offshore(name)
            verify = True
            notes.append("Efek luar negeri: kategori diturunkan dari nama")
        else:
            log.append((x["Id"], name, f"Type tidak dikenal ({t})"))
            continue

        currency = CURRENCY_MAP.get(x.get("Currency"))
        if currency is None:
            log.append((x["Id"], name, f"Mata uang tidak dikenal ({x.get('Currency')})"))
            continue

        aum = x.get("AssetUnderManagement")
        aum_date = (x.get("AumPublishedDate") or "")[:10]
        if aum is None:
            below = "NA"
            verify = True
            notes.append("AUM tidak tersedia di snapshot Pasardana")
        else:
            below = yn(aum < min_aum[currency])
            if aum_date and not aum_date.startswith(args.period):
                verify = True
                notes.append(f"Tanggal AUM {aum_date} tidak sesuai periode")

        if below == "Y" and not is_cand:
            log.append((x["Id"], name, f"AUM < ambang {currency} ({aum:,.0f})"))
            continue

        if is_cand:
            matched.add(key)
            c = cands[key]
            ocbc = c["status"]
            verify = True
            notes.insert(0, "Status distribusi OCBC belum terverifikasi")
            if c.get("note"):
                notes.append(c["note"])
        else:
            ocbc = "N"

        rows.append({
            "fund_id": f"PD{x['Id']}",
            "fund_name": name,
            "mi": mi,
            "category": category,
            "currency": currency,
            "peer_group": f"{category}-{currency}",
            "ocbc_distributed": ocbc,
            "syariah": yn(x.get("Sharia")),
            "index_flag": yn(x.get("Index")),
            "etf_flag": yn(x.get("ExchangeTradedFund")),
            "isin": x.get("IsinCode") or "NA",
            "launch_date": (x.get("IpoDate") or "")[:10] or "NA",
            "custodian": x.get("CustodianBankName") or "NA",
            "screen_aum": "NA" if aum is None else f"{aum:.2f}",
            "screen_aum_as_of": aum_date or "NA",
            "screen_source_url": SOURCE_URL,
            "below_aum_threshold": below,
            "verify": yn(verify),
            "verify_note": "; ".join(notes),
        })

    rows.sort(key=lambda r: (r["peer_group"], r["ocbc_distributed"] == "N", r["fund_name"].lower()))
    out = ROOT / "config/funds.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    logdir = ROOT / f"data/{args.period}"
    logdir.mkdir(parents=True, exist_ok=True)
    with open(logdir / "universe_log.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pasardana_id", "fund_name", "excluded_reason"])
        w.writerows(log)

    small = cfg["peer_groups"]["small_group_threshold"]
    print(f"funds.csv: {len(rows)} produk; dikeluarkan: {len(log)}")
    pg = Counter(r["peer_group"] for r in rows if r["below_aum_threshold"] == "N")
    oc = Counter(r["peer_group"] for r in rows if r["ocbc_distributed"] != "N")
    for g in sorted(set(pg) | set(oc)):
        flag = "  <- peer group kecil" if pg[g] < small else ""
        print(f"  {g:24s} peer≥ambang={pg[g]:4d}  kandidat OCBC={oc[g]:3d}{flag}")
    missing = [cands[k]["pasardana_name"] for k in cands if k not in matched]
    if missing:
        print("Kandidat OCBC tidak ditemukan / dikeluarkan:", missing)
    print("Alasan dikeluarkan:", Counter(re.sub(r" \(.*", "", r[2]) for r in log))


if __name__ == "__main__":
    main()
