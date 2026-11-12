"""Uji offline fetch_market.parse_treasury (format CSV Daily Treasury Bill Rates)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


class ParseTreasuryTest(unittest.TestCase):
    def test_parse(self):
        import fetch_market
        raw = (b'Date,"4 WEEKS BANK DISCOUNT","4 WEEKS COUPON EQUIVALENT","13 WEEKS BANK DISCOUNT",'
               b'"13 WEEKS COUPON EQUIVALENT"\n11/10/2026,3.88,3.94,4.12,4.22\n11/09/2026,3.89,3.96,4.06,\n')
        df = fetch_market.parse_treasury(raw, "https://home.treasury.gov/x")
        self.assertEqual(list(df["date"]), ["2026-11-10"])          # baris tanpa nilai dibuang
        self.assertEqual(float(df["value"].iloc[0]), 4.22)          # kolom coupon equivalent, bukan discount
        self.assertEqual(df["series"].iloc[0], "RF_USD")

    def test_missing_column(self):
        import fetch_market
        with self.assertRaises(ValueError):
            fetch_market.parse_treasury(b"Date,X\n11/10/2026,1\n", "u")


if __name__ == "__main__":
    unittest.main()
