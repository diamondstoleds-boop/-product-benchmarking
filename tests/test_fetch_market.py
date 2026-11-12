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


def djppr_page(rows_html: str, title="Hasil Lelang Surat Utang Negara") -> bytes:
    """JSON halaman DJPPR sintetis: PageContentLive (string JSON) berisi modul dengan @Konten HTML."""
    import json
    live = [{"widgetType": "section", "rows": [{"cols": [{"modules": [{"data": {"@Konten": rows_html}}]}]}]}]
    return json.dumps({"Data": {"Title": title, "PageContentLive": json.dumps(live)}}).encode()


TABLE = ("<p>Pemerintah melaksanakan lelang ...</p><table>"
         "<tr><td>Keterangan</td><td>Surat Utang Negara</td></tr>"
         "<tr><td>SPN01301212</td><td>SPN03310210</td><td>FR0110</td></tr>"
         "<tr><td>Jumlah penawaran yang masuk</td><td>Rp9,382 triliun</td><td>Rp6,655 triliun</td><td>Rp1 triliun</td></tr>"
         "</table><table><tr><td>Keterangan</td><td>Surat Utang Negara</td></tr>"
         "<tr><td>SPN01301212</td><td>SPN03310210</td><td>FR0110</td></tr>"
         "<tr><td>Yield rata-rata tertimbang yang dimenangkan</td><td>6,20000%</td><td>6,30000%</td><td>-</td></tr>"
         "<tr><td>Tanggal jatuh tempo</td><td>12 Desember 2030</td><td>10 Februari 2031</td><td>15 Juni 2040</td></tr>"
         "</table>")


class DjpprTest(unittest.TestCase):
    def test_parse_split_table(self):
        import fetch_market
        y = fetch_market.parse_djppr(djppr_page(TABLE))
        self.assertEqual(y, {"SPN01301212": 6.2, "SPN03310210": 6.3})     # FR0110 '-' (tidak dimenangkan) dilewati

    def test_slug(self):
        import fetch_market
        from datetime import date
        self.assertEqual(fetch_market.djppr_slug(date(2030, 11, 12)),
                         "hasillelangsuratutangnegarapadahariselasa,tanggal12november2030")

    def test_monthly_series_with_carry_forward(self):
        import json
        import os
        import shutil
        import tempfile
        from unittest import mock
        import common
        import fetch_market
        tmp = Path(tempfile.mkdtemp())
        old_root = common.ROOT
        cfg = common.load_cfg()                      # allowlist dari config repo
        try:
            common.ROOT = tmp
            (tmp / "data/raw/2030-03").mkdir(parents=True)
            pages = {   # lelang SPN03: 8 Jan (6,0%), 5 Feb (6,4%); Maret tanpa lelang -> dibawa ke depan
                fetch_market.djppr_slug(__import__("datetime").date(2030, 1, 8)): TABLE.replace("6,30000%", "6,00000%"),
                fetch_market.djppr_slug(__import__("datetime").date(2030, 2, 5)): TABLE.replace("6,30000%", "6,40000%"),
            }
            calls = []

            def fake_get(url, cfg):
                slug = url.split("url=")[1]
                calls.append(slug)
                if slug in pages:
                    return djppr_page(pages[slug])
                # API asli: halaman tidak ada -> HTTP 200 dengan Title "404" (bukan error HTTP)
                return djppr_page("", title="404")

            manifest, status = [], {}
            with mock.patch.object(fetch_market, "get", side_effect=fake_get):
                df = fetch_market.fetch_rf_idr("2030-03", cfg, 1, manifest, status, delay=0)
            self.assertEqual(list(df["date"]), ["2030-01-31", "2030-02-28", "2030-03-31"])
            self.assertEqual(list(df["value"]), [6.0, 6.4, 6.4])
            self.assertTrue(df["source_url"].iloc[2].endswith(",tanggal5februari2030"))   # sumber = lelang Feb
            self.assertEqual(status["RF_IDR"]["bulan_dibawa_ke_depan"], 1)
            saved = sorted(p.name for p in (tmp / "data/raw/2030-03/market_raw/djppr").glob("*.json"))
            self.assertEqual(len(saved), 2)                          # halaman "404" tidak disimpan sebagai lelang
            self.assertEqual(len(manifest), 2)
            self.assertGreater(len([c for c in calls if "rabu" in c or "kamis" in c]), 0)  # Maret: hari lain dicoba
            # run kedua: halaman tersimpan & tanggal tanpa lelang (> 14 hari) tidak diminta ulang
            calls.clear()
            with mock.patch.object(fetch_market, "get", side_effect=fake_get):
                fetch_market.fetch_rf_idr("2030-03", cfg, 1, [], {}, delay=0)
            self.assertLess(len(calls), 20)
        finally:
            common.ROOT = old_root
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
