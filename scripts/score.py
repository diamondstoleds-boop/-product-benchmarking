#!/usr/bin/env python3
"""Tahap 3 — score: metrik, percentile, quartile, skor pilar, skor total, bintang.

    python scripts/score.py --period 2026-10

Output: data/<period>/scores.csv, data/<period>/sources.csv, data/<period>/data_gaps.csv
Semua parameter (arah, bobot, ambang) dibaca dari config/scoring.yaml.
"""
import argparse
import math
import re

import numpy as np
import pandas as pd

from common import (Ledger, clean_dir, load_cfg, month_range, out_dir, period_end, raw_dir,
                    read_csv_if, shift_period)

COMPUTED = "computed:scripts/score.py"
RATING_SCALE = ["D", "SD", "CCC", "B-", "B", "B+", "BB-", "BB", "BB+", "BBB-", "BBB", "BBB+",
                "A-", "A", "A+", "AA-", "AA", "AA+", "AAA"]  # skor = indeks + 2 -> AAA=20, D=1(khusus)


def rating_score(text):
    if text is None or (isinstance(text, float) and math.isnan(text)):
        return None
    t = re.sub(r"^(id|ina|i|\(idn\))", "", str(text).strip(), flags=re.I).upper().replace("(SY)", "").strip()
    t = re.sub(r"\(IDN\)$", "", t).strip()
    if t not in RATING_SCALE:
        return None
    return 1 if t == "D" else RATING_SCALE.index(t) + 1


# ----------------------------------------------------------------------------- data
class Data:
    def __init__(self, period):
        d = clean_dir(period)
        self.period = period
        self.end = pd.Timestamp(period_end(period))
        self.uni = pd.read_csv(d / "universe.csv", keep_default_na=False, dtype=str)
        f = pd.read_csv(d / "fields.csv", dtype=str)
        self.fields = {(r.fund_id, r.field): r for r in f.itertuples()}
        h = pd.read_csv(d / "history.csv", dtype={"value": str})
        self.hist = {(r.fund_id, r.field, r.month): r for r in h.itertuples()}
        self.mi = pd.read_csv(d / "mi_stats.csv").set_index(["mi", "peer_group"])
        nm = pd.read_csv(d / "nav_monthly.csv", dtype={"fund_id": str})
        months = month_range(period, 73)
        self.months = months
        self.nav = (nm.pivot(index="month", columns="fund_id", values="nav").reindex(months)
                    if len(nm) else pd.DataFrame(index=months))
        self.nav_src = nm.sort_values("month").groupby("fund_id")["source_url"].last().to_dict() if len(nm) else {}
        self.ret = self.nav / self.nav.shift(1) - 1
        nd = pd.read_csv(d / "nav_daily.csv", dtype={"fund_id": str})
        nd["date"] = pd.to_datetime(nd["date"]) if len(nd) else nd["date"]
        self.nav_daily = {k: g.set_index("date")["nav"] for k, g in nd.groupby("fund_id")} if len(nd) else {}
        mk = pd.read_csv(d / "market_monthly.csv")
        self.market = (mk.pivot(index="month", columns="series", values="value").reindex(months)
                       if len(mk) else pd.DataFrame(index=months))
        self.market_src = mk.groupby("series")["source_url"].last().to_dict() if len(mk) else {}

    def field(self, fid, name):
        return self.fields.get((fid, name))

    def num(self, fid, name):
        r = self.field(fid, name)
        if r is None:
            return None, None
        try:
            return float(r.value), r
        except (TypeError, ValueError):
            return None, r

    def hist_num(self, fid, name, month):
        r = self.hist.get((fid, name, month))
        try:
            return (float(r.value), r) if r is not None else (None, None)
        except (TypeError, ValueError):
            return None, r


# ----------------------------------------------------------------------------- metrics
def nav_at(D, fid, months_back):
    if fid not in D.nav.columns:
        return None
    v = D.nav.at[shift_period(D.period, -months_back), fid]
    return None if pd.isna(v) else float(v)


def window_returns(D, fid, n):
    if fid not in D.ret.columns:
        return None
    w = D.ret[fid].iloc[-n:]
    return None if len(w) < n or w.isna().any() else w


def rf_monthly(D, ccy, n):
    s = f"RF_{ccy}"
    if s not in D.market.columns:
        return None
    w = D.market[s].iloc[-n:]
    if w.isna().any():
        return None
    return (1 + w.astype(float) / 100) ** (1 / 12) - 1


