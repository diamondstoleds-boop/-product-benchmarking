"""Uji import_nav.py dengan file ekspor SINTETIS (CSV & XLSX) di folder sementara."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
P = "2030-12"


class ImportNavTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        shutil.copy(REPO / "config/scoring.yaml", self.root / "config/scoring.yaml")
        raw = self.root / "data/raw" / P
        raw.mkdir(parents=True)
        snap = [{"Id": 1, "Name": "Dana Saham Satu", "InvestmentManagerName": "MI A"},
                {"Id": 2, "Name": "Dana Kas Dua Kelas A", "InvestmentManagerName": "MI B"},
                {"Id": 3, "Name": "Dana Luar Universe", "InvestmentManagerName": "MI C"}]
        (raw / "pasardana_fundsearch_getall.json").write_text(json.dumps(snap))
        pd.DataFrame({"fund_id": ["PD1", "PD2"]}).to_csv(self.root / "config/funds.csv", index=False)

    def tearDown(self):
        shutil.rmtree(self.root)

    def run_import(self, *args):
        r = subprocess.run([sys.executable, str(REPO / "scripts/import_nav.py"), "--period", P, *args],
                           env={**os.environ, "BENCH_ROOT": str(self.root)}, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return pd.read_csv(self.root / "data/raw" / P / "nav/pasardana_export.csv", dtype=str)

    def test_wide_xlsx_with_title_rows(self):
        f = self.root / "wide.xlsx"
        with pd.ExcelWriter(f) as w:
            pd.DataFrame([["Data NAB Reksa Dana"], [""]]).to_excel(w, header=False, index=False, startrow=0)
            pd.DataFrame({"Tanggal": ["30 Okt 2030", "31 Okt 2030"],
                          "Dana Saham Satu": ["1.234,56", "1.240,00"],
                          "DANA KAS DUA KELAS A": [1500.5, 1501.0],
                          "Dana Luar Universe": [10, 11],
                          "Tidak Dikenal": [1, 2]}).to_excel(w, index=False, startrow=3)
        out = self.run_import("--file", str(f))
        self.assertEqual(set(out["fund_id"]), {"PD1", "PD2"})          # PD3 di luar universe
        r = out[(out.fund_id == "PD1") & (out.date == "2030-10-30")].iloc[0]
        self.assertAlmostEqual(float(r["nav"]), 1234.56)
        self.assertEqual(r["source_url"], "https://pasardana.id/fund/1")
        um = pd.read_csv(self.root / "data/raw" / P / "nav/import_unmatched.csv")
        self.assertTrue(um["reason"].str.contains("Tidak Dikenal").any())

    def test_long_csv_and_single_fund(self):
        f = self.root / "long.csv"
        pd.DataFrame({"Nama Reksa Dana": ["Dana Saham Satu", "Dana Kas Dua Kelas A"],
                      "Tanggal": ["2030-10-31", "31/10/2030"], "NAB/Unit": ["1250.5", "1502"]}).to_csv(f, index=False)
        out = self.run_import("--file", str(f))
        self.assertEqual(len(out), 2)
        g = self.root / "single.csv"
        pd.DataFrame({"Date": ["2030-11-28"], "NAV": ["1260"]}).to_csv(g, index=False)
        out = self.run_import("--file", str(g), "--fund-id", "PD1")
        self.assertEqual(len(out), 3)                                   # digabung, tanpa duplikat


if __name__ == "__main__":
    unittest.main()
