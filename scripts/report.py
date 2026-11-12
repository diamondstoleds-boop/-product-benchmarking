#!/usr/bin/env python3
"""Tahap 4 — report: susun reports/<period>.md dari data/<period>/scores.csv.

    python scripts/report.py --period 2026-10
"""
import argparse
import json
from datetime import date

import numpy as np
import pandas as pd

from common import ROOT, load_cfg, out_dir, raw_dir, read_csv_if, shift_period

BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September",
         "Oktober", "November", "Desember"]
QMARK = {1: "🟩", 2: "🟨", 3: "🟧", 4: "🟥"}
PILLAR_LABEL = {"A_kinerja": "A Kinerja", "B_risiko": "B Risiko", "C_risk_adjusted": "C Risk-adj",
                "D_konsistensi": "D Konsistensi", "E_aum_flow": "E AUM/flow", "F_biaya": "F Biaya",
                "G_kualitas_mi": "G MI", "H_khusus": "H Khusus"}
METRIC_ABBR = {
    "ret_1y": "R1Y", "ret_3y_ann": "R3Y", "ret_5y_ann": "R5Y", "excess_ret_3y_ann": "XS3Y",
    "vol_3y": "Vol", "max_drawdown_3y": "MDD", "downside_dev_3y": "DD", "sharpe_3y": "Shp",
    "sortino_3y": "Srt", "pct_rolling12m_top_half": "Roll", "quartile_stability_12m": "QStab",
    "aum_latest": "AUM", "aum_growth_1y": "AUMg", "net_flow_1y_pct": "Flow", "unit_trend_1y": "Unit",
    "mgmt_fee": "MFee", "subscription_fee": "SFee", "redemption_fee": "RFee", "total_expense": "TER",
    "mi_total_aum": "MIaum", "fund_age_years": "Umur", "mi_products_in_category": "MIn",
    "net_yield": "Yld", "negative_months_3y": "Neg", "top5_placement_conc": "Top5",
    "portfolio_ytm": "YTM", "avg_credit_rating": "Rtg", "allocation_consistency": "AlCons",
    "beta": "Beta", "top10_concentration": "Top10",
}
TOP_N = 10


def q(v):
    return QMARK.get(int(v), "⬜") if pd.notna(v) else "⬜"


def stars(v):
    return "★" * int(v) if pd.notna(v) else "–"


def stars_cell(r):
    """Bintang + penanda bila rating indikatif (cakupan data peer < ambang penuh)."""
    return stars(r["stars"]) + (" ⁱ" if pd.notna(r["stars"]) and r.get("indicative_peer_coverage") == "Y" else "")


def short_mi(mi):
    return str(mi).replace(", PT", "").replace("PT ", "").strip()


def fmt_aum(v, ccy):
    if pd.isna(v):
        return "NA"
    return f"Rp {v / 1e9:,.0f} M" if ccy == "IDR" else f"USD {v / 1e6:,.1f} jt"


def fmt(v, nd=1):
    return "NA" if pd.isna(v) else f"{v:.{nd}f}"


def name_cell(r):
    flags = "".join(t for t, c in (("S", "syariah"), ("I", "index_flag"), ("E", "etf_flag")) if r[c] == "Y")
    nm = r["fund_name"]
    if r["ocbc_distributed"] != "N":
        nm = f"🔷 **{nm}**" + ("¹" if r["ocbc_distributed"] == "KANDIDAT" else "")
    return nm + (f" `{flags}`" if flags else "")


def load_prev(period, k):
    p = out_dir(shift_period(period, -k)) / "scores.csv"
    return pd.read_csv(p, keep_default_na=True, dtype={"fund_id": str}) if p.exists() else None


