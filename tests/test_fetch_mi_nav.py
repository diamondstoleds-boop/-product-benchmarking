"""Uji offline fetch_mi_nav: pencocokan nama + verifikasi NAB vs snapshot (tanpa akses jaringan)."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PERIOD = "2030-12"


class FetchMiNavTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        (cls.tmp / "config").mkdir()
        shutil.copy(REPO / "config/scoring.yaml", cls.tmp / "config/scoring.yaml")
        (cls.tmp / "config/funds.csv").write_text(
            "fund_id,fund_name,mi,isin\n"
            "PD1,Batavia Dana Kas Maxima,\"Batavia Prosperindo Aset Manajemen, PT\",X1\n"
            "PD2,BATAVIA DANA SAHAM,\"Batavia Prosperindo Aset Manajemen, PT\",X2\n"
            "PD3,Batavia Obligasi Utama,\"Batavia Prosperindo Aset Manajemen, PT\",X3\n"
            "PD9,Dana Kas Maxima,\"MI Lain, PT\",X9\n")
        raw = cls.tmp / "data/raw" / PERIOD
        raw.mkdir(parents=True)
        (raw / "pasardana_fundsearch_getall.json").write_text(json.dumps([
            {"Id": 1, "NetAssetValue": 1500.0, "LastUpdate": "2031-01-05T00:00:00"},
            {"Id": 2, "NetAssetValue": 9999.0, "LastUpdate": "2031-01-05T00:00:00"}]))
        os.environ["BENCH_ROOT"] = str(cls.tmp)
        sys.path.insert(0, str(REPO / "scripts"))
        for m in ("common", "fetch_mi_nav"):
            sys.modules.pop(m, None)
        import fetch_mi_nav
        cls.mod = fetch_mi_nav

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("BENCH_ROOT", None)
        for m in ("common", "fetch_mi_nav"):
            sys.modules.pop(m, None)
        shutil.rmtree(cls.tmp)

    def test_norm_and_match(self):
        m = self.mod
        import pandas as pd
        c = pd.DataFrame({"fund_id": ["A", "B"], "fund_name": ["Batavia Dana Kas Syariah Kelas A", "Batavia Dana Kas Maxima"]})
        c["_n"] = c["fund_name"].map(m.norm)
        self.assertEqual(m.match_name("Batavia Dana Kas Syariah", c), "A")
        self.assertEqual(m.match_name("BATAVIA DANA KAS MAXIMA", c), "B")
        self.assertIsNone(m.match_name("Batavia IDX30 ETF", c))

    def test_verification_accepts_and_rejects(self):
        m = self.mod
        series = {"MAX": [("2030-12-30", 1490.0), ("2030-12-31", 1495.0), ("2031-01-05", 1500.5)],
                  "SHM": [("2030-12-31", 5000.0), ("2031-01-05", 5001.0)]}

        class FakeAdapter:
            key, mi_match, base = "batavia", "Batavia Prosperindo", "https://bpam.co.id"

            def products(self, f):
                yield {"page_url": self.base + "/p/max", "code": "MAX", "name": "Batavia Dana Kas Maxima"}
                yield {"page_url": self.base + "/p/shm", "code": "SHM", "name": "Batavia Dana Saham"}
                yield {"page_url": self.base + "/p/etf", "code": "ETF", "name": "Batavia IDX30 ETF"}

            def nav_url(self, p):
                return f"{self.base}/nav?code={p['code']}"

            def parse(self, raw):
                return json.loads(raw)

        class FakeFetcher:
            def get(self, url):
                return json.dumps(series[url.split("=")[-1]]).encode()

        from common import Ledger, read_funds
        ledger, manifest, status = Ledger(), [], {}
        rows = m.run_adapter(FakeAdapter(), PERIOD, FakeFetcher(), read_funds(), ledger, manifest, status)
        ids = {r[0] for r in rows}
        self.assertEqual(ids, {"PD1"})                                   # hanya yang lolos verifikasi
        self.assertTrue(all(r[1] <= "2030-12-31" for r in rows))         # dipotong di akhir periode
        self.assertEqual(status["batavia"]["ditolak_verifikasi"], ["Batavia Dana Saham"])
        self.assertEqual(status["batavia"]["nama_tidak_cocok"], ["Batavia IDX30 ETF"])
        reasons = {g["fund_id"]: g["reason"] for g in ledger.gaps}
        self.assertIn("ditolak", reasons["PD2"])
        self.assertIn("tidak ditemukan", reasons["PD3"])
        self.assertNotIn("PD9", reasons)                                 # MI lain tidak disentuh
        self.assertEqual(len(manifest), 1)


if __name__ == "__main__":
    unittest.main()
