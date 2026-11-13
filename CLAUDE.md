# CLAUDE.md — Product Benchmarking Reksa Dana (OCBC Indonesia, tim WMA)

> Status: metodologi disetujui tim WMA (2026-11-12). Pipeline v0.1.

## Tujuan
Benchmark reksa dana yang didistribusikan OCBC Indonesia terhadap seluruh peer-nya,
secara **multi-faktor** (bukan hanya return): kinerja, risiko, risk-adjusted,
konsistensi, dana kelolaan & arus dana, biaya, kualitas MI, dan metrik khusus kategori.
Metodologinya mengikuti gaya Morningstar: percentile & quartile di dalam peer group,
lalu rating bintang dari skor total.

**Internal use only — bukan rekomendasi investasi kepada nasabah.**

## Struktur repo
```
config/
  scoring.yaml        # peer group, metrik, arah, bobot, aturan bintang/watchlist (sumber kebenaran)
  funds.csv           # universe produk: OCBC + peer, beserta flag & sumber (DIHASILKAN script)
  ocbc_products.csv   # DAFTAR RESMI produk OCBC + karakteristik (dari xls "Karakteristik Reksadana")
  ocbc_candidates.csv # input build_universe (dihasilkan dari ocbc_products.csv; status Y/KANDIDAT)
  ocbc_pasardana_urls.csv # link snapshot & portofolio Pasardana per produk OCBC (referensi manual dari tim WMA; tidak di-scrape)
  factsheet_sources.csv # URL PDF fact sheet resmi per produk OCBC (diisi tim; Batavia sudah terisi)
scripts/
  import_ocbc_list.py # xls Karakteristik Reksadana -> config/ocbc_products.csv + ocbc_candidates.csv
  build_universe.py   # snapshot Pasardana + ocbc_candidates.csv -> config/funds.csv
  fetch_factsheets.py # unduh PDF fact sheet MI (allowlist) + ekstrak AUM, NAB/unit, unit, fee, alokasi,
                      #   top-10, return produk & tolok ukur -> data/raw/YYYY-MM/factsheet.csv
  import_nav.py       # file ekspor NAB (akun Pasardana OCBC, CSV/XLS/XLSX) -> data/raw/YYYY-MM/nav/
  collect.py          # snapshot publik Pasardana (opsional) + template & validasi input -> data/raw/YYYY-MM/
  fetch_mi_nav.py     # NAB historis dari website MI (adapter per MI, diverifikasi vs snapshot) -> nav/mi_<mi>.csv
  fetch_market.py     # RF_USD (US T-bill 3 bln, CSV resmi US Treasury) + RF_IDR (yield SPN03 hasil lelang SUN DJPPR)
                      #   -> data/raw/YYYY-MM/market/rf_usd.csv, rf_idr.csv
  crosscheck_risanb.py # PEMBANDING saja: NAB resmi vs reksadana.risanb.com -> data/raw/YYYY-MM/crosscheck/ (tidak untuk skor)
  clean.py            # normalisasi + prioritas sumber -> data/YYYY-MM/clean/*.csv
  score.py            # hitung metrik, percentile, quartile, skor, bintang -> data/YYYY-MM/scores.csv
  report.py           # susun reports/YYYY-MM.md (+ bandingkan dengan bulan lalu)
  dashboard.py        # reports/YYYY-MM.html: dashboard interaktif (template: dashboard_template.html)
  factsheet_server.py # server lokal dashboard + uploader fact sheet (OCR LLM, key di .env) -> factsheet.csv
  run_pipeline.sh     # [--fetch] snapshot -> build_universe -> fetch_mi_nav -> fetch_market -> fact sheet -> collect
                      #   -> clean -> score -> report -> dashboard
.github/workflows/
  tests.yml           # unit test di setiap push/PR
  monthly-data.yml    # tgl 1–10 tiap bulan: ambil data bulan lalu, jalankan pipeline, buka PR auto/benchmark-YYYY-MM
tests/
  test_pipeline.py    # uji end-to-end dengan data sintetis (folder sementara)
  test_factsheet_server.py # uji uploader: simpan, validasi, gateway LLM palsu (tanpa panggilan API)
  test_factsheet_parser.py # uji pola ekstraksi fetch_factsheets.py
  test_import_nav.py  # uji import_nav.py
  test_fetch_market.py, test_fetch_mi_nav.py, test_crosscheck_risanb.py # uji offline sumber data
data/
  raw/YYYY-MM/        # file mentah apa adanya + manifest.csv (url, waktu unduh, hash)
    nav/*.csv         # INPUT: NAB historis (fund_id,date,nav,source_url) dari sumber berlisensi/MI
    market.csv        # INPUT manual: RF_IDR, IHSG, benchmark/MSCI (series,date,value,source_url)
    market/*.csv      # dihasilkan fetch_market.py (RF_USD); dibaca bersama market.csv
    factsheet.csv     # INPUT: fee, YTM, durasi, rating, alokasi, konsentrasi, benchmark, event
  YYYY-MM/
    scores.csv
    data_gaps.csv
    sources.csv       # setiap angka: fund_id, field, value, source_url, as_of_date
reports/
  YYYY-MM.md
  YYYY-MM.html        # dashboard interaktif satu file (buka langsung di browser, offline)
```
Uploader fact sheet: `python scripts/factsheet_server.py --period 2026-10` lalu buka http://127.0.0.1:8765/
(`.env`: `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_API_FORMAT`, `LLM_PDF_MODE`; contoh di `.env.example`).
Hasil OCR hanya usulan — baru masuk `factsheet.csv` setelah dicek & disimpan. File asli disimpan dengan nama aslinya
(+ keluaran LLM `<nama file>.ocr.json`) di `data/raw/YYYY-MM/factsheet_uploads/`; baris yang disimpan memakai
`source_url = upload:<nama file>` (lihat Aturan data no. 2 & 5).
Pipeline dijalankan per periode: `bash scripts/run_pipeline.sh 2026-10 --fetch` (dengan unduh data)
atau `bash scripts/run_pipeline.sh 2026-10` (pakai data yang sudah ada)
(atau per tahap: `python scripts/<step>.py --period 2026-10`). Uji: `python -m unittest discover -s tests`.
Periode `YYYY-MM` = posisi akhir bulan (as_of = hari bursa terakhir bulan itu).

