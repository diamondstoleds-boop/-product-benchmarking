#!/usr/bin/env python3
"""Tahap 5 — dashboard: susun reports/<period>.html (interaktif, satu file, bisa dibuka offline).

    python scripts/dashboard.py --period 2026-10

Membaca data/<period>/scores.csv (+ bulan lalu bila ada) dan config/scoring.yaml, lalu menyisipkan
datanya sebagai JSON ke scripts/dashboard_template.html. Tidak ada angka baru yang dihitung di sini
selain agregasi tampilan (median peer, cakupan data); semua metrik berasal dari score.py.
"""
import argparse
import json
import math
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from common import ROOT, load_cfg, out_dir, raw_dir, read_csv_if
from report import BULAN, PILLAR_LABEL, compute_watchlist, load_prev, short_mi

TEMPLATE = Path(__file__).with_name("dashboard_template.html")

METRIC_LABEL = {
    "ret_1y": "Return 1Y", "ret_3y_ann": "Return 3Y p.a.", "ret_5y_ann": "Return 5Y p.a.",
    "excess_ret_3y_ann": "Excess return 3Y", "vol_3y": "Volatilitas 3Y", "max_drawdown_3y": "Max drawdown 3Y",
    "downside_dev_3y": "Downside dev. 3Y", "sharpe_3y": "Sharpe 3Y", "sortino_3y": "Sortino 3Y",
    "pct_rolling12m_top_half": "Rolling 12M di Q1–Q2", "quartile_stability_12m": "Stabilitas quartile",
    "aum_latest": "AUM", "aum_growth_1y": "Pertumbuhan AUM 1Y", "net_flow_1y_pct": "Net flow 1Y",
    "unit_trend_1y": "Tren unit 1Y", "mgmt_fee": "Management fee", "subscription_fee": "Subscription fee",
    "redemption_fee": "Redemption fee", "total_expense": "Total expense", "mi_total_aum": "AUM MI",
    "fund_age_years": "Umur produk", "mi_products_in_category": "Produk MI di kategori",
    "net_yield": "Net yield", "negative_months_3y": "Bulan negatif 3Y", "top5_placement_conc": "Konsentrasi top-5",
    "portfolio_ytm": "YTM portofolio", "avg_credit_rating": "Rating kredit rata-rata",
    "allocation_consistency": "Konsistensi alokasi", "beta": "Beta", "top10_concentration": "Konsentrasi top-10",
}
# satuan tampilan: frac = pecahan (0.05 -> 5,0%), pp = sudah dalam % (1.5 -> 1,50%)
FRACTION = {"ret_1y", "ret_3y_ann", "ret_5y_ann", "excess_ret_3y_ann", "vol_3y", "max_drawdown_3y",
            "downside_dev_3y", "pct_rolling12m_top_half", "quartile_stability_12m", "aum_growth_1y",
            "net_flow_1y_pct", "unit_trend_1y", "net_yield"}
PERCENT_PT = {"mgmt_fee", "subscription_fee", "redemption_fee", "total_expense", "top5_placement_conc",
              "portfolio_ytm", "allocation_consistency", "top10_concentration"}
MONEY = {"aum_latest", "mi_total_aum"}


def unit_of(m):
    return "frac" if m in FRACTION else "pp" if m in PERCENT_PT else "money" if m in MONEY else "num"


def clean(v, nd=4):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return None
    if isinstance(v, (np.floating, float)):
        return round(float(v), nd)
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def metric_spec(cfg):
    """Daftar metrik terskor per kategori, urut pilar (dari scoring.yaml)."""
    out = {}
    for cat in cfg["peer_groups"]["categories"]:
        rows = []
        for pillar, ms in cfg["pillars"].items():
            ms = ms[cat] if pillar == "H_khusus" else ms
            for m, spec in ms.items():
                if spec["direction"] != "info":
                    rows.append({"key": m, "pillar": pillar, "dir": spec["direction"]})
        out[cat] = rows
    return out


