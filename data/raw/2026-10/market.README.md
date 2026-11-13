# market.csv — risk-free, indeks pasar, benchmark

Kolom `series,date,value,source_url`.
- `RF_IDR`: yield SPN 3 bulan (% p.a., mis. 6.25), akhir bulan.
- `RF_USD`: yield US T-bill 3 bulan (% p.a.), akhir bulan.
- `IHSG`: level indeks akhir bulan (untuk beta Saham-IDR).
- Benchmark resmi produk / MSCI: pakai nama seri bebas (mis. `MSCI_ACAXJ_USD`), lalu
  rujuk dari factsheet.csv field `benchmark_series`.
- `RF_USD` diisi otomatis oleh scripts/fetch_market.py ke market/rf_usd.csv (US Treasury, CSV resmi);
  tidak perlu diisi di sini.
- Catatan jaringan (2026-11-12): djppr.kemenkeu.go.id bisa diakses tetapi belum ada unduhan data resmi
  yang terdokumentasi (RF_IDR diisi manual); idx.co.id HTTP 403; msci.com diblokir.
