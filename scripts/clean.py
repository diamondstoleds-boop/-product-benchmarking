#!/usr/bin/env python3
"""Tahap 2 — clean: normalisasi data mentah -> data/<period>/clean/.

    python scripts/clean.py --period 2026-10

Output (data/<period>/clean/):
  universe.csv        funds.csv + flag small_peer_group
  fields.csv          nilai terpilih per (fund_id, field) untuk periode ini + source_url/as_of_date
  history.csv         riwayat bulanan field berubah-waktu (aum, units, equity_alloc, ...)
  nav_monthly.csv     NAB akhir bulan (fund_id, month, date, nav, source_url)
  nav_daily.csv       NAB apa adanya (untuk max drawdown)
  market_monthly.csv  seri pasar/risk-free akhir bulan
  mi_stats.csv        total AUM MI & jumlah produk MI per peer group
  clean_sources.csv / clean_data_gaps.csv
"""
import argparse
import json
import re
from datetime import timedelta

import numpy as np
import pandas as pd

from build_universe import CURRENCY_MAP, EXCLUDED_TYPES, TYPE_MAP, classify_offshore, split_class
from common import (ROOT, Ledger, clean_dir, domain_allowed, factsheet_source_ok, load_cfg, period_end, raw_dir, read_csv_if,
                    read_funds, read_market, source_type_of)

SNAPSHOT_FILE = "pasardana_fundsearch_getall.json"
SNAPSHOT_URL = "https://pasardana.id/api/FundSearchResult/GetAll"
TIME_FIELDS = {"aum", "units", "nav_last", "equity_alloc", "bond_alloc", "mm_alloc", "govt_share", "corp_share",
               "portfolio_ytm", "modified_duration", "avg_credit_rating", "top5_placement_conc",
               "top10_concentration"}
MUST_BE_CURRENT = {"aum", "units", "nav_last"}
TEXT_FIELDS = {"avg_credit_rating", "benchmark_series", "benchmark_name", "event_mi_change", "event_fee_change",
               "event_policy_change"}
MONTH_END_TOLERANCE_DAYS = 7


def parse_fee(text):
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(text))
    return float(m.group(1).replace(",", ".")) if m else None


def snapshot_obs(period_dir, cfg):
    """Ubah snapshot Pasardana (semua periode <= period) menjadi observasi panjang."""
    rows, mi_rows = [], []
    for snap in sorted((ROOT / "data/raw").glob(f"*/{SNAPSHOT_FILE}")):
        sp = snap.parent.name
        if sp > period_dir:
            continue
        data = json.loads(snap.read_text())
        for x in data:
            if not x.get("InvestmentManagerName"):
                continue
            fid = f"PD{x['Id']}"
            as_of = (x.get("AumPublishedDate") or "")[:10]
            if not as_of.startswith(sp):
                continue  # posisi AUM tidak sesuai periode file -> jangan dipakai
            for fld, val in (("aum", x.get("AssetUnderManagement")), ("units", x.get("TotalUnit")),
                             ("nav_last", x.get("NetAssetValue"))):
                if val is not None:
                    rows.append((fid, fld, float(val), SNAPSHOT_URL, as_of))
            if sp == period_dir:
                fee = parse_fee(x.get("InvestmentManagerFee"))
                if fee is not None:
                    rows.append((fid, "mgmt_fee", fee, SNAPSHOT_URL, as_of))
                t = x.get("Type")
                cat = TYPE_MAP.get(t) or (classify_offshore(x["Name"]) if t == 7 else None)
                mi_rows.append(dict(mi=x["InvestmentManagerName"],
                                    currency=CURRENCY_MAP.get(x.get("Currency")),
                                    category=cat if t not in EXCLUDED_TYPES else None,
                                    base=split_class(x["Name"])[0],
                                    aum=x.get("AssetUnderManagement"), as_of=as_of))
    df = pd.DataFrame(rows, columns=["fund_id", "field", "value", "source_url", "as_of_date"])
    return df, pd.DataFrame(mi_rows)


def factsheet_obs(period, cfg):
    """Hanya baris valid: source_url di allowlist atau file unggahan (baris ditolak sudah dicatat oleh collect)."""
    fs = read_csv_if(raw_dir(period) / "factsheet.csv", dtype=str)
    if fs is None:
        return pd.DataFrame(columns=["fund_id", "field", "value", "source_url", "as_of_date"])
    fs = fs[["fund_id", "field", "value", "source_url", "as_of_date"]].dropna()
    return fs[fs["source_url"].map(lambda u: factsheet_source_ok(u, cfg, period))]


