#!/usr/bin/env python3
"""Bangun config/funds.csv (universe OCBC + peer) dari snapshot Pasardana.

    python scripts/build_universe.py --period 2026-10

Input : data/raw/<period>/pasardana_fundsearch_getall.json, config/ocbc_candidates.csv,
        config/scoring.yaml
Output: config/funds.csv, data/<period>/universe_log.csv (produk dikeluarkan + alasan)

Aturan kelas unit (disetujui WMA):
- Produk OCBC dihitung per kelas yang dijual (sesuai ocbc_candidates.csv).
- Peer hanya kelas retail utama (preferensi Kelas A > RK1 > A1 > Retail bila AUM > 0,
  selain itu kelas dengan AUM terbesar).
- Ambang AUM diterapkan pada total AUM seluruh kelas reksa dana tersebut.

AUM di sini hanya untuk SCREENING. AUM untuk skor diambil ulang di tahap clean.
"""
import argparse
import csv
import json
import re
from collections import Counter, defaultdict

import yaml

from common import ROOT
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
CLASS_RE = re.compile(r"\s+(kelas|class)\s+(\S+)$", re.I)
RETAIL_PREF = ["a", "rk1", "a1", "retail"]


def classify_offshore(name: str) -> str:
    """Type 7 (efek luar negeri): kategori diturunkan dari nama -> wajib diverifikasi."""
    n = name.lower()
    if re.search(r"mixed asset|balanced|campuran", n):
        return "Campuran"
    if re.search(r"sukuk|fixed income|bond|obligasi", n):
        return "Pendapatan Tetap"
    if re.search(r"money market|pasar uang|\bkas\b", n):
        return "Pasar Uang"
    return "Saham"


def split_class(name: str):
    m = CLASS_RE.search(name)
    if not m:
        return name.strip().lower(), None
    return name[: m.start()].strip().lower(), m.group(2).lower()


def pick_primary(members):
    by_cls = {m["cls"]: m for m in members if m["cls"]}
    for c in RETAIL_PREF:
        m = by_cls.get(c)
        if m and (m["aum"] or 0) > 0:
            return m
    return max(members, key=lambda m: m["aum"] or 0)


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

    log, pending = [], []
    for x in raw:
        name = (x.get("Name") or "").strip()
        mi, t = x.get("InvestmentManagerName"), x.get("Type")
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
            verify = True
            notes.append("AUM tidak tersedia di snapshot Pasardana")
        elif aum_date and not aum_date.startswith(args.period):
            verify = True
            notes.append(f"Tanggal AUM {aum_date} tidak sesuai periode")
        base, cls = split_class(name)
        pending.append(dict(x=x, name=name, key=name.lower(), cat=category, ccy=currency, aum=aum,
                            aum_date=aum_date, verify=verify, notes=notes, base=base, cls=cls, mi=mi))

    groups = defaultdict(list)
    for p in pending:
        groups[(p["base"], p["mi"], p["cat"], p["ccy"])].append(p)

    rows, matched = [], set()
    for (_, _, category, currency), members in groups.items():
        total = sum(m["aum"] or 0 for m in members)
        any_aum = any(m["aum"] is not None for m in members)
        primary = pick_primary(members)
        for m in members:
            x, name, key = m["x"], m["name"], m["key"]
            is_cand, is_primary = key in cands, m is primary
            notes, verify = list(m["notes"]), m["verify"]
            if not is_primary and not is_cand:
                log.append((x["Id"], name, f"Kelas non-utama (kelas utama: {primary['name']})"))
                continue
            below = "NA" if not any_aum else yn(total < min_aum[currency])
            if below == "Y" and not is_cand:
                log.append((x["Id"], name, f"AUM < ambang {currency} ({total:,.0f})"))
                continue
            if len(members) > 1:
                notes.append(f"{len(members)} kelas; ambang memakai AUM total semua kelas")
            if is_cand:
                matched.add(key)
                c = cands[key]
                ocbc = c["status"]
                cnote = c.get("note") or ""
                if ocbc != "Y":
                    verify = True
                    notes.insert(0, "Status distribusi OCBC belum terverifikasi")
                elif "Ada Kelas" in cnote or "Ada Class" in cnote or "pastikan" in cnote or "≠" in cnote:
                    verify = True  # produk resmi, tetapi kelas/kategori perlu dipastikan
                if cnote:
                    notes.append(cnote)
            else:
                ocbc = "N"
            aum = m["aum"]
            rows.append({
                "fund_id": f"PD{x['Id']}",
                "fund_name": name,
                "mi": m["mi"],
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
                "share_class_role": "utama" if is_primary else "kelas_ocbc",
                "n_classes": len(members),
                "screen_aum": "NA" if aum is None else f"{aum:.2f}",
                "screen_fund_total_aum": f"{total:.2f}" if any_aum else "NA",
                "screen_aum_as_of": m["aum_date"] or "NA",
                "screen_source_url": SOURCE_URL,
                "below_aum_threshold": below,
                "in_peer_pool": yn(is_primary and below == "N"),
                "verify": yn(verify),
                "verify_note": "; ".join(notes),
            })

    rows.sort(key=lambda r: (r["peer_group"], r["ocbc_distributed"] == "N", r["fund_name"].lower()))
    with open(ROOT / "config/funds.csv", "w", newline="") as f:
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
    print(f"funds.csv: {len(rows)} baris; dikeluarkan: {len(log)}")
    pg = Counter(r["peer_group"] for r in rows if r["in_peer_pool"] == "Y")
    oc = Counter(r["peer_group"] for r in rows if r["ocbc_distributed"] != "N")
    for g in sorted(set(pg) | set(oc)):
        flag = "  <- peer group kecil" if pg[g] < small else ""
        print(f"  {g:24s} peer pool={pg[g]:4d}  kandidat OCBC={oc[g]:3d}{flag}")
    missing = [cands[k]["pasardana_name"] for k in cands if k not in matched]
    if missing:
        print("Kandidat OCBC tidak ditemukan:", missing)
    print("Alasan dikeluarkan:", Counter(re.sub(r" \(.*", "", r[2]) for r in log))


if __name__ == "__main__":
    main()
