#!/usr/bin/env python3
"""Impor daftar produk OCBC dari file "Karakteristik Reksadana" (xls internal WMA).

    python scripts/import_ocbc_list.py --xls "Karakteristik_Reksadana_-_Update_JUN2026.xls" \
        --as-of 2026-06-24 --snapshot data/raw/2026-10/pasardana_fundsearch_getall.json

Output:
  config/ocbc_products.csv    daftar resmi + karakteristik + pemetaan ke nama Pasardana
  config/ocbc_candidates.csv  ditulis ulang dari daftar resmi (input build_universe.py)

File xls sendiri tidak di-commit (dokumen internal); hanya daftar hasil ekstraksinya.
"""
import argparse
import csv
import json
import re
from pathlib import Path

import xlrd

from common import ROOT

SHEET_CATEGORY = {"Reksadana Saham": "Saham", "Reksadana Campuran": "Campuran",
                  "Reksadana Pendapatan Tetap": "Pendapatan Tetap", "Reksadana Pasar Uang": "Pasar Uang"}
TYPE_CATEGORY = {0: "Campuran", 1: "Saham", 2: "Pendapatan Tetap", 3: "Pasar Uang"}

# Pemetaan manual nama di xls -> nama Pasardana bila tidak sama persis.
# status: KELAS_DIPILIH (beberapa kelas; dipilih kelas retail utama), NAMA_BERBEDA, TIDAK_DITEMUKAN
OVERRIDES = {
    "Schroder Global Sharia Equity Fund": ("Schroder Global Sharia Equity Fund USD", "NAMA_BERBEDA", ""),
    "RD Indeks BNP Paribas SRI-KEHATI": ("BNP Paribas Sri Kehati Kelas RK1", "KELAS_DIPILIH", ""),
    "BNP Paribas Greater China": ("BNP Paribas Greater China Equity Syariah USD Kelas RK1", "NAMA_BERBEDA", ""),
    "BNP Paribas DJIM Global Tech Titan 50 Syariah USD": (
        "BNP Paribas DJIM Global Technology Titans 50 Syariah USD", "NAMA_BERBEDA", ""),
    "BNP Paribas Cakra Syariah USD": ("BNP Paribas Cakra Syariah USD Kelas RK1", "KELAS_DIPILIH", ""),
    "Ashmore Saham Dinamis Nusantara (ASDN)": ("Ashmore Saham Dinamis Nusantara", "NAMA_BERBEDA", ""),
    "Ashmore Global Emerging Market Equity Syariah Fund USD": (
        "Ashmore Global EM Equity Syariah Fund USD", "NAMA_BERBEDA", ""),
    "Manulife Dana Saham": ("Manulife Dana Saham Kelas A", "KELAS_DIPILIH", ""),
    "Manulife Saham Syariah Asia Pasifik": ("Manulife Saham Syariah Asia Pasifik Dollar AS", "NAMA_BERBEDA", ""),
    "Mandiri Global Sharia Equity Dollar": ("Mandiri Global Sharia Equity Dollar Kelas A", "KELAS_DIPILIH",
                                            "Pasardana juga punya Mandiri Asia Sharia Equity Dollar (produk lain)"),
    "Sucorinvest Equity Fund (SEF)": ("Sucorinvest Equity Fund Kelas A", "KELAS_DIPILIH",
                                      "Ada Kelas A & B; pastikan kelas yang dijual OCBC"),
    "Schroder Dana Kombinasi (SDK)": ("SCHRODER DANA KOMBINASI", "NAMA_BERBEDA",
                                      "Alokasi di xls tertulis Obligasi 80–100% padahal di sheet Campuran"),
    "BNP Paribas Spektra": ("", "TIDAK_DITEMUKAN",
                            "Tidak ada di snapshot Pasardana 2026-10; cek apakah sudah berganti nama/dilikuidasi"),
    "Schroder USD Bond Fund": ("Schroder USD Bond Fund Class A", "KELAS_DIPILIH", "Ada Class A & I"),
    "BNP Paribas Prima II": ("BNP Paribas Prima II Kelas RK1", "KELAS_DIPILIH", "Ada Kelas RK1 & DR1"),
    "BNP Paribas Prima USD": ("BNP Paribas Prima USD Kelas RK1", "KELAS_DIPILIH", "Ada Kelas RK1 & Income"),
    "Ashmore Dana Obligasi Nusantara": ("Ashmore Dana Obligasi Nusantara Kelas A", "KELAS_DIPILIH", "Ada Kelas A & B"),
    "Ashmore Dana USD Fixed Income": ("Ashmore Dana USD Fixed Income Kelas A", "KELAS_DIPILIH", ""),
    "Ashmore Dana USD Nusantara": ("Ashmore Dana USD Nusantara Kelas A", "KELAS_DIPILIH", "Ada Kelas A & B"),
    "Ashmore Dana Obligasi Unggulan Nusantara": (
        "Ashmore Dana Obligasi Unggulan Nusantara Kelas A", "KELAS_DIPILIH", "Ada Kelas A & B"),
    "Manulife Pendapatan Bulanan": ("Manulife Pendapatan Bulanan II Kelas A", "NAMA_BERBEDA",
                                    "xls tanpa 'II'; Pasardana hanya punya Pendapatan Bulanan II"),
    "Manulife Obligasi Negara Indonesia II Kelas A (MONI2)": (
        "Manulife Obligasi Negara Indonesia II Kelas A", "NAMA_BERBEDA", ""),
    "Manulife USD Fixed Income Fund (Manufix)": ("Manulife USD Fixed Income Kelas A", "KELAS_DIPILIH",
                                                 "Ada Kelas A, A2, Income 1, Income 2"),
    "Mandiri Investa Dana Utama": ("Mandiri Investa Dana Utama Kelas A", "KELAS_DIPILIH", "Ada Kelas A & D"),
    "Investa dana dollar Mandiri": ("Investa Dana Dollar Mandiri Kelas A", "KELAS_DIPILIH", "Ada Kelas A & D"),
    "Batavia dana Kas maksima": ("Batavia Dana Kas Maxima", "NAMA_BERBEDA", "Ejaan 'maksima' vs 'Maxima'"),
    "Sucorinvest Money Market Fund (SMMF)": ("Sucorinvest Money Market Fund", "NAMA_BERBEDA", ""),
}