def metric_values(r, spec):
    """[nilai, percentile, quartile] per metrik kategori; metrik yang seluruhnya NA dihilangkan."""
    out = {}
    for x in spec:
        m = x["key"]
        v = [clean(r[m]), clean(r[f"{m}_pct"], 1), clean(r[f"{m}_q"])]
        if any(e is not None for e in v):
            out[m] = v
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    args = ap.parse_args()
    P, cfg = args.period, load_cfg()
    s = pd.read_csv(out_dir(P) / "scores.csv", dtype={"fund_id": str})
    prev1, prev2 = load_prev(P, 1), load_prev(P, 2)
    pillars = list(cfg["pillars"].keys())
    specs = metric_spec(cfg)
    all_metrics = sorted({m["key"] for rows in specs.values() for m in rows})

    p1 = prev1.set_index("fund_id") if prev1 is not None else None
    funds = []
    for _, r in s.iterrows():
        f = {
            "id": r["fund_id"], "name": r["fund_name"], "mi": short_mi(r["mi"]), "pg": r["peer_group"],
            "cat": r["category"], "ccy": r["currency"],
            "ocbc": {"Y": 2, "KANDIDAT": 1}.get(r["ocbc_distributed"], 0),
            "syariah": r["syariah"] == "Y", "index": r["index_flag"] == "Y", "etf": r["etf_flag"] == "Y",
            "below": r["below_aum_threshold"] == "Y", "pool": r["in_peer_pool"] == "Y",
            "launch": clean(r["launch_date"]), "tr": clean(r["track_record_months"]),
            "status": r["rating_status"], "ind": r.get("indicative_peer_coverage") == "Y", "stars": clean(r["stars"]), "score": clean(r["total_score"], 1),
            "cov": clean(r["total_coverage"], 3), "pct": clean(r["total_pct"], 1), "q": clean(r["total_q"]),
            "pil": {k: clean(r[k], 1) for k in pillars},
            "m": metric_values(r, specs[r["category"]]),
            "aum6": clean(r["aum_change_6m"]),
            "verify": r.get("verify") == "Y", "note": clean(r.get("verify_note")) if pd.notna(r.get("verify_note")) else None,
        }
        if p1 is not None and r["fund_id"] in p1.index:
            pr = p1.loc[r["fund_id"]]
            f["prev"] = {"stars": clean(pr["stars"]), "q": clean(pr["total_q"]), "score": clean(pr["total_score"], 1)}
        funds.append(f)

    oc = s[s["ocbc_distributed"] != "N"]
    wl = [{"id": r["fund_id"], "reason": t, "detail": d} for r, t, d in compute_watchlist(P, cfg, oc, prev1, prev2)]

    gaps = read_csv_if(out_dir(P) / "data_gaps.csv", dtype=str)
    gap_fields = []
    if gaps is not None and len(gaps):
        top = gaps.groupby("field").agg(n=("fund_id", "nunique"), reason=("reason", "first"))
        top = top.sort_values("n", ascending=False).head(12)
        gap_fields = [{"field": k, "label": METRIC_LABEL.get(k, k), "n": int(v.n), "reason": v.reason}
                      for k, v in top.iterrows()]
    status = json.loads((raw_dir(P) / "collect_status.json").read_text()) \
        if (raw_dir(P) / "collect_status.json").exists() else {}

    y, mth = map(int, P.split("-"))
    order = [f"{c}-{k}" for c in cfg["peer_groups"]["categories"] for k in cfg["peer_groups"]["currencies"]]
    payload = {
        "period": P, "periodLabel": f"{BULAN[mth - 1]} {y}", "asOf": s["as_of_date"].iloc[0],
        "generated": date.today().isoformat(), "hasPrev": prev1 is not None, "hasPrev2": prev2 is not None,
        "peerGroups": [pg for pg in order if (s["peer_group"] == pg).any()],
        "pillars": [{"key": k, "label": PILLAR_LABEL.get(k, k)} for k in pillars],
        "pillarWeights": cfg["pillar_weights"], "metrics": specs,
        "metricLabel": METRIC_LABEL, "metricUnit": {m: unit_of(m) for m in all_metrics},
        "smallLabel": cfg["peer_groups"]["small_group_label"], "smallN": cfg["peer_groups"]["small_group_threshold"],
        "minCov": cfg["na_policy"]["total_min_weight_coverage"], "minTrack": cfg["stars"]["min_track_record_months"],
        "watchRules": cfg["watchlist"], "watchlist": wl, "gapFields": gap_fields,
        "navFunds": status.get("nav_funds", 0), "disclaimer": cfg["report"]["disclaimer"],
        "funds": funds,
    }
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = TEMPLATE.read_text().replace("/*__DATA__*/null", data).replace("__TITLE__", f"Benchmark Reksa Dana · {payload['periodLabel']}")
    dst = ROOT / "reports" / f"{P}.html"
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(html)
    print(f"dashboard: {dst.relative_to(ROOT)} ({len(funds)} produk, {len(html) / 1024:,.0f} KB)")


if __name__ == "__main__":
    main()