## Peer group
- Kategori: **Pasar Uang, Pendapatan Tetap, Campuran, Saham**, masing-masing dipisah **IDR / USD**
  → 8 peer group, contoh `Saham-IDR`, `Pendapatan Tetap-USD`.
- Kategori mengikuti klasifikasi OJK/prospektus. Reksa dana terproteksi, terstruktur,
  ETF non-saham khusus, dan reksa dana penyertaan terbatas **tidak** termasuk (dicatat di funds.csv).
- **Syariah**: masuk peer group sesuai kategori & mata uang, `syariah = Y`.
- **Index fund / ETF**: `index_flag = Y`, tetap masuk peer group.
- **Kelas unit**: produk OCBC dihitung per kelas yang dijual; peer hanya kelas retail utama
  (Kelas A > RK1 > A1 > Retail bila AUM > 0, selain itu kelas AUM terbesar). Ambang AUM memakai
  total AUM semua kelas.
- **Peer universe**: semua reksa dana di peer group tersebut (bukan hanya distribusi OCBC)
  dengan AUM ≥ **Rp 50 miliar** (IDR) atau ≥ **USD 3 juta** (USD), per as_of_date.
  Produk OCBC di bawah ambang **tetap ditampilkan**, dengan flag `below_aum_threshold = Y`,
  tetapi tidak ikut dalam distribusi percentile peer.
- Peer group dengan < 8 produk: tetap ditampilkan, label **"Peer group kecil – quartile indikatif"**.

## Aturan data (WAJIB)
1. **Jangan mengarang angka.** Data yang tidak tersedia = `NA` dan dicatat di `data_gaps.csv`
   (fund_id, field, alasan, sumber yang dicoba).
2. **Setiap angka wajib punya `source_url` dan `as_of_date`** (di `sources.csv`; angka hasil hitung
   merujuk ke sumber NAB-nya + nama script). Fact sheet yang diunggah lewat dashboard memakai
   `source_url = upload:<nama file>`, merujuk file asli di `data/raw/YYYY-MM/factsheet_uploads/`
   (diperlakukan sebagai fact sheet MI; baris ditolak bila file-nya tidak ada).
3. Prioritas sumber: **fund fact sheet MI → OJK / prospektus → Bareksa / Pasardana**.
   Jika sumber berbeda nilainya, pakai prioritas tertinggi dan catat selisihnya bila > 5%.
4. Return, volatilitas, drawdown, downside deviation, Sharpe, Sortino, beta, konsistensi
   **dihitung oleh script dari NAB historis** — tidak disalin dari fact sheet.
   Angka fact sheet hanya dipakai untuk rekonsiliasi (selisih besar → data gap).