COLS = ["no", "kategori_ocbc", "mi_ocbc", "nama_ocbc", "currency", "investment_allocation",
        "investment_strategy", "dividen", "stock_approach_or_duration", "fund_manager_strategy",
        "benchmark", "rdb_suitability", "pasardana_id", "pasardana_name", "pasardana_category",
        "match_status", "verify", "note", "source", "as_of_date"]


def clean(s):
    return re.sub(r"\s+", " ", str(s)).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--xls", required=True)
    ap.add_argument("--as-of", required=True, help="tanggal update dokumen (YYYY-MM-DD)")
    ap.add_argument("--snapshot", required=True)
    args = ap.parse_args()

    snap = [x for x in json.loads(Path(args.snapshot).read_text()) if x.get("InvestmentManagerName")]
    by_name = {x["Name"].strip().lower(): x for x in snap}
    src = f"{Path(args.xls).name} (dokumen internal WMA OCBC)"

    rows, no = [], 0
    book = xlrd.open_workbook(args.xls)
    for sh in book.sheets():
        cat = SHEET_CATEGORY.get(sh.name)
        if cat is None:
            continue
        hdr, mi = None, ""
        for r in range(sh.nrows):
            v = [clean(c.value) for c in sh.row(r)]
            if len(v) > 1 and v[1] == "Currency":
                hdr = [h.lower() for h in v]
                continue
            if hdr is None or not v[0]:
                continue
            if not v[1]:          # baris judul MI
                mi = v[0]
                continue
            rec = dict(zip(hdr, v))
            name = v[0]
            no += 1
            pd_name, status, note = OVERRIDES.get(name, (name, "SAMA", ""))
            hit = by_name.get(pd_name.lower()) if pd_name else None
            if pd_name and hit is None:
                status, note = "TIDAK_DITEMUKAN", (note + "; " if note else "") + "Nama tidak ada di snapshot"
            pcat = ""
            if hit:
                t = hit.get("Type")
                pcat = TYPE_CATEGORY.get(t, "Efek luar negeri" if t == 7 else str(t))
                if pcat in TYPE_CATEGORY.values() and pcat != cat:
                    note = (note + "; " if note else "") + f"Kategori xls {cat} ≠ Pasardana {pcat}"
            strat = rec.get("investment strategy", "")
            rows.append({
                "no": no, "kategori_ocbc": cat, "mi_ocbc": mi.title(), "nama_ocbc": name,
                "currency": v[1],
                "investment_allocation": rec.get("investment allocation", ""),
                "investment_strategy": strat,
                "dividen": rec.get("dividen", ""),
                "stock_approach_or_duration": rec.get("stocks approach") or rec.get("stock approach")
                or rec.get("durasi obligasi", ""),
                "fund_manager_strategy": rec.get("fund manager strategy", ""),
                "benchmark": rec.get("benchmark", ""),
                "rdb_suitability": next((rec[k] for k in rec if k.startswith("rdb")), ""),
                "pasardana_id": f"PD{hit['Id']}" if hit else "NA",
                "pasardana_name": hit["Name"] if hit else "NA",
                "pasardana_category": pcat or "NA",
                "match_status": status,
                "verify": "N" if status == "SAMA" and "≠" not in note else "Y",
                "note": note,
                "source": src,
                "as_of_date": args.as_of,
            })

    out = ROOT / "config/ocbc_products.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        w.writerows(rows)

    with open(ROOT / "config/ocbc_candidates.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["pasardana_name", "status", "note"])
        for r in rows:
            if r["pasardana_name"] != "NA":
                w.writerow([r["pasardana_name"], "Y",
                            f"Daftar resmi {r['as_of_date']}" + (f"; {r['note']}" if r["note"] else "")])

    from collections import Counter
    print(f"{len(rows)} produk -> {out.relative_to(ROOT)}")
    print(Counter(r["kategori_ocbc"] + "-" + r["currency"] for r in rows))
    print(Counter(r["match_status"] for r in rows))
    for r in rows:
        if r["verify"] == "Y":
            print(f"  [{r['match_status']}] {r['nama_ocbc']} -> {r['pasardana_name']} | {r['note']}")


if __name__ == "__main__":
    main()
