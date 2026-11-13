"""Uji offline crosscheck_risanb: risanb hanya pembanding (tidak pernah jadi sumber), perbandingan & pencocokan."""
import sys
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


class CrosscheckRisanbTest(unittest.TestCase):
    def setUp(self):
        import common
        import crosscheck_risanb as cr
        self.cr, self.common = cr, common
        self.cfg = yaml_cfg()

    def test_risanb_is_crosscheck_only(self):
        url = "https://reksadana.risanb.com/csv/nav/RD216.csv"
        self.assertFalse(self.common.domain_allowed(url, self.cfg))     # ditolak collect/clean sebagai sumber
        self.assertTrue(self.cr.crosscheck_host_ok(url, self.cfg))
        with self.assertRaises(PermissionError):                        # skrip ini tidak boleh mengambil host lain
            self.cr.get("https://api.bibit.id/products/filter", self.cfg)

    def test_compare(self):
        off = pd.DataFrame({"date": ["2030-12-01", "2030-12-02", "2030-12-03", "2020-01-01"],
                            "official": [100.0, 101.0, 0.0, 50.0]})
        rs = pd.DataFrame({"date": ["2030-12-01", "2030-12-02", "2030-12-03", "2020-01-01"],
                           "risanb": [100.0, 102.0, 99.0, 60.0], "risanb_source": ["bibit"] * 4})
        stats, bad = self.cr.compare(off, rs, "2026-01-01", "2030-12-31", 0.5)
        self.assertEqual(stats["tanggal_sama"], 3)                      # di luar rentang dibuang
        self.assertEqual(list(bad["date"]), ["2030-12-02", "2030-12-03"])
        self.assertAlmostEqual(bad["diff_pct"].iloc[0], 0.990099, places=5)

    def test_match_same_manager_currency_active(self):
        funds = pd.DataFrame({"fund_id": ["PD1", "PD2"], "fund_name": ["Batavia Dana Saham", "Batavia USD Bond Fund"],
                              "mi": ["Batavia Prosperindo Aset Manajemen, PT"] * 2, "currency": ["IDR", "USD"]})
        index = [
            {"id": "RD216", "name": "Batavia Dana Saham", "manager": "Batavia Prosperindo Aset Manajemen, PT",
             "currency": "IDR", "active": True},
            {"id": "RD999", "name": "Batavia Dana Saham", "manager": "MI Lain, PT", "currency": "IDR", "active": True},
            {"id": "RD777", "name": "Batavia USD Bond Fund", "manager": "Batavia Prosperindo Aset Manajemen, PT",
             "currency": "USD", "active": False},
        ]
        self.assertEqual(self.cr.match_funds(index, funds, {"PD1", "PD2"}), {"PD1": "RD216"})   # tidak aktif -> tidak


def yaml_cfg():
    import yaml
    return yaml.safe_load((Path(__file__).resolve().parents[1] / "config/scoring.yaml").read_text())


if __name__ == "__main__":
    unittest.main()