def resolve(obs, cfg, period, ledger):
    """Pilih nilai per fund/field/bulan menurut prioritas sumber; catat selisih > toleransi."""
    prio = {s: i for i, s in enumerate(cfg["sources"]["priority"])}
    tol = cfg["sources"]["reconcile_tolerance_pct"] / 100
    end = period_end(period).isoformat()
    obs = obs[obs["as_of_date"] <= end].copy()
    obs["source_type"] = obs["source_url"].map(source_type_of)
    obs["prio"] = obs["source_type"].map(lambda s: prio.get(s, len(prio)))
    obs["month"] = obs["as_of_date"].str[:7]
    obs = obs.sort_values(["fund_id", "field", "month", "prio", "as_of_date"],
                          ascending=[True, True, True, True, False])
    best = obs.groupby(["fund_id", "field", "month"], as_index=False).first()

    # rekonsiliasi angka antar sumber pada bulan yang sama
    num = obs[~obs["field"].isin(TEXT_FIELDS)].copy()
    num["v"] = pd.to_numeric(num["value"], errors="coerce")
    for (fid, fld, mon), g in num.groupby(["fund_id", "field", "month"]):
        if g["source_type"].nunique() > 1:
            ref = g.iloc[0]["v"]
            for _, r in g.iloc[1:].iterrows():
                if ref and r["v"] is not None and abs(r["v"] - ref) / abs(ref) > tol:
                    ledger.gap(fid, fld, f"Selisih sumber > {tol:.0%} ({mon}): {g.iloc[0]['source_type']}="
                               f"{ref} vs {r['source_type']}={r['v']}", r["source_url"])

    hist = best[best["field"].isin(TIME_FIELDS)]
    latest = best.sort_values("month").groupby(["fund_id", "field"], as_index=False).last()
    stale = latest["field"].isin(MUST_BE_CURRENT) & (latest["month"] != period)
    for _, r in latest[stale].iterrows():
        ledger.gap(r["fund_id"], r["field"], f"Data terakhir {r['month']}, bukan {period}")
    current = latest[~stale]
    cols = ["fund_id", "field", "value", "source_url", "as_of_date", "source_type"]
    return current[cols], hist[["fund_id", "field", "month", "value", "source_url", "as_of_date"]]


def load_nav(period, ledger, cfg):
    frames = []
    for p in sorted((raw_dir(period) / "nav").glob("*.csv")):
        df = read_csv_if(p, dtype={"fund_id": str})
        if df is not None:
            frames.append(df[["fund_id", "date", "nav", "source_url"]])
    if not frames:
        empty = pd.DataFrame(columns=["fund_id", "date", "nav", "source_url"])
        return empty, pd.DataFrame(columns=["fund_id", "month", "date", "nav", "source_url"])
    nav = pd.concat(frames).dropna(subset=["fund_id", "date", "nav", "source_url"])
    nav = nav[nav["source_url"].map(lambda u: domain_allowed(u, cfg))]
    nav["date"] = pd.to_datetime(nav["date"])
    nav["nav"] = pd.to_numeric(nav["nav"], errors="coerce")
    nav = nav[nav["nav"] > 0].drop_duplicates(["fund_id", "date"], keep="first").sort_values(["fund_id", "date"])
    nav = nav[nav["date"] <= pd.Timestamp(period_end(period))]
    nav["month"] = nav["date"].dt.strftime("%Y-%m")
    m = nav.groupby(["fund_id", "month"], as_index=False).last()
    mend = pd.to_datetime(m["month"]) + pd.offsets.MonthEnd(0)
    ok = (mend - m["date"]) <= timedelta(days=MONTH_END_TOLERANCE_DAYS)
    for _, r in m[~ok].iterrows():
        ledger.gap(r["fund_id"], "nav", f"NAB akhir bulan {r['month']} tidak ada (terakhir {r['date'].date()})")
    m = m[ok]
    m["date"] = m["date"].dt.date.astype(str)
    nav["date"] = nav["date"].dt.date.astype(str)
    return nav.drop(columns="month"), m[["fund_id", "month", "date", "nav", "source_url"]]