def series_returns(D, series, n):
    if not series or series not in D.market.columns:
        return None
    lv = D.market[series].astype(float)
    r = (lv / lv.shift(1) - 1).iloc[-n:]
    return None if r.isna().any() else r


def annualize(total_return, years):
    return (1 + total_return) ** (1 / years) - 1


def compute_metrics(D, row, ledger, r12_pct, configured):
    fid, ccy, cat = row["fund_id"], row["currency"], row["category"]
    m, why = {}, {}
    src = D.nav_src.get(fid, "")
    as_of = D.end.date().isoformat()

    def put(name, value, reason=None, url=None, asof=None):
        if name not in configured:          # metrik tidak ada di scoring.yaml -> tidak dihitung/dicatat
            return
        if value is None or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
            m[name] = np.nan
            why[name] = reason or "tidak tersedia"
        else:
            m[name] = float(value)
            ledger.src(fid, name, round(float(value), 6), url if url is not None else src,
                       asof or as_of, COMPUTED if url is None or url == src else "input")

    n0 = nav_at(D, fid, 0)
    # A. Kinerja
    for name, k, yrs in (("ret_1y", 12, 1), ("ret_3y_ann", 36, 3), ("ret_5y_ann", 60, 5)):
        nk = nav_at(D, fid, k)
        put(name, None if (n0 is None or nk is None) else annualize(n0 / nk - 1, yrs),
            f"NAB historis < {k} bulan")
    bench, _ = D.field(fid, "benchmark_series"), None
    bser = bench.value if bench is not None else None
    if bser and bser in D.market.columns and not pd.isna(m.get("ret_3y_ann")):
        b0, b36 = D.market[bser].iloc[-1], D.market[bser].iloc[-37]
        put("excess_ret_3y_ann", None if pd.isna(b0) or pd.isna(b36)
            else m["ret_3y_ann"] - annualize(float(b0) / float(b36) - 1, 3), "Seri benchmark < 36 bulan")
    else:
        bcum, rb = D.num(fid, "benchmark_ret_3y_cum")
        if bcum is not None and not pd.isna(m.get("ret_3y_ann")):
            put("excess_ret_3y_ann", m["ret_3y_ann"] - annualize(bcum / 100, 3), None,
                rb.source_url, rb.as_of_date)
        else:
            put("excess_ret_3y_ann", None, "Return 3Y NA" if pd.isna(m.get("ret_3y_ann"))
                else "Benchmark resmi (seri/return fact sheet) belum tersedia")
    # rekonsiliasi dengan return fact sheet (bukan untuk skor)
    for mk, fk, yrs in (("ret_1y", "fs_ret_1y", 1), ("ret_3y_ann", "fs_ret_3y_cum", 3), ("ret_5y_ann", "fs_ret_5y_cum", 5)):
        fv, rf_ = D.num(fid, fk)
        if fv is not None and not pd.isna(m.get(mk)):
            fs_ann = annualize(fv / 100, yrs)
            if abs(fs_ann - m[mk]) > 0.02:
                ledger.gap(fid, mk, f"Selisih vs fact sheet > 2 pp: hitung NAB={m[mk]:.2%}, fact sheet={fs_ann:.2%}",
                           rf_.source_url)

    # B. Risiko & C. Risk-adjusted
    r36 = window_returns(D, fid, 36)
    rf = rf_monthly(D, ccy, 36)
    put("vol_3y", None if r36 is None else r36.std(ddof=1) * math.sqrt(12), "NAB historis < 37 bulan")
    mdd = None
    if r36 is not None:
        daily = D.nav_daily.get(fid)
        start = D.end - pd.DateOffset(years=3)
        if daily is not None and (daily.index > start).sum() >= 36 * 15:
            s = daily[daily.index >= start]
        else:
            s = D.nav[fid].iloc[-37:]
        mdd = float(-(s / s.cummax() - 1).min())
    put("max_drawdown_3y", mdd, "NAB historis < 37 bulan")
    if r36 is None:
        for k in ("downside_dev_3y", "sharpe_3y", "sortino_3y"):
            put(k, None, "NAB historis < 37 bulan")
    elif rf is None:
        for k in ("downside_dev_3y", "sharpe_3y", "sortino_3y"):
            put(k, None, f"Risk-free RF_{ccy} 36 bulan belum tersedia")
    else:
        ex = r36.values - rf.values
        dd = math.sqrt(np.mean(np.minimum(ex, 0) ** 2)) * math.sqrt(12)
        rf_ann = float(np.prod(1 + rf.values) ** (12 / 36) - 1)
        excess = m["ret_3y_ann"] - rf_ann if not pd.isna(m["ret_3y_ann"]) else None
        put("downside_dev_3y", dd)
        put("sharpe_3y", None if excess is None or m["vol_3y"] == 0 else excess / m["vol_3y"], "Vol 0/NA")
        put("sortino_3y", None if excess is None or dd == 0 else excess / dd, "Downside deviation 0")

    # D. Konsistensi (percentile return rolling 12M di peer group)
    p = r12_pct.get(fid)
    if p is None:
        put("pct_rolling12m_top_half", None, "NAB historis < 48 bulan")
        put("quartile_stability_12m", None, "NAB historis < 48 bulan")
    else:
        last36 = p.iloc[-36:]
        put("pct_rolling12m_top_half", (last36.dropna() <= 50).mean() if last36.notna().sum() >= 24 else None,
            "Kurang dari 24 jendela rolling 12M")
        last12 = p.iloc[-12:]
        if last12.notna().all():
            q = np.ceil(last12.clip(lower=1) / 25).clip(1, 4)
            put("quartile_stability_12m", 1 - (q.diff().fillna(0) != 0).sum() / 11)
        else:
            put("quartile_stability_12m", None, "Quartile 12 bulan terakhir tidak lengkap")

    # E. AUM & arus dana
    aum, ra = D.num(fid, "aum")
    put("aum_latest", aum, "AUM periode ini tidak tersedia",
        ra.source_url if ra is not None else None, ra.as_of_date if ra is not None else None)
    a12, _ = D.hist_num(fid, "aum", shift_period(D.period, -12))
    put("aum_growth_1y", None if aum is None or not a12 else aum / a12 - 1, "AUM 12 bulan lalu tidak tersedia",
        ra.source_url if ra is not None else None)
    a6, _ = D.hist_num(fid, "aum", shift_period(D.period, -6))
    m["_aum_change_6m"] = (aum / a6 - 1) if aum and a6 else np.nan
    flows, okf = 0.0, True
    for k in range(12, 0, -1):
        mo, prev = shift_period(D.period, -k + 1), shift_period(D.period, -k)
        at, _ = D.hist_num(fid, "aum", mo)
        ap, _ = D.hist_num(fid, "aum", prev)
        rt = D.ret.at[mo, fid] if fid in D.ret.columns else np.nan
        if at is None or ap is None or pd.isna(rt):
            okf = False
            break
        flows += at - ap * (1 + rt)
    put("net_flow_1y_pct", flows / a12 if okf and a12 else None,
        "Riwayat AUM bulanan 12 bln dan/atau NAB tidak lengkap")
    u0, _ = D.num(fid, "units")
    u12, _ = D.hist_num(fid, "units", shift_period(D.period, -12))
    put("unit_trend_1y", None if u0 is None or not u12 else u0 / u12 - 1, "Unit 12 bulan lalu tidak tersedia")

    # Biaya (hanya bila metriknya terdaftar di scoring.yaml)
    for k in ("mgmt_fee", "subscription_fee", "redemption_fee", "total_expense"):
        v, r = D.num(fid, k)
        put(k, v, "Tidak tersedia di fact sheet/prospektus", r.source_url if r is not None else None,
            r.as_of_date if r is not None else None)

    # G. Kualitas MI
    key = (row["mi"], row["peer_group"])
    if key in D.mi.index:
        st = D.mi.loc[key]
        put("mi_total_aum", st["mi_total_aum"], "AUM MI tidak tersedia", st["source_url"], st["as_of_date"])
        put("mi_products_in_category", st["mi_products_in_category"], None, st["source_url"], st["as_of_date"])
    else:
        put("mi_total_aum", None, "Statistik MI tidak tersedia")
        put("mi_products_in_category", None, "Statistik MI tidak tersedia")
    try:
        launch = pd.Timestamp(row["launch_date"])
        age = (D.end - launch).days / 365.25
        put("fund_age_years", age, None, row["screen_source_url"], row["screen_aum_as_of"])
        m["_track_months"] = (D.end.year - launch.year) * 12 + D.end.month - launch.month
    except (ValueError, TypeError):
        put("fund_age_years", None, "Tanggal peluncuran tidak tersedia")
        m["_track_months"] = np.nan

    # H. Khusus kategori
    def fs(name, reason="Tidak tersedia di fact sheet"):
        v, r = D.num(fid, name)
        put(name, v, reason, r.source_url if r is not None else None, r.as_of_date if r is not None else None)

    if cat == "Pasar Uang":
        n1 = nav_at(D, fid, 1)
        put("net_yield", None if n0 is None or n1 is None else (n0 / n1) ** 12 - 1, "NAB bulan lalu tidak tersedia")
        put("negative_months_3y", None if r36 is None else int((r36 < 0).sum()), "NAB historis < 37 bulan")
        fs("top5_placement_conc")
    elif cat == "Pendapatan Tetap":
        fs("portfolio_ytm")
        r = D.field(fid, "avg_credit_rating")
        put("avg_credit_rating", rating_score(r.value) if r is not None else None,
            "Rating tidak tersedia/tidak dikenali", r.source_url if r is not None else None,
            r.as_of_date if r is not None else None)
        fs("modified_duration")
        g, rg = D.num(fid, "govt_share")
        put("govt_vs_corp_share", g, "Porsi pemerintah tidak tersedia", rg.source_url if rg is not None else None,
            rg.as_of_date if rg is not None else None)
    elif cat == "Campuran":
        eq = [D.hist_num(fid, "equity_alloc", mo)[0] for mo in month_range(D.period, 12)]
        eq = [x for x in eq if x is not None]
        bd = [D.hist_num(fid, "bond_alloc", mo)[0] for mo in month_range(D.period, 12)]
        bd = [x for x in bd if x is not None]
        put("allocation_consistency", float(np.std(eq, ddof=1)) if len(eq) >= 6 else None,
            "Alokasi saham < 6 bulan dalam 12 bulan terakhir", "factsheet.csv")
        put("avg_equity_alloc", float(np.mean(eq)) if eq else None, "Alokasi saham tidak tersedia", "factsheet.csv")
        put("avg_bond_alloc", float(np.mean(bd)) if bd else None, "Alokasi obligasi tidak tersedia", "factsheet.csv")
    elif cat == "Saham":
        mkt = "IHSG" if ccy == "IDR" else bser
        rm = series_returns(D, mkt, 36)
        if r36 is None or rm is None:
            put("beta", None, "NAB < 37 bulan" if r36 is None else f"Seri indeks {mkt or 'MSCI/benchmark'} 36 bulan belum tersedia")
        else:
            put("beta", float(np.cov(r36.values, rm.values, ddof=1)[0, 1] / np.var(rm.values, ddof=1)))
        fs("top10_concentration")
    return m, why