5. Jika domain diblokir jaringan, **laporkan host-nya** di Data gaps; jangan beralih ke sumber
   yang tidak jelas. Domain yang diizinkan: lihat `config/scoring.yaml → sources.allowed_domains`
   (termasuk bank distributor/APERD untuk salinan fact sheet MI — disetujui tim WMA 2026-11-12).
   Pengecualian (keputusan tim WMA, 2026-11-12): fact sheet unggahan (`upload:<nama file>`) tidak perlu URL/allowlist.
   NAB historis dan data market tetap wajib dari domain allowlist.
   `sources.crosscheck_only` (reksadana.risanb.com — menghimpun data Bibit/Bareksa/Kontan/Makmur tanpa izin sumber)
   hanya untuk **rekonsiliasi** lewat `crosscheck_risanb.py`; angkanya tidak pernah dipakai untuk skor (keputusan
   tim WMA 2026-11-12). API Bibit yang terenkripsi dan data di balik login tidak diakses.
6. Data mentah disimpan apa adanya di `data/raw/` agar bisa diaudit ulang.
7. NAB historis **tidak** diambil dari API data berbayar tanpa lisensi; diisi lewat `nav/*.csv`.
   Snapshot publik Pasardana hanya untuk screening universe, AUM/unit terkini, fee maksimum,
   tanggal peluncuran, dan statistik MI. Fee maksimum diganti fee aktual bila fact sheet tersedia.

## Konvensi perhitungan
- Return bulanan dari NAB/unit akhir bulan; return disetahunkan secara geometris.
  USD fund dihitung dalam USD (tanpa konversi kurs).
- Volatilitas = stdev return bulanan × √12 (36 bulan). Max drawdown dari NAB harian bila
  tersedia, jika tidak dari NAB bulanan (dicatat). Downside deviation: return bulanan di bawah
  risk-free bulanan, disetahunkan.
- Sharpe 3Y = (return 3Y disetahunkan − rf rata-rata 3Y) / volatilitas 3Y.
  Sortino 3Y = (return 3Y disetahunkan − rf) / downside deviation 3Y.
- Risk-free: **IDR = yield SPN 3 bulan (SBN tenor pendek)**, **USD = US T-bill 3 bulan**.
  RF_IDR bulanan = yield rata-rata tertimbang dimenangkan seri SPN03 pada lelang SUN terakhir s.d. akhir bulan
  (pengumuman resmi DJPPR); bulan tanpa lelang SPN03 memakai nilai terakhir (dicatat di status fetch_market).
- Net flow (estimasi) per bulan = AUM_t − AUM_{t−1} × (1 + r_t); dijumlah 12 bulan, dibagi AUM_{t−12}.
- Unit penyertaan = AUM / NAB per unit; tren = perubahan 12 bulan.
- Track record dihitung dari tanggal efektif/peluncuran produk.

## Metode skor (ringkas — detail di scoring.yaml)
1. Setiap metrik diranking di peer group → **percentile 1–100 (1 = terbaik)**, sesuai arah
   (fee, volatilitas, drawdown: makin rendah makin baik). Ties = rata-rata rank.
2. Quartile: Q1 = pct 1–25, Q2 = 26–50, Q3 = 51–75, Q4 = 76–100.
3. Skor pilar = rata-rata tertimbang percentile metrik di pilar, dikonversi ke skala
   0–100 (**makin tinggi makin baik**: skor = 101 − pct). Bobot metrik yang NA
   dinormalisasi ulang; pilar NA jika cakupan bobot < 50%.
4. Skor total = rata-rata tertimbang skor pilar dengan **bobot per kategori**.
   Skor total NA (tidak dirating) jika cakupan bobot pilar < 70%.
5. Bintang dari percentile skor total di peer group (hanya produk yang eligible):
   top 10% = 5★, 22,5% berikutnya = 4★, 35% = 3★, 22,5% = 2★, bottom 10% = 1★.
6. Track record < 36 bulan → **"Belum dirating"** (metrik tetap ditampilkan & diranking).
7. **Quartile heatmap**: quartile per metrik ditampilkan agar alasan rating terlihat.
8. **Cakupan data peer** (`na_policy`): percentile metrik penuh bila ≥ 50% peer pool punya datanya.
   Sementara (keputusan tim WMA 2026-11-12) metrik dengan cakupan 5–50% tetap diranking dan produk yang
   memakainya berstatus **"Dirating (indikatif – cakupan data peer < 50%)"** (`indicative_peer_coverage = Y`,
   ditandai ⁱ di laporan dan badge "indikatif" di dashboard). Jangan sajikan rating indikatif sebagai rating penuh.

## Output bulanan
1. `data/YYYY-MM/scores.csv` — satu baris per produk: peer group, flag (ocbc/syariah/index/
   small_peer_group/below_aum_threshold), semua metrik, percentile & quartile per metrik,
   skor pilar, skor total, bintang, status rating.
