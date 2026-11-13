#!/usr/bin/env python3
"""Pembanding (cross-check) NAB resmi vs reksadana.risanb.com — HANYA untuk rekonsiliasi, tidak untuk skor.

    python scripts/crosscheck_risanb.py --period 2026-10 [--tolerance 0.5] [--years 5]

Keputusan tim WMA (2026-11-12): reksadana.risanb.com (proyek pribadi yang menghimpun data Bibit, Bareksa,
Kontan, Makmur tanpa izin/lisensi dari sumbernya) hanya dipakai sebagai PEMBANDING. Domainnya ada di
scoring.yaml -> sources.crosscheck_only, BUKAN di allowed_domains, sehingga angkanya tidak pernah lolos
collect/clean ke skor, factsheet.csv, atau nav/*.csv.

Yang dilakukan:
- Hanya produk yang SUDAH punya NAB resmi di data/raw/<period>/nav/*.csv (situs MI / sumber berlisensi).
- Produk dicocokkan ke indeks risanb (/api/funds.json) lewat nama di antara produk MI yang sama.
- NAB harian dibandingkan pada tanggal yang sama ({years} tahun terakhir s.d. akhir periode); selisih
  > tolerance (%) dicatat.

Hasil (data/raw/<period>/crosscheck/):
    risanb/funds.json, risanb/nav/<id>.csv   file mentah apa adanya (+ manifest.csv, ditandai "pembanding")
    risanb_match.csv     fund_id, risanb_id, nama, jumlah tanggal sama, selisih median/maks, hari > toleransi
    risanb_nav_diff.csv  fund_id, date, official, risanb, diff_pct, risanb_source   (hanya selisih > toleransi)
    ../crosscheck_gaps.csv  digabung score.py ke data_gaps.csv (produk dengan selisih > toleransi)
"""
import argparse
import hashlib
import json
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from io import BytesIO
from urllib.parse import urlparse

import pandas as pd

from common import load_cfg, period_end, raw_dir, read_csv_if, read_funds
from fetch_mi_nav import match_name, norm

BASE = "https://reksadana.risanb.com"
UA = "Mozilla/5.0 (compatible; fund-benchmark-research/0.1)"


def crosscheck_host_ok(url: str, cfg: dict) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in cfg["sources"].get("crosscheck_only", []))


