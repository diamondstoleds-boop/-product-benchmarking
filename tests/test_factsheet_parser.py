"""Uji parser fact sheet dengan teks SINTETIS yang meniru tata letak dua kolom fact sheet MI.

    python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from fetch_factsheets import parse_factsheet, to_float  # noqa: E402

EQUITY = """Ringkasan Informasi Produk
Contoh Dana Saham
30 Oktober 2030 Reksa Dana Saham
PT Contoh Aset Manajemen mengelola total dana kelolaan Rp12,50 triliun (Oktober 2030) untuk nasabah.
Deskripsi Produk Total Nilai Aktiva Bersih
Rp 1,234,567,890.12
Kumpulan dana yang dikelola Manajer Investasi. NAB/Unit
kalimat panjang tujuan investasi yang memisahkan label dari angka di baris berikutnya
2500.75
Jumlah Oustanding Unit
teks kolom lain 493,679.10
Dalam Negeri 100.00% Pasar Uang 0%-20% Pasar Uang 12.50 %
Luar Negeri 0.00% Saham 80%-100% Saham 87.50 %
Kepemilikan Terbesar (Menurut urutan abjad)
1.SAHAM A TBK (SAHAM) 5.00% 6. SAHAM F TBK (SAHAM) 3.00% Biaya Pembelian
2.SAHAM B TBK (SAHAM) 4.50% 7. SAHAM G TBK (SAHAM) 2.50% Maks. 2,00% dari nilai transaksi
3.SAHAM C TBK (SAHAM) 4.00% 8. SAHAM H TBK (SAHAM) 2.00%
4.SAHAM D TBK (SAHAM) 3.50% 9. SAHAM I TBK (SAHAM) 1.50% Biaya Penjualan Kembali
5.SAHAM E TBK (SAHAM) 3.25% 10. SAHAM J TBK (SAHAM) 1.00% Maks. 1,00% dari nilai transaksi
Kinerja Investasi
YTD 1 Bulan 3 Bulan 6 Bulan 1 Tahun 3 Tahun 5 Tahun Sejak Peluncuran
Contoh Dana Saham -5.00 % -1.00 % -2.00 % -3.00 % 7.50 % 15.00 % 30.00 % 150.00 %
Biaya Manajemen
Tolok ukur* -4.00 % -1.50 % -2.50 % -3.50 % 6.00 % 12.00 % 25.00 % 120.00 % Maks. 2,50% per tahun
* Kinerja IHSG BEI Risiko Investasi
"""

MONEY_MARKET = """Contoh Dana Kas
30 Oktober 2030 Reksa Dana Pasar Uang
Total Nilai Aktiva Bersih
Rp 500.000.000.000,00
Pasar Uang 60.00 % Obligasi Korporasi 30.00 % Obligasi Pemerintah 10.00 %
1.BANK A (PASAR UANG) 9.00% 6. BANK F (PASAR UANG) 9.50% Biaya Pembelian
2.BANK B (PASAR UANG) 8.00% 7. BANK G (PASAR UANG) 4.00% N/A
Biaya Penjualan Kembali
3.BANK C (PASAR UANG) 7.00% 8. BANK H (PASAR UANG) 3.00% N/A
Biaya Manajemen
Maks. 1,50% per tahun
"""


class FactsheetParserTest(unittest.TestCase):
    def values(self, text):
        return {f: v for f, v, _ in parse_factsheet(text)}

    def test_number_formats(self):
        self.assertEqual(to_float("966,714,447,793.31"), 966714447793.31)
        self.assertEqual(to_float("2,00"), 2.0)
        self.assertEqual(to_float("500.000.000.000,00"), 500000000000.0)
        self.assertEqual(to_float("1.234,5"), 1234.5)
        self.assertEqual(to_float("-12.47"), -12.47)

    def test_as_of_prefers_explicit_label_over_issue_date(self):
        # tata letak fact sheet Schroders: 'Issue Date' (tanggal terbit) muncul sebelum tanggal posisi data
        t = "Fund Factsheet Issue Date: 3 Nov 2030\nContoh Fund\nAll data expressed as of 31 October 2030, unless otherwise stated."
        self.assertEqual(self.values(t)["_as_of"], "2030-10-31")
        self.assertEqual(self.values("Fund Fact Sheet\nSemua data per 28 Mei 2030, kecuali")["_as_of"], "2030-05-28")
        self.assertEqual(self.values(EQUITY)["_as_of"], "2030-10-30")   # tanpa label: perilaku lama
        # tata letak Ashmore: tanggal numerik berlabel; tanggal efektif lama tidak boleh terpakai
        t = "Informasi Per tanggal 31.07.2030.\nTanggal Efektif 24 April 2013"
        self.assertEqual(self.values(t)["_as_of"], "2030-07-31")
        # tata letak Manulife: bulan posisi di baris judul; tanggal izin lama di bagian bawah tidak boleh terpakai
        t = "Fund Factsheet\nReksa Dana\nContoh Fund Kelas A\nJuli 2030 Reksa Dana Pendapatan Tetap\n" \
            "Tanggal efektif : 04 Okt 13\n...\nizin No. KEP-02/PM.2/2017 tertanggal 20 Januari 2017."
        self.assertEqual(self.values(t)["_as_of"], "2030-07-31")

    def test_returns_glued_header_and_benchmark_label_on_fund_row(self):
        # tata letak Schroders: header menempel & label kolom kiri 'Benchmark' ikut di baris produk
        t = ("All data expressed as of 31 October 2030\n"
             "SCHDLK IJ Period 1 Month3 Month6 Month YTD 1 Year 3 Year 5 Year SI ^\n"
             "Benchmark Contoh Dana Likuid 0.36% 1.23% 1.98% 2.69% 3.22% 12.35% 17.0% 183.4%\n"
             "Average Deposit Rate Benchmark 0.21% 0.62% 1.18% 1.95% 2.35% 7.64% 12.0% 149.0%\n")
        v = self.values(t)
        self.assertEqual((v["fs_ret_1y"], v["fs_ret_3y_cum"], v["fs_ret_5y_cum"]), (3.22, 12.35, 17.0))
        self.assertEqual((v["benchmark_ret_1y"], v["benchmark_ret_3y_cum"]), (2.35, 7.64))

    def test_equity_factsheet(self):
        v = self.values(EQUITY)
        self.assertEqual(v["_as_of"], "2030-10-30")
        self.assertEqual(v["aum"], 1234567890.12)          # AUM produk, bukan AUM MI
        self.assertEqual(v["mi_total_aum_fs"], 12.5e12)
        self.assertEqual(v["nav_last"], 2500.75)
        self.assertEqual(v["units"], 493679.10)
        self.assertEqual(v["subscription_fee"], 2.0)        # bukan 2.50% milik efek di kolom kiri
        self.assertEqual(v["redemption_fee"], 1.0)
        self.assertEqual(v["mgmt_fee"], 2.5)                # bukan -4.00% tolok ukur
        self.assertEqual(v["equity_alloc"], 87.5)           # alokasi aktual, bukan kebijakan 80%-100%
        self.assertEqual(v["mm_alloc"], 12.5)
        self.assertAlmostEqual(v["top10_concentration"], 30.25)
        self.assertEqual(v["fs_ret_1y"], 7.5)
        self.assertEqual(v["fs_ret_3y_cum"], 15.0)
        self.assertEqual(v["benchmark_ret_3y_cum"], 12.0)
        self.assertEqual(v["benchmark_name"], "Kinerja IHSG BEI")

    def test_money_market_na_fee_and_bonds(self):
        v = self.values(MONEY_MARKET)
        self.assertEqual(v["aum"], 500e9)
        self.assertEqual(v["subscription_fee"], 0.0)        # N/A = tidak dikenakan
        self.assertEqual(v["redemption_fee"], 0.0)
        self.assertEqual(v["mgmt_fee"], 1.5)
        self.assertEqual(v["corp_share"], 30.0)
        self.assertEqual(v["govt_share"], 10.0)
        self.assertEqual(v["bond_alloc"], 40.0)
        self.assertNotIn("nav_last", v)                     # tidak ada -> tidak ditebak


if __name__ == "__main__":
    unittest.main()