def peer_group_section(g, cfg, metrics_order):
    pg = g["peer_group"].iloc[0]
    pool_n = int(g["peer_pool_size"].iloc[0])
    oc = g[g["ocbc_distributed"] != "N"]
    lines = [f"### {pg}", ""]
    meta = f"Peer pool: **{pool_n}** produk · Produk OCBC: **{len(oc)}**"
    if g["small_peer_group"].iloc[0] == "Y":
        meta += f" · ⚠️ *{cfg['peer_groups']['small_group_label']}*"
    lines += [meta, ""]
    has_total = g["total_score"].notna().any()
    g = g.sort_values(["total_score", "aum_latest"], ascending=[False, False], na_position="last")
    pool = g[g["in_peer_pool"] == "Y"]
    show = pd.concat([pool.head(TOP_N), oc]).drop_duplicates("fund_id")
    show = show.loc[[i for i in g.index if i in show.index]]
    if not has_total:
        lines += ["*Skor total belum dapat dihitung (cakupan data < ambang); urutan berdasarkan AUM.*", ""]
    rank_map = {fid: i + 1 for i, fid in enumerate(pool["fund_id"])} if has_total else {}
    pcols = list(cfg["pillars"])
    hdr = ["#", "Produk", "MI", "AUM", "Skor", "★", "Q", "Status"] + [PILLAR_LABEL.get(p, p).split()[0] for p in pcols]
    lines.append("| " + " | ".join(hdr) + " |")
    lines.append("|" + "---|" * len(hdr))
    for _, r in show.iterrows():
        cells = [str(rank_map.get(r["fund_id"], "–")), name_cell(r), short_mi(r["mi"]),
                 fmt_aum(r["aum_latest"], r["currency"]), fmt(r["total_score"]), stars_cell(r),
                 f"Q{int(r['total_q'])}" if pd.notna(r["total_q"]) else "–", r["rating_status"]]
        cells += [fmt(r[p], 0) for p in pcols]
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    # heatmap metrik
    mcols = [m for m in metrics_order if f"{m}_q" in g and g[f"{m}_q"].notna().any()]
    lines += ["**Quartile heatmap** (🟩 Q1 terbaik · 🟨 Q2 · 🟧 Q3 · 🟥 Q4 · ⬜ NA)", ""]
    if not mcols:
        lines += ["*Belum ada metrik dengan data di peer group ini.*", ""]
        return lines
    lines.append("| Produk | " + " | ".join(METRIC_ABBR.get(m, m) for m in mcols) + " |")
    lines.append("|---|" + "---|" * len(mcols))
    for _, r in show.iterrows():
        lines.append("| " + name_cell(r) + " | " + " | ".join(q(r[f"{m}_q"]) for m in mcols) + " |")
    lines.append("")
    return lines