def load_market(period, cfg):
    m = read_market(period)
    if m is None:
        return pd.DataFrame(columns=["series", "month", "date", "value", "source_url"])
    m = m.dropna(subset=["series", "date", "value", "source_url"]).copy()
    m = m[m["source_url"].map(lambda u: domain_allowed(u, cfg))]
    m["date"] = pd.to_datetime(m["date"])
    m = m[m["date"] <= pd.Timestamp(period_end(period))].sort_values(["series", "date"])
    m["month"] = m["date"].dt.strftime("%Y-%m")
    m = m.groupby(["series", "month"], as_index=False).last()
    m["date"] = m["date"].dt.date.astype(str)
    return m[["series", "month", "date", "value", "source_url"]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    args = ap.parse_args()
    cfg, ledger = load_cfg(), Ledger()
    out = clean_dir(args.period)
    out.mkdir(parents=True, exist_ok=True)

    uni = read_funds()
    pool = uni[uni["in_peer_pool"] == "Y"].groupby("peer_group").size()
    small = cfg["peer_groups"]["small_group_threshold"]
    uni["peer_pool_size"] = uni["peer_group"].map(pool).fillna(0).astype(int)
    uni["small_peer_group"] = np.where(uni["peer_pool_size"] < small, "Y", "N")
    uni.to_csv(out / "universe.csv", index=False)

    snap, mi_raw = snapshot_obs(args.period, cfg)
    obs = pd.concat([snap.astype({"value": str}), factsheet_obs(args.period, cfg)], ignore_index=True)
    obs = obs[obs["fund_id"].isin(set(uni["fund_id"]))]
    current, hist = resolve(obs, cfg, args.period, ledger)
    # catatan: fee dari Pasardana adalah batas maksimum prospektus, bukan fee aktual
    fee_pd = (current["field"] == "mgmt_fee") & (current["source_type"] == "pasardana")
    for fid in current.loc[fee_pd, "fund_id"]:
        ledger.gap(fid, "mgmt_fee", "Fee aktual fact sheet belum ada; dipakai fee maksimum (Pasardana)")
    current.to_csv(out / "fields.csv", index=False)
    hist.to_csv(out / "history.csv", index=False)
    for _, r in current.iterrows():
        ledger.src(r["fund_id"], r["field"], r["value"], r["source_url"], r["as_of_date"])

    # statistik MI dari snapshot periode ini
    if len(mi_raw):
        aum_idr = mi_raw[(mi_raw["currency"] == "IDR")].groupby("mi")["aum"].sum(min_count=1)
        cnt = (mi_raw.dropna(subset=["category"]).drop_duplicates(["mi", "base", "category", "currency"])
               .assign(peer_group=lambda d: d["category"] + "-" + d["currency"])
               .groupby(["mi", "peer_group"]).size().rename("mi_products_in_category").reset_index())
        cnt["mi_total_aum"] = cnt["mi"].map(aum_idr)
        cnt["as_of_date"] = mi_raw["as_of"].mode().iloc[0]
        cnt["source_url"] = SNAPSHOT_URL
        cnt["note"] = "AUM MI = jumlah AUM produk IDR (USD tidak dikonversi: kurs belum tersedia)"
        cnt.to_csv(out / "mi_stats.csv", index=False)
    else:
        ledger.gap("*", "mi_stats", "Snapshot tidak tersedia; metrik kualitas MI NA")
        pd.DataFrame(columns=["mi", "peer_group", "mi_products_in_category", "mi_total_aum",
                              "as_of_date", "source_url", "note"]).to_csv(out / "mi_stats.csv", index=False)

    nav_daily, nav_m = load_nav(args.period, ledger, cfg)
    # NAB akhir bulan dari arsip snapshot/fact sheet (field nav_last) sebagai pelengkap:
    # dipakai hanya untuk bulan yang tidak ada di nav/*.csv. Riwayat bertambah tiap bulan.
    navh = hist[hist["field"] == "nav_last"].copy()
    if len(navh):
        navh = navh.rename(columns={"value": "nav", "as_of_date": "date"})[["fund_id", "month", "date", "nav", "source_url"]]
        mend = pd.to_datetime(navh["month"]) + pd.offsets.MonthEnd(0)
        navh = navh[(mend - pd.to_datetime(navh["date"])).dt.days <= MONTH_END_TOLERANCE_DAYS]
        key = set(zip(nav_m["fund_id"], nav_m["month"]))
        add = navh[[(f, m) not in key for f, m in zip(navh["fund_id"], navh["month"])]]
        nav_m = pd.concat([nav_m, add], ignore_index=True).sort_values(["fund_id", "month"])
    nav_daily.to_csv(out / "nav_daily.csv", index=False)
    nav_m.to_csv(out / "nav_monthly.csv", index=False)
    load_market(args.period, cfg).to_csv(out / "market_monthly.csv", index=False)

    ledger.write(out, prefix="clean_")
    print(f"universe={len(uni)} fields={len(current)} history={len(hist)} "
          f"nav_monthly_funds={nav_m['fund_id'].nunique()} gaps={len(ledger.gaps)}")


if __name__ == "__main__":
    main()