def rolling12_percentiles(D, uni, cfg):
    """Percentile return 12M per bulan (60 bulan terakhir) di dalam peer pool."""
    r12 = D.nav / D.nav.shift(12) - 1
    out = {}
    for pg, g in uni.groupby("peer_group"):
        pool = [f for f in g.loc[g["in_peer_pool"] == "Y", "fund_id"] if f in r12.columns]
        others = [f for f in g.loc[g["in_peer_pool"] != "Y", "fund_id"] if f in r12.columns]
        if not pool:
            continue
        sub = r12[pool]
        ranks = sub.rank(axis=1, ascending=False, method="average")
        n = sub.notna().sum(axis=1)
        pct = 1 + 99 * (ranks - 1).div((n - 1).where(n > 1), axis=0)
        for f in pool:
            if sub[f].notna().sum():
                out[f] = pct[f]
        for f in others:
            vals = []
            for mo in r12.index:
                x, pv = r12.at[mo, f], sub.loc[mo].dropna()
                vals.append(np.nan if pd.isna(x) or len(pv) < 1 else place(pv, x, True))
            if not all(pd.isna(vals)):
                out[f] = pd.Series(vals, index=r12.index)
    return out


# ----------------------------------------------------------------------------- ranking
def place(pool: pd.Series, x: float, higher: bool) -> float:
    better = (pool > x).sum() if higher else (pool < x).sum()
    eq = (pool == x).sum()
    rank, n = 1 + better + eq / 2, len(pool) + 1
    return 1 + 99 * (rank - 1) / (n - 1)


