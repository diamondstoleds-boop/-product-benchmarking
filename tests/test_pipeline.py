"""Uji end-to-end pipeline dengan data SINTETIS di folder sementara.

Data sintetis hanya untuk menguji logika perhitungan; tidak pernah ditulis ke data/ atau reports/.

    python -m unittest discover -s tests -v
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
PERIOD = "2030-12"
URL_PD = "https://pasardana.id/test"
URL_MI = "https://www.manulifeim.co.id/test-factsheet.pdf"


def run(step, root):
    env = {**os.environ, "BENCH_ROOT": str(root)}
    r = subprocess.run([sys.executable, str(REPO / "scripts" / step), "--period", PERIOD],
                       env=env, capture_output=True, text=True)
    if r.returncode:
        raise AssertionError(f"{step} gagal:\n{r.stdout}\n{r.stderr}")
    return r.stdout


def fund(i, name, typ=1, ccy=0, aum=200e9, ipo="2020-01-15", sharia=False, mi=None):
    return {"Id": i, "Name": name, "InvestmentManagerName": mi or f"MI {i % 3}, PT", "Type": typ, "Currency": ccy,
            "Sharia": sharia, "Index": False, "ExchangeTradedFund": False, "AssetUnderManagement": aum,
            "TotalUnit": aum / 1000, "NetAssetValue": 1000.0, "AumPublishedDate": "2030-12-30T00:00:00",
            "InvestmentManagerFee": "Maks 2.00%", "IpoDate": ipo + "T00:00:00", "IsinCode": f"ID{i}",
            "CustodianBankName": "Bank X"}


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        root = cls.tmp
        (root / "config").mkdir()
        shutil.copy(REPO / "config/scoring.yaml", root / "config/scoring.yaml")
        raw = root / "data/raw" / PERIOD
        (raw / "nav").mkdir(parents=True)

        funds = [fund(i, f"Saham Test {i}") for i in range(1, 13)]
        funds.append(fund(13, "Saham Muda", ipo="2029-06-01"))                 # track record < 3 tahun
        funds.append(fund(14, "Saham Kelas Kelas A", aum=30e9, mi="MI K, PT"))                 # kelas utama (retail)
        funds.append(fund(15, "Saham Kelas Kelas I", aum=40e9, mi="MI K, PT"))                 # kelas non-utama
        funds += [fund(20 + i, f"USD Equity {i}", typ=1, ccy=1, aum=10e6) for i in range(3)]
        funds.append(fund(30, "Kecil Sekali", aum=1e9))                         # di bawah ambang
        funds.append(fund(31, "Terproteksi X", typ=4))
        (raw / "pasardana_fundsearch_getall.json").write_text(json.dumps(funds))
        (root / "config/ocbc_candidates.csv").write_text(
            "pasardana_name,status,note\nSaham Test 3,Y,\nSaham Test 12,KANDIDAT,\nUSD Equity 0,Y,\n")

        rng = np.random.default_rng(7)
        months = pd.period_range(end=PERIOD, periods=80, freq="M")
        rows, cls.navs = [], {}
        for f in funds:
            if f["Type"] != 1:
                continue
            mu, sd = 0.002 * (f["Id"] % 7), 0.01 + 0.004 * (f["Id"] % 5)
            r = rng.normal(mu, sd, len(months))
            nav = 1000 * np.cumprod(1 + r)
            start = 0 if f["Id"] != 13 else 62
            for mo, v in zip(months[start:], nav[start:]):
                rows.append((f"PD{f['Id']}", str(mo.to_timestamp(how="end").date()), round(v, 6), URL_PD))
            cls.navs[f"PD{f['Id']}"] = pd.Series(nav, index=[str(m) for m in months])
        pd.DataFrame(rows, columns=["fund_id", "date", "nav", "source_url"]).to_csv(raw / "nav/nav.csv", index=False)

        mk = []
        ihsg = 7000 * np.cumprod(1 + rng.normal(0.005, 0.03, len(months)))
        msci = 500 * np.cumprod(1 + rng.normal(0.004, 0.03, len(months)))
        for k, mo in enumerate(months):
            d = str(mo.to_timestamp(how="end").date())
            mk += [("RF_IDR", d, 5.0, URL_PD), ("RF_USD", d, 4.0, URL_PD), ("IHSG", d, ihsg[k], URL_PD),
                   ("MSCI_TEST", d, msci[k], URL_PD)]
        pd.DataFrame(mk, columns=["series", "date", "value", "source_url"]).to_csv(raw / "market.csv", index=False)
        fs = [("PD3", "mgmt_fee", "1.5", URL_MI, "2030-12-31"),
              ("PD3", "event_fee_change", "Y: fee turun dari 2% ke 1.5%", URL_MI, "2030-12-31"),
              ("PD20", "benchmark_series", "MSCI_TEST", URL_MI, "2030-12-31"),
              ("PD99", "mgmt_fee", "1.0", URL_MI, "2030-12-31"),                   # fund_id tak dikenal
              ("PD4", "mgmt_fee", "1.0", "https://contoh-tidak-jelas.com/x", "2030-12-31"),  # domain ditolak
              ("PD5", "mgmt_fee", "1.25", "upload:FFS PD5 Des.pdf", "2030-12-31"),   # file unggahan dashboard
              ("PD6", "mgmt_fee", "1.0", "upload:tidak-ada.pdf", "2030-12-31")]      # file unggahan tak ada -> ditolak
        (raw / "factsheet_uploads").mkdir()
        (raw / "factsheet_uploads" / "FFS PD5 Des.pdf").write_bytes(b"%PDF-1.4 test")
        pd.DataFrame(fs, columns=["fund_id", "field", "value", "source_url", "as_of_date"]).to_csv(
            raw / "factsheet.csv", index=False)

        for step in ("build_universe.py", "collect.py", "clean.py", "score.py", "report.py", "dashboard.py"):
            run(step, root)
        cls.s = pd.read_csv(root / "data" / PERIOD / "scores.csv", dtype={"fund_id": str}).set_index("fund_id")
        cls.report = (root / "reports" / f"{PERIOD}.md").read_text()
        cls.dashboard = (root / "reports" / f"{PERIOD}.html").read_text()
        cls.sources = pd.read_csv(root / "data" / PERIOD / "sources.csv")
        cls.gaps = pd.read_csv(root / "data" / PERIOD / "data_gaps.csv")
        cls.fields = pd.read_csv(root / "data" / PERIOD / "clean" / "fields.csv", dtype={"fund_id": str})
        cls.funds = pd.read_csv(root / "config/funds.csv", dtype=str)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_universe_rules(self):
        ids = set(self.funds["fund_id"])
        self.assertIn("PD14", ids)            # kelas A = kelas utama
        self.assertNotIn("PD15", ids)         # kelas I dikeluarkan dari peer
        self.assertNotIn("PD30", ids)         # di bawah ambang
        self.assertNotIn("PD31", ids)         # terproteksi
        # ambang memakai AUM total kelas: 30 M + 40 M = 70 M >= 50 M
        self.assertEqual(self.funds.set_index("fund_id").loc["PD14", "below_aum_threshold"], "N")

    def test_returns_and_sharpe_match_manual(self):
        nav = self.navs["PD5"]
        r = (nav / nav.shift(1) - 1).iloc[-36:]
        ret3 = (nav.iloc[-1] / nav.iloc[-37]) ** (1 / 3) - 1
        vol = r.std(ddof=1) * math.sqrt(12)
        rf_m = (1.05) ** (1 / 12) - 1
        rf_ann = (1 + rf_m) ** 12 - 1
        row = self.s.loc["PD5"]
        self.assertAlmostEqual(row["ret_3y_ann"], ret3, places=6)
        self.assertAlmostEqual(row["vol_3y"], vol, places=6)
        self.assertAlmostEqual(row["sharpe_3y"], (ret3 - rf_ann) / vol, places=6)
        dd = math.sqrt(np.mean(np.minimum(r.values - rf_m, 0) ** 2)) * math.sqrt(12)
        self.assertAlmostEqual(row["sortino_3y"], (ret3 - rf_ann) / dd, places=6)

    def test_direction_lower_is_better(self):
        g = self.s[(self.s["peer_group"] == "Saham-IDR") & (self.s["in_peer_pool"] == "Y")]
        best = g["vol_3y"].idxmin()
        self.assertEqual(g.loc[best, "vol_3y_pct"], 1.0)
        self.assertEqual(g.loc[best, "vol_3y_q"], 1)
        self.assertEqual(g.loc[g["ret_3y_ann"].idxmax(), "ret_3y_ann_pct"], 1.0)

    def test_indicative_peer_coverage(self):
        # cakupan penuh -> rating biasa (tanpa label indikatif)
        self.assertEqual(set(self.s["indicative_peer_coverage"]), {"N"})
        # cakupan di bawah ambang penuh (ambang dinaikkan ke 101%) -> metrik tetap diranking, status INDIKATIF
        alt = Path(tempfile.mkdtemp())
        try:
            shutil.copytree(self.tmp, alt, dirs_exist_ok=True)
            y = (alt / "config/scoring.yaml").read_text()
            y = y.replace("min_peer_metric_coverage: 0.50", "min_peer_metric_coverage: 1.01", 1)
            (alt / "config/scoring.yaml").write_text(y)
            run("score.py", alt)
            s2 = pd.read_csv(alt / "data" / PERIOD / "scores.csv", dtype={"fund_id": str}).set_index("fund_id")
            rated = s2[s2["stars"].notna()]
            self.assertGreater(len(rated), 0)
            self.assertTrue(rated["rating_status"].str.contains("indikatif").all())
            self.assertEqual(set(rated["indicative_peer_coverage"]), {"Y"})
            self.assertTrue((s2["stars"].fillna(0) == self.s["stars"].fillna(0)).all())   # ranking sama, hanya label
        finally:
            shutil.rmtree(alt, ignore_errors=True)

    def test_star_distribution(self):
        g = self.s[(self.s["peer_group"] == "Saham-IDR") & (self.s["rating_status"] == "Dirating")]
        counts = g["stars"].value_counts().to_dict()
        n = len(g)
        self.assertEqual(n, 13)  # 12 + kelas A (Saham Muda tidak dirating)
        exp = {}
        for i in range(1, n + 1):
            p, cum = (i - 0.5) / n, 0
            for st, pc in ((5, 10), (4, 22.5), (3, 35), (2, 22.5), (1, 10)):
                cum += pc / 100
                if p <= cum + 1e-12:
                    exp[st] = exp.get(st, 0) + 1
                    break
        self.assertEqual(counts, exp)
        # skor lebih tinggi tidak boleh punya bintang lebih rendah
        g = g.sort_values("total_score", ascending=False)
        self.assertTrue((g["stars"].diff().dropna() <= 0).all())

    def test_unrated_young_fund(self):
        row = self.s.loc["PD13"]
        self.assertTrue(row["rating_status"].startswith("Belum dirating"))
        self.assertTrue(pd.isna(row["stars"]))

    def test_small_peer_group_label(self):
        row = self.s.loc["PD20"]
        self.assertEqual(row["small_peer_group"], "Y")
        self.assertIn("Peer group kecil", row["rating_status"])
        self.assertFalse(pd.isna(row["beta"]))  # beta vs benchmark_series MSCI_TEST

    def test_factsheet_priority_and_rejection(self):
        fee = self.fields[self.fields["field"] == "mgmt_fee"].set_index("fund_id")["value"].astype(float)
        self.assertEqual(fee["PD3"], 1.5)    # fact sheet MI mengalahkan Pasardana
        self.assertEqual(fee["PD4"], 2.0)    # domain tak jelas ditolak -> Pasardana
        self.assertEqual(fee["PD5"], 1.25)   # fact sheet unggahan (upload:<nama file>) diterima & diprioritaskan
        self.assertEqual(fee["PD6"], 2.0)    # rujukan unggahan tanpa file -> ditolak
        self.assertTrue((self.gaps["reason"].str.contains("di luar allowlist")).any())

    def test_every_number_has_source(self):
        metric_cols = [c[:-2] for c in self.s.columns if c.endswith("_q") and c != "total_q"]
        src = set(zip(self.sources["fund_id"], self.sources["field"]))
        for fid, row in self.s.iterrows():
            for m in metric_cols:
                if pd.notna(row[m]):
                    self.assertIn((fid, m), src, f"{fid}/{m} tanpa source")
        self.assertTrue(self.sources["source_url"].notna().all())
        self.assertTrue(self.sources["as_of_date"].notna().all())

    def test_report_sections(self):
        for h in ("## 1. Ringkasan eksekutif", "## 2. Ranking", "## 3. Perubahan", "## 4. Watchlist",
                  "## 5. Gap panel", "## 6. Data gaps", "## 7. Usulan metodologi",
                  "Internal use only, bukan rekomendasi investasi kepada nasabah."):
            self.assertIn(h, self.report)
        self.assertIn("🔷 **Saham Test 3**", self.report)
        self.assertIn("Perubahan fee", self.report)   # event watchlist dari fact sheet

    def test_fee_not_scored(self):
        self.assertNotIn("F_biaya", self.s.columns)
        self.assertNotIn("mgmt_fee", self.s.columns)

    def test_dashboard_embeds_scores(self):
        self.assertNotIn("/*__DATA__*/null", self.dashboard)
        start = self.dashboard.index("const D = ") + len("const D = ")
        data = json.JSONDecoder().raw_decode(self.dashboard[start:])[0]
        f = {x["id"]: x for x in data["funds"]}
        self.assertEqual(len(f), len(self.s))
        self.assertEqual(f["PD3"]["ocbc"], 2)
        self.assertAlmostEqual(f["PD5"]["m"]["ret_3y_ann"][0], self.s.loc["PD5", "ret_3y_ann"], places=4)
        self.assertIn("Internal use only", self.dashboard)


if __name__ == "__main__":
    unittest.main()