def get(url: str, cfg: dict) -> bytes:
    if not crosscheck_host_ok(url, cfg):
        raise PermissionError(f"bukan host pembanding (sources.crosscheck_only): {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context()) as r:
        return r.read()


def official_nav(period: str) -> pd.DataFrame:
    frames = [read_csv_if(p, dtype={"fund_id": str}) for p in sorted((raw_dir(period) / "nav").glob("*.csv"))]
    frames = [f for f in frames if f is not None]
    if not frames:
        return pd.DataFrame(columns=["fund_id", "date", "nav", "source_url"])
    return pd.concat(frames)[["fund_id", "date", "nav", "source_url"]]


def match_funds(index: list[dict], funds: pd.DataFrame, fund_ids: set[str]) -> dict:
    """fund_id -> risanb id; dicocokkan per MI (nama MI sama), hanya produk aktif risanb dengan mata uang sama."""
    idx = pd.DataFrame(index)
    idx = idx[idx["active"].fillna(False)].copy()
    idx["_n"] = idx["name"].map(norm)
    out = {}
    for _, f in funds[funds["fund_id"].isin(fund_ids)].iterrows():
        cands = idx[(idx["manager"] == f["mi"]) & (idx["currency"].fillna("") == f.get("currency", ""))]
        cands = cands.rename(columns={"id": "fund_id"})
        rid = match_name(f["fund_name"], cands) if len(cands) else None
        if rid:
            out[f["fund_id"]] = rid
    return out


def compare(off: pd.DataFrame, rs: pd.DataFrame, start: str, end: str, tol: float) -> tuple[dict, pd.DataFrame]:
    m = off.merge(rs, on="date")
    m = m[(m["date"] >= start) & (m["date"] <= end)].copy()
    m["diff_pct"] = (m["risanb"] / m["official"] - 1) * 100
    bad = m[m["diff_pct"].abs() > tol]
    stats = {"tanggal_sama": len(m), "selisih_median_pct": round(float(m["diff_pct"].abs().median()), 4) if len(m) else None,
             "selisih_maks_pct": round(float(m["diff_pct"].abs().max()), 4) if len(m) else None,
             "hari_di_atas_toleransi": len(bad)}
    return stats, bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--tolerance", type=float, default=0.5, help="selisih maks. (%%) sebelum dicatat (default 0.5)")
    ap.add_argument("--years", type=int, default=5, help="rentang perbandingan ke belakang (default 5 tahun)")
    ap.add_argument("--delay", type=float, default=0.3)
    args = ap.parse_args()
    cfg, d = load_cfg(), raw_dir(args.period)
    out = d / "crosscheck"
    (out / "risanb" / "nav").mkdir(parents=True, exist_ok=True)
    end = period_end(args.period)
    start = end.replace(year=end.year - args.years).isoformat()
    now = datetime.now(timezone.utc).date().isoformat()
    manifest, gaps, match_rows, diffs = [], [], [], []

    off = official_nav(args.period)
    if off.empty:
        print("Belum ada NAB resmi di nav/*.csv — tidak ada yang dibandingkan.")
        return
    url = BASE + "/api/funds.json"
    raw = get(url, cfg)
    (out / "risanb" / "funds.json").write_bytes(raw)
    manifest.append(dict(file="crosscheck/risanb/funds.json", source_url=url, retrieved_at_utc=now,
                         sha256=hashlib.sha256(raw).hexdigest(),
                         note="PEMBANDING SAJA (sources.crosscheck_only) — indeks dana reksadana.risanb.com; tidak dipakai untuk skor"))
    funds = read_funds()
    pairs = match_funds(json.loads(raw), funds, set(off["fund_id"]))
    names = dict(zip(funds["fund_id"], funds["fund_name"]))

    for fid in sorted(set(off["fund_id"])):
        rid = pairs.get(fid)
        if not rid:
            match_rows.append(dict(fund_id=fid, risanb_id="", fund_name=names.get(fid, ""), status="tidak cocok di indeks risanb"))
            continue
        url = f"{BASE}/csv/nav/{rid}.csv"
        try:
            raw = get(url, cfg)
            time.sleep(args.delay)
        except (urllib.error.URLError, TimeoutError) as e:
            match_rows.append(dict(fund_id=fid, risanb_id=rid, fund_name=names.get(fid, ""), status=f"gagal unduh: {e}"))
            continue
        f = out / "risanb" / "nav" / f"{rid}.csv"
        f.write_bytes(raw)
        manifest.append(dict(file=str(f.relative_to(d)), source_url=url, retrieved_at_utc=now,
                             sha256=hashlib.sha256(raw).hexdigest(),
                             note=f"PEMBANDING SAJA — NAB {names.get(fid, fid)} ({fid}) dari reksadana.risanb.com; tidak dipakai untuk skor"))
        rs = pd.read_csv(BytesIO(raw), dtype=str).rename(columns={"nav": "risanb", "source": "risanb_source"})
        rs["risanb"] = pd.to_numeric(rs["risanb"], errors="coerce")
        o = off[off["fund_id"] == fid][["date", "nav"]].rename(columns={"nav": "official"})
        o["official"] = pd.to_numeric(o["official"], errors="coerce")
        stats, bad = compare(o, rs[["date", "risanb", "risanb_source"]], start, end.isoformat(), args.tolerance)
        match_rows.append(dict(fund_id=fid, risanb_id=rid, fund_name=names.get(fid, ""), status="dibandingkan", **stats))
        if len(bad):
            diffs.append(bad.assign(fund_id=fid))
            worst = bad.loc[bad["diff_pct"].abs().idxmax()]
            gaps.append(dict(fund_id=fid, field="nav_history",
                             reason=f"Pembanding risanb: {len(bad)} hari selisih NAB > {args.tolerance}% vs sumber resmi "
                                    f"(maks {worst['diff_pct']:+.2f}% pada {worst['date']}); NAB resmi tetap dipakai",
                             sources_tried=url))

    pd.DataFrame(match_rows).to_csv(out / "risanb_match.csv", index=False)
    cols = ["fund_id", "date", "official", "risanb", "diff_pct", "risanb_source"]
    (pd.concat(diffs)[cols] if diffs else pd.DataFrame(columns=cols)).round({"diff_pct": 4}).to_csv(
        out / "risanb_nav_diff.csv", index=False)
    pd.DataFrame(gaps, columns=["fund_id", "field", "reason", "sources_tried"]).to_csv(d / "crosscheck_gaps.csv", index=False)
    man = d / "manifest.csv"
    old = read_csv_if(man)
    allm = pd.concat([old, pd.DataFrame(manifest)]) if old is not None else pd.DataFrame(manifest)
    allm.drop_duplicates("file", keep="last").to_csv(man, index=False)
    done = [r for r in match_rows if r["status"] == "dibandingkan"]
    print(f"produk NAB resmi: {off['fund_id'].nunique()} | cocok & dibandingkan: {len(done)} | "
          f"dengan selisih > {args.tolerance}%: {len(gaps)} -> {(out / 'risanb_match.csv').relative_to(d.parent.parent.parent)}")


if __name__ == "__main__":
    main()