def compute_watchlist(P, cfg, oc, prev1, prev2):
    """Pemicu watchlist produk OCBC (aturan di scoring.yaml) -> list (row, alasan, detail)."""
    wl = []
    wl_cfg = cfg["watchlist"]
    can_q4 = prev1 is not None and prev2 is not None
    can_star = prev1 is not None
    for _, r in oc.iterrows():
        fid = r["fund_id"]
        if can_q4:
            qs = [r["total_q"]] + [p.set_index("fund_id")["total_q"].get(fid, np.nan) for p in (prev1, prev2)]
            if all(pd.notna(x) and int(x) == 4 for x in qs):
                wl.append((r, "Q4 skor total 3 bulan berturut-turut", ""))
        if can_star:
            ps = prev1.set_index("fund_id")["stars"].get(fid, np.nan)
            if pd.notna(ps) and pd.notna(r["stars"]) and ps - r["stars"] >= wl_cfg["star_drop_min"]:
                wl.append((r, f"Turun {int(ps - r['stars'])} bintang", f"{stars(ps)} → {stars(r['stars'])}"))
        if pd.notna(r["aum_change_6m"]) and r["aum_change_6m"] < -wl_cfg["aum_drop_pct_6m"] / 100:
            wl.append((r, "AUM turun > 25% dalam 6 bulan", f"{r['aum_change_6m']:.1%}"))
    fs = read_csv_if(raw_dir(P) / "factsheet.csv", dtype=str)
    if fs is not None:
        ev = fs[fs["field"].str.startswith("event_") & fs["value"].str.upper().str.startswith("Y")]
        for _, e in ev.iterrows():
            r = oc[oc["fund_id"] == e["fund_id"]]
            if len(r):
                wl.append((r.iloc[0], {"event_mi_change": "Perubahan MI", "event_fee_change": "Perubahan fee",
                                       "event_policy_change": "Perubahan kebijakan"}.get(e["field"], e["field"]),
                           f"{e['value']} ([sumber]({e['source_url']}), {e['as_of_date']})"))
    return wl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    args = ap.parse_args()
    P, cfg = args.period, load_cfg()
    s = pd.read_csv(out_dir(P) / "scores.csv", dtype={"fund_id": str})
    gaps = read_csv_if(out_dir(P) / "data_gaps.csv", dtype=str)
    gaps = gaps if gaps is not None else pd.DataFrame(columns=["fund_id", "field", "reason", "stage"])
    status = json.loads((raw_dir(P) / "collect_status.json").read_text()) \
        if (raw_dir(P) / "collect_status.json").exists() else {}
    prev1, prev2 = load_prev(P, 1), load_prev(P, 2)
    y, mth = map(int, P.split("-"))
    as_of = s["as_of_date"].iloc[0]
    oc = s[s["ocbc_distributed"] != "N"]
    rated = s[s["rating_status"].str.startswith("Dirating")]
    oc_rated = oc[oc["stars"].notna()]
    unverified = (oc["ocbc_distributed"] == "KANDIDAT").sum()

    metrics_order = []
    for cat in cfg["peer_groups"]["categories"]:
        for pillar, ms in cfg["pillars"].items():
            ms = ms[cat] if pillar == "H_khusus" else ms
            for m, spec in ms.items():
                if spec["direction"] != "info" and m not in metrics_order:
                    metrics_order.append(m)

    # ---------------- watchlist
    wl = compute_watchlist(P, cfg, oc, prev1, prev2)
    can_q4 = prev1 is not None and prev2 is not None
    can_star = prev1 is not None
    wl_cfg = cfg["watchlist"]
    fs = read_csv_if(raw_dir(P) / "factsheet.csv", dtype=str)
    aum6_ok = oc["aum_change_6m"].notna().sum()

    # ---------------- gap panel
    order = [f"{c}-{k}" for c in cfg["peer_groups"]["categories"] for k in cfg["peer_groups"]["currencies"]]
    gap_rows = []
    for pg in order:
        g = s[s["peer_group"] == pg]
        o = g[g["ocbc_distributed"] != "N"]
        if not len(o):
            st = "Tidak ada produk OCBC"
        elif (o["total_q"] == 1).any():
            st = "✅ Ada produk OCBC di Q1"
        elif o["total_q"].notna().any():
            st = "❌ Produk OCBC ada, tidak ada di Q1"
        else:
            st = "⏳ Belum dapat dinilai (skor total NA)"
        cand = g[(g["ocbc_distributed"] == "N") & (g["total_q"] == 1) & (g["in_peer_pool"] == "Y")]
        cand = cand.sort_values("total_score", ascending=False).head(3)
        gap_rows.append((pg, len(o), st, ", ".join(f"{n} ({short_mi(m)})" for n, m in zip(cand["fund_name"], cand["mi"])) or "–"))
    gaps_q1 = [r for r in gap_rows if not r[2].startswith("✅")]

    # ---------------- ringkasan eksekutif
    nav_funds = status.get("nav_funds", 0)
    op = read_csv_if(ROOT / "config/ocbc_products.csv", dtype=str)
    if op is not None:
        missing = op[op["match_status"] == "TIDAK_DITEMUKAN"]["nama_ocbc"].tolist()
        oc_src = (f"sesuai daftar resmi OCBC ({op['as_of_date'].iloc[0]}, {len(op)} produk)"
                  + (f"; tidak ditemukan di data pasar: {', '.join(missing)}" if missing else ""))
    else:
        oc_src = "daftar resmi belum diimpor"
    exec_pts = [
        f"**Cakupan:** {len(s)} produk dalam {s['peer_group'].nunique()} peer group "
        f"({int((s['in_peer_pool'] == 'Y').sum())} di peer pool); {len(oc)} produk OCBC {oc_src}"
        + (f"; {unverified} produk masih KANDIDAT (belum terverifikasi)" if unverified else "") + ".",
    ]
    if len(oc_rated):
        dist = oc_rated["stars"].value_counts().sort_index(ascending=False)
        n_ind = int((oc_rated.get("indicative_peer_coverage", pd.Series(dtype=str)) == "Y").sum())
        exec_pts.append("**Rating produk OCBC:** " + ", ".join(f"{int(k)}★ = {v}" for k, v in dist.items())
                        + f" (dari {len(oc)} produk; sisanya belum/tidak dirating)."
                        + (f" **{n_ind} di antaranya INDIKATIF** (ⁱ) — cakupan data NAB peer < 50%, ranking hanya "
                           f"terhadap peer yang datanya tersedia." if n_ind else ""))
    else:
        exec_pts.append(f"**Rating:** belum ada produk yang dapat dirating bulan ini — skor total butuh cakupan "
                        f"data ≥ {cfg['na_policy']['total_min_weight_coverage']:.0%} bobot pilar, sedangkan NAB "
                        f"historis baru tersedia untuk {nav_funds} produk.")
    q1 = oc[oc["total_q"] == 1]
    if len(q1):
        exec_pts.append(f"**Kekuatan:** {len(q1)} produk OCBC di Q1 skor total peer group-nya, mis. "
                        + ", ".join(q1.sort_values("total_score", ascending=False)["fund_name"].head(3)) + ".")
    else:
        read = [PILLAR_LABEL.get(k, k) for k in cfg["pillars"] if k in oc and oc[k].notna().any()]
        exec_pts.append(f"**Pilar yang sudah terbaca:** {', '.join(read) or 'belum ada'} (dari snapshot Pasardana); "
                        f"pilar kinerja/risiko/konsistensi menunggu NAB historis.")
    exec_pts.append(f"**Watchlist:** {len(wl)} pemicu pada produk OCBC"
                    + ("" if can_q4 else " (aturan Q4 3 bulan & turun bintang belum bisa dievaluasi: riwayat skor < 3 bulan)")
                    + ".")
    exec_pts.append(f"**Gap rak produk:** {len(gaps_q1)} dari {len(order)} peer group belum punya produk OCBC di Q1 "
                    f"(termasuk yang belum dapat dinilai); tanpa produk OCBC sama sekali: "
                    + (", ".join(r[0] for r in gap_rows if r[1] == 0) or "tidak ada") + ".")

    L = [f"# Product Benchmarking Reksa Dana — {BULAN[mth - 1]} {y}", "",
         f"Posisi data: **{as_of}** · Dibuat: {date.today().isoformat()} · Tim WMA OCBC Indonesia", "",
         "> **Internal use only — bukan rekomendasi investasi kepada nasabah.**", ""]
    if unverified:
        L += [f"> ¹ {unverified} produk bertanda 🔷¹ masih **KANDIDAT**: status distribusi OCBC belum "
              "diverifikasi (lihat `config/ocbc_candidates.csv`).", ""]
    L += ["## 1. Ringkasan eksekutif", ""] + [f"{i}. {p}" for i, p in enumerate(exec_pts, 1)] + [""]

    L += ["## 2. Ranking & quartile heatmap per peer group", "",
          f"Tabel menampilkan {TOP_N} teratas peer pool + semua produk OCBC. Flag: `S` syariah, `I` index fund, "
          "`E` ETF. Kolom huruf = skor pilar (0–100, makin tinggi makin baik). "
          "Singkatan metrik: " + ", ".join(f"{v}={k}" for k, v in METRIC_ABBR.items() if k in metrics_order) + ".", ""]
    for pg in order:
        g = s[s["peer_group"] == pg]
        if len(g):
            L += peer_group_section(g, cfg, metrics_order)

    L += ["## 3. Perubahan dari bulan lalu", ""]
    if prev1 is None:
        L += [f"Belum ada data pembanding ({shift_period(P, -1)}): ini periode pertama pipeline.", ""]
    else:
        p1 = prev1.set_index("fund_id")
        ch = []
        for _, r in oc.iterrows():
            if r["fund_id"] not in p1.index:
                continue
            o = p1.loc[r["fund_id"]]
            ds = (r["stars"] - o["stars"]) if pd.notna(r["stars"]) and pd.notna(o["stars"]) else np.nan
            dq = (o["total_q"] - r["total_q"]) if pd.notna(r["total_q"]) and pd.notna(o["total_q"]) else np.nan
            if (pd.notna(ds) and ds != 0) or (pd.notna(dq) and dq != 0):
                ch.append(f"| {name_cell(r)} | {r['peer_group']} | {stars(o['stars'])} → {stars(r['stars'])} | "
                          f"Q{int(o['total_q'])} → Q{int(r['total_q'])} |" if pd.notna(dq) else
                          f"| {name_cell(r)} | {r['peer_group']} | {stars(o['stars'])} → {stars(r['stars'])} | – |")
        if ch:
            L += ["| Produk | Peer group | Bintang | Quartile total |", "|---|---|---|---|"] + ch + [""]
        else:
            L += ["Tidak ada perubahan bintang/quartile pada produk OCBC.", ""]

    L += ["## 4. Watchlist (produk OCBC)", "",
          f"Pemicu: Q4 skor total {wl_cfg['q4_consecutive_months']} bulan berturut-turut · turun ≥ "
          f"{wl_cfg['star_drop_min']} bintang · AUM turun > {wl_cfg['aum_drop_pct_6m']}% dalam 6 bulan · "
          "perubahan MI/fee/kebijakan.", ""]
    notes = []
    if not can_q4:
        notes.append("aturan Q4 3 bulan belum dapat dievaluasi (riwayat skor < 3 bulan)")
    if not can_star:
        notes.append("aturan turun bintang belum dapat dievaluasi (tidak ada skor bulan lalu)")
    if aum6_ok == 0:
        notes.append("aturan AUM 6 bulan belum dapat dievaluasi (riwayat AUM 6 bulan lalu tidak tersedia)")
    if fs is None:
        notes.append("event perubahan MI/fee/kebijakan belum diisi (factsheet.csv kosong)")
    if wl:
        L += ["| Produk | Peer group | Pemicu | Detail |", "|---|---|---|---|"]
        L += [f"| {name_cell(r)} | {r['peer_group']} | {t} | {d} |" for r, t, d in wl] + [""]
    else:
        L += ["Tidak ada produk OCBC yang memicu watchlist pada data yang tersedia.", ""]
    if notes:
        L += ["*Catatan: " + "; ".join(notes) + ".*", ""]

    L += ["## 5. Gap panel — peer group tanpa produk OCBC di Q1", "",
          "| Peer group | Produk OCBC | Status | Peer Q1 teratas (non-OCBC) |", "|---|---|---|---|"]
    L += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in gap_rows] + [""]

    L += ["## 6. Data gaps", ""]
    glob = gaps[gaps["fund_id"] == "*"].drop_duplicates(["field", "reason"])
    if len(glob):
        L += ["**Gap tingkat pipeline:**", ""] + [f"- `{r['field']}` — {r['reason']}" for _, r in glob.iterrows()] + [""]
    cov = []
    pool = s[s["in_peer_pool"] == "Y"]
    for m in metrics_order:
        if m in s:
            cov.append((METRIC_ABBR.get(m, m), m, oc[m].notna().mean() if len(oc) else np.nan, pool[m].notna().mean()))
    L += ["**Cakupan data per metrik** (porsi produk dengan nilai):", "",
          "| Metrik | Kode | OCBC | Peer pool |", "|---|---|---|---|"]
    L += [f"| {a} | `{b}` | {c:.0%} | {d:.0%} |" for a, b, c, d in cov] + [""]
    top_reasons = gaps[gaps["fund_id"] != "*"]["reason"].value_counts().head(10)
    if len(top_reasons):
        L += ["**Alasan NA terbanyak:**", ""] + [f"- {k}: {v:,} sel" for k, v in top_reasons.items()] + [""]
    nver = int((s["verify"] == "Y").sum())
    L += [f"Baris yang perlu verifikasi manual di `config/funds.csv`: **{nver}** (status OCBC, kategori efek luar "
          "negeri, tanggal AUM). Detail lengkap: `data/" + P + "/data_gaps.csv`.", ""]

    L += ["## 7. Usulan metodologi", "",
          "- **Sumber NAB historis berlisensi** (langganan data Pasardana/Infovesta/Bareksa atau unduhan resmi MI) "
          "diperlukan agar pilar kinerja, risiko, risk-adjusted, dan konsistensi dapat dihitung.",
          "- **Risk-free:** host resmi SPN (djppr.kemenkeu.go.id / bi.go.id) dan US T-bill (home.treasury.gov) "
          "perlu ditambahkan ke allowlist, atau tetapkan sumber alternatif yang disetujui.",
          "- **Fee:** sementara memakai fee maksimum prospektus (Pasardana); ganti dengan fee aktual fact sheet MI.",
          "- **AUM MI** saat ini hanya menjumlahkan produk IDR; tambahkan kurs USD/IDR resmi (mis. JISDOR) untuk total penuh.",
          "- **Konsistensi rolling** memakai peer pool saat ini (ada survivorship bias); pertimbangkan menyimpan "
          "universe tiap bulan agar ranking historis memakai peer yang hidup pada bulan itu.",
          "- **Peer group USD kecil** (mis. Campuran-USD): pertimbangkan menggabungkan Campuran-USD dengan "
          "Pendapatan Tetap-USD sebagai referensi tambahan, atau tetap indikatif.",
          "- **Riwayat AUM bulanan**: arsipkan snapshot setiap akhir bulan (`collect.py --fetch-snapshot`) agar "
          "pertumbuhan AUM, net flow, dan tren unit bisa dihitung mulai 12 bulan ke depan, atau isi riwayat dari fact sheet.",
          ""]
    L += ["---", "", f"*{cfg['report']['disclaimer']}* Seluruh angka bersumber dari `data/{P}/sources.csv` "
          "(source_url & as_of_date); data yang tidak tersedia ditulis NA dan dicatat di data gaps.", ""]
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / "reports" / f"{P}.md").write_text("\n".join(L))
    print(f"reports/{P}.md ditulis ({len(L)} baris)")


if __name__ == "__main__":
    main()
