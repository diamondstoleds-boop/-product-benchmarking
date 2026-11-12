# nav/*.csv — NAB historis

Satu atau beberapa CSV dengan kolom `fund_id,date,nav,source_url`.
- `fund_id` mengikuti config/funds.csv (mis. PD1943).
- `date` YYYY-MM-DD; NAB per unit dalam mata uang produk (disesuaikan dividen bila ada).
- Minimal 61 bulan terakhir (5Y + 1) agar seluruh metrik bisa dihitung; harian lebih baik untuk max drawdown.
- `source_url` wajib dan domainnya harus ada di allowlist (config/scoring.yaml).
- Sumber: data berlisensi (mis. langganan data Pasardana/Infovesta/Bareksa) atau unduhan resmi situs MI.
  Jangan menyalin dari sumber yang tidak jelas.