2. `reports/YYYY-MM.md`:
   - Ringkasan eksekutif (5 poin) untuk manajemen.
   - Per peer group: tabel ranking + quartile heatmap, produk OCBC ditandai (**bold** + 🔷).
   - Perubahan dari bulan lalu: naik/turun bintang dan quartile.
   - Watchlist (aturan di scoring.yaml).
   - Gap panel: peer group tanpa produk OCBC di Q1.
   - Data gaps dan usulan metodologi.
   - Disclaimer: *Internal use only, bukan rekomendasi investasi kepada nasabah.*

## NAB historis
- Sumber: ekspor manual dari akun Pasardana OCBC (atau sumber berlisensi lain), lalu
  `python scripts/import_nav.py --period <P> --file <file...> [--fund-id PDxxx]`.
- Format satu produk / lebar / panjang dikenali otomatis; nama dicocokkan ke snapshot Pasardana.
  Yang tidak cocok dicatat di `nav/import_unmatched.csv` (tidak ditebak).
- Endpoint data internal Pasardana tidak diakses langsung oleh script (diblokir & berlisensi).

## Fact sheet
- `config/factsheet_sources.csv`: satu URL PDF per produk (domain wajib di allowlist). Utamakan URL tetap di situs
  MI (Batavia, Schroders, Danareksa); bila tidak ada, salinan di bank distributor (BCA, URL tetap tetapi edisinya
  tertinggal ±3 bulan). Salinan distributor = dokumen fact sheet MI yang sama (prioritas `fact_sheet_mi`).
- `data/raw/<period>/factsheets/url_override.csv` (fund_id,factsheet_url,note): URL khusus periode yang
  **menggantikan** URL default — untuk edisi lebih baru di distributor yang path-nya berubah tiap bulan (mis. SMBCI).
  Isi tiap bulan setelah edisi terbit (cari lewat web), lalu jalankan `--download`.
  PDF yang diterima dari MI via email bisa ditaruh manual di `data/raw/<period>/factsheets/<fund_id>.pdf`
  + baris di `index.csv` (fund_id,file,source_url).
- Fact sheet yang posisinya bukan bulan periode tidak dipakai. Setiap nilai punya potongan teks asli di
  `factsheets/extraction_log.csv` — periksa sebelum laporan dipakai.
- Fee di fact sheet sering berupa batas maksimum ("Maks."); "N/A" pada biaya beli/jual = 0 (tidak dikenakan).
- `fs_ret_*` hanya untuk rekonsiliasi (selisih > 2 pp vs hitungan NAB → data gap);
  `benchmark_ret_3y_cum` dipakai untuk excess return bila seri benchmark tidak ada.
- NAB/unit akhir bulan dari snapshot & fact sheet diarsip tiap bulan dan ikut membentuk riwayat NAB.
- Fund fact sheet / data historis Pasardana di balik login/berlangganan **tidak** diakses.
- PDF resmi hasil scan (tanpa teks, mis. Danareksa): `fetch_factsheets.py --download --ocr` membaca dengan LLM
  (.env) dan menulis **usulan** ke `factsheets/ocr_pending.csv` — bukan ke `factsheet.csv`. Usulan muncul di
  dashboard ("Menunggu cek"); setelah dicek & disimpan, baris masuk `factsheet.csv` dengan `source_url` = URL resmi.
  Keluaran mentah LLM di `factsheets/<fund_id>.ocr.json`; file yang sama (sha256) tidak di-OCR ulang.
  File yang ditolak (mis. masih edisi bulan lalu) diunduh ulang pada run `--download` berikutnya.
- Jalur kedua: unggah gambar/PDF lewat dashboard (`factsheet_server.py`, OCR LLM + cek manual) —
  untuk fact sheet yang tidak punya URL unduhan; baris memakai `source_url = upload:<nama file>`.

## Daftar produk OCBC
- Sumber resmi: file internal WMA "Karakteristik Reksadana - Update <BULAN>.xls" (xls tidak di-commit).
- Saat ada versi baru: `python scripts/import_ocbc_list.py --xls <file> --as-of <YYYY-MM-DD>
  --snapshot data/raw/<period>/pasardana_fundsearch_getall.json`, lalu jalankan pipeline.
- Nama yang tidak sama persis dengan Pasardana dipetakan di `OVERRIDES` (import_ocbc_list.py);
  `match_status` = SAMA / NAMA_BERBEDA / KELAS_DIPILIH / TIDAK_DITEMUKAN. Yang selain SAMA → `verify = Y`.

## Cara kerja Claude di repo ini
- Ubah bobot/aturan hanya lewat `config/scoring.yaml`, jangan di-hardcode di script.
- Produk yang statusnya belum pasti di funds.csv diberi `verify = Y` + catatan; jangan dianggap final.
- Jangan merge PR sebelum direview tim WMA.