def pct_rank(values: pd.Series, in_pool: pd.Series, higher: bool) -> pd.Series:
    out = pd.Series(np.nan, index=values.index)
    pool = values[in_pool & values.notna()]
    if len(pool) >= 2:
        r = pool.rank(ascending=not higher, method="average")
        out[pool.index] = 1 + 99 * (r - 1) / (len(pool) - 1)
    if len(pool) >= 1:
        for i in values.index[~in_pool & values.notna()]:
            out[i] = place(pool, values[i], higher)
    return out


def quartile(p):
    if pd.isna(p):
        return np.nan
    return 1 if p <= 25 else 2 if p <= 50 else 3 if p <= 75 else 4


def stars_for(p_pos, dist):
    cum = 0.0
    for d in dist:
        cum += d["pct"] / 100
        if p_pos <= cum + 1e-12:
            return d["stars"]
    return dist[-1]["stars"]


def metric_spec(cfg, category):
    """{pillar: {metric: spec}} untuk satu kategori."""
    out = {}
    for pillar, metrics in cfg["pillars"].items():
        out[pillar] = metrics[category] if pillar == "H_khusus" else metrics
    return out


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    args = ap.parse_args()
    cfg, ledger = load_cfg(), Ledger()
    D = Data(args.period)
    uni = D.uni.copy()
    r12_pct = rolling12_percentiles(D, uni, cfg)

    configured = {m for cat in cfg["peer_groups"]["categories"] for ms in metric_spec(cfg, cat).values() for m in ms}
    recs, reasons = [], {}
    for _, row in uni.iterrows():
        m, why = compute_metrics(D, row, ledger, r12_pct, configured)
        recs.append({"fund_id": row["fund_id"], **m})
        reasons[row["fund_id"]] = why
    met = pd.DataFrame(recs).set_index("fund_id")
    df = uni.set_index("fund_id").join(met)
    in_pool = df["in_peer_pool"] == "Y"
    na_cfg, rk, st = cfg["na_policy"], cfg["ranking"], cfg["stars"]

    all_metrics = []
    for cat in cfg["peer_groups"]["categories"]:
        for pillar, metrics in metric_spec(cfg, cat).items():
            for mname in metrics:
                if mname not in all_metrics:
                    all_metrics.append(mname)
    for mname in all_metrics:
        if mname not in df:
            df[mname] = np.nan
        df[f"{mname}_pct"] = np.nan
        df[f"{mname}_q"] = np.nan
    pillars = list(cfg["pillars"].keys())
    for p in pillars:
        df[p] = np.nan

    full_cov = na_cfg.get("min_peer_metric_coverage", 0)
    ind_cov = min(na_cfg.get("indicative_min_peer_metric_coverage", full_cov), full_cov)
    indicative = pd.Series(False, index=df.index)   # produk yang skornya memakai metrik berstatus indikatif
    for pg, idx in df.groupby("peer_group").groups.items():
        g = df.loc[idx]
        cat = g["category"].iloc[0]
        spec = metric_spec(cfg, cat)
        ipool = in_pool.loc[idx]
        for pillar, metrics in spec.items():
            num = pd.Series(0.0, index=idx)
            wsum = pd.Series(0.0, index=idx)
            wtot = sum(s.get("weight", 0) for s in metrics.values() if s["direction"] != "info")
            for mname, s in metrics.items():
                if s["direction"] == "info" or mname not in g:
                    continue
                peer_cov = g.loc[ipool, mname].notna().mean() if ipool.any() else 0.0
                if peer_cov < ind_cov:
                    if peer_cov > 0:
                        ledger.gap("*", mname, f"{pg}: hanya {peer_cov:.0%} peer pool punya data (< "
                                   f"{ind_cov:.0%}); percentile tidak dihitung")
                    continue
                pct = pct_rank(g[mname].astype(float), ipool, s["direction"] == "higher")
                if peer_cov < full_cov:
                    ledger.gap("*", mname, f"{pg}: hanya {peer_cov:.0%} peer pool punya data (< {full_cov:.0%}); "
                               f"percentile dihitung sebagai INDIKATIF")
                    indicative.loc[idx] |= pct.notna()
                df.loc[idx, f"{mname}_pct"] = pct.round(1)
                df.loc[idx, f"{mname}_q"] = pct.map(quartile)
                w = s.get("weight", 0)
                num += pct.fillna(0) * w
                wsum += pct.notna() * w
            cov = wsum / wtot if wtot else wsum * 0
            avg = num / wsum.replace(0, np.nan)
            df.loc[idx, pillar] = np.where(cov >= na_cfg["pillar_min_weight_coverage"], 101 - avg, np.nan)
        weights = cfg["pillar_weights"][cat]
        tot_w = sum(weights.values())
        num = sum(df.loc[idx, p].fillna(0) * w for p, w in weights.items())
        wsum = sum(df.loc[idx, p].notna() * w for p, w in weights.items())
        df.loc[idx, "total_coverage"] = (wsum / tot_w).round(3)
        total = (num / wsum.replace(0, np.nan)).where(wsum / tot_w >= na_cfg["total_min_weight_coverage"])
        df.loc[idx, "total_score"] = total.round(1)
        tp = pct_rank(total, ipool, True)
        df.loc[idx, "total_pct"] = tp.round(1)
        df.loc[idx, "total_q"] = tp.map(quartile)

        # bintang
        elig = ipool & total.notna() & (df.loc[idx, "_track_months"] >= st["min_track_record_months"])
        pool_scores = total[elig]
        n = len(pool_scores)
        if n:
            ranks = pool_scores.rank(ascending=False, method="min")
            for i in pool_scores.index:
                df.loc[i, "stars"] = stars_for((ranks[i] - 0.5) / n, st["distribution"])
        for i in idx:
            tm = df.loc[i, "_track_months"]
            if pd.isna(tm) or tm < st["min_track_record_months"]:
                status = st["unrated_label"] + " (track record < 3 tahun)"
            elif pd.isna(df.loc[i, "total_score"]):
                status = "Tidak dirating (data tidak cukup)"
            elif not ipool[i]:
                status = "Indikatif (di luar peer pool)"
                if n:
                    better = (pool_scores > total[i]).sum()
                    eq = (pool_scores == total[i]).sum()
                    df.loc[i, "stars"] = stars_for((better + eq / 2 + 0.5) / (n + 1), st["distribution"])
            else:
                status = "Dirating"
            if status != "Tidak dirating (data tidak cukup)" and indicative[i] and not status.startswith(st["unrated_label"]):
                status += " (indikatif – cakupan data peer < 50%)"
            if not status.startswith(("Dirating", "Indikatif")):
                df.loc[i, "stars"] = np.nan
            df.loc[i, "rating_status"] = status
            if df.loc[i, "small_peer_group"] == "Y" and status.startswith(("Dirating", "Indikatif")):
                df.loc[i, "rating_status"] = status + " – " + cfg["peer_groups"]["small_group_label"]

    # gaps per metrik (hanya produk OCBC + peer pool)
    for fid, why in reasons.items():
        for mname, reason in why.items():
            ledger.gap(fid, mname, reason)

    df["indicative_peer_coverage"] = np.where(indicative, "Y", "N")
    df["as_of_date"] = D.end.date().isoformat()
    df = df.rename(columns={"_track_months": "track_record_months", "_aum_change_6m": "aum_change_6m"})
    id_cols = ["fund_name", "mi", "peer_group", "category", "currency", "ocbc_distributed", "syariah",
               "index_flag", "etf_flag", "below_aum_threshold", "in_peer_pool", "share_class_role",
               "small_peer_group", "peer_pool_size", "launch_date", "track_record_months", "as_of_date"]
    head = ["rating_status", "indicative_peer_coverage", "stars", "total_score", "total_coverage", "total_pct",
            "total_q"] + pillars
    metric_cols = []
    for mname in all_metrics:
        metric_cols += [mname, f"{mname}_pct", f"{mname}_q"]
    cols = id_cols + head + metric_cols + ["aum_change_6m", "verify", "verify_note"]
    out = df[cols].reset_index()
    for c in pillars:
        out[c] = out[c].round(1)
    od = out_dir(args.period)
    out.to_csv(od / "scores.csv", index=False)

    # gabungkan sources & data gaps semua tahap
    cs = read_csv_if(clean_dir(args.period) / "clean_sources.csv")
    srcs = pd.concat([x for x in [cs, pd.DataFrame(ledger.sources)] if x is not None and len(x)])
    srcs.drop_duplicates(["fund_id", "field"], keep="last").to_csv(od / "sources.csv", index=False)
    gaps = [read_csv_if(raw_dir(args.period) / "raw_data_gaps.csv"),
            read_csv_if(raw_dir(args.period) / "fetch_data_gaps.csv"),
            read_csv_if(raw_dir(args.period) / "crosscheck_gaps.csv"),
            read_csv_if(clean_dir(args.period) / "clean_data_gaps.csv"), pd.DataFrame(ledger.gaps)]
    g = pd.concat([x.assign(stage=s) for x, s in zip(gaps, ["collect", "fetch_mi_nav", "clean", "score"])
                   if x is not None and len(x)])
    g.to_csv(od / "data_gaps.csv", index=False)
    print(f"scores.csv: {len(out)} baris | dirating: {(out['rating_status'].str.startswith('Dirating')).sum()} "
          f"| gaps: {len(g)}")
    print(out["rating_status"].value_counts().to_string())


if __name__ == "__main__":
    main()
