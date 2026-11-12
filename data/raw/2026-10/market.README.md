# market.csv — risk-free, indeks pasar, benchmark

Kolom `series,date,value,source_url`.
- `RF_IDR`: yield SPN 3 bulan (% p.a., mis. 6.25), akhir bulan.
- `RF_USD`: yield US T-bill 3 bulan (% p.a.), akhir bulan.
- `IHSG`: level indeks akhir bulan (untuk beta Saham-IDR).
- Benchmark resmi produk / MSCI: pakai nama seri bebas (mis. `MSCI_ACAXJ_USD`), lalu
  rujuk dari factsheet.csv field `benchmark_series`.
- Catatan jaringan (2026-11-12): djppr.kemenkeu.go.id, bi.go.id, home.treasury.gov, msci.com
  ditolak proxy. Isi dari sumber resmi yang diizinkan, atau tambahkan host ke allowlist.
