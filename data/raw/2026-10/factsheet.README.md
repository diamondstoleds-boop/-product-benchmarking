# factsheet.csv — data fact sheet MI / prospektus / agregator

Format panjang: satu baris per angka, kolom `fund_id,field,value,source_url,as_of_date`.
Prioritas: fact sheet MI → OJK/prospektus → Bareksa/Pasardana (ditentukan dari domain source_url).

Field yang dikenali:
- `mgmt_fee`: % p.a. (angka, mis. 1.5)
- `subscription_fee`: % (maksimum/aktual sesuai fact sheet)
- `redemption_fee`: %
- `total_expense`: % p.a. (TER / biaya total jika tersedia)
- `aum`: AUM dalam mata uang produk (boleh beberapa bulan -> riwayat AUM)
- `units`: jumlah unit penyertaan beredar
- `portfolio_ytm`: % (Pendapatan Tetap)
- `modified_duration`: tahun (Pendapatan Tetap)
- `avg_credit_rating`: teks peringkat, mis. AA+ / idAA+ (Pendapatan Tetap)
- `govt_share`: % obligasi pemerintah (Pendapatan Tetap)
- `corp_share`: % obligasi korporasi (Pendapatan Tetap)
- `equity_alloc`: % alokasi saham (Campuran; isi tiap bulan untuk konsistensi alokasi)
- `bond_alloc`: % alokasi obligasi (Campuran)
- `top5_placement_conc`: % 5 penempatan terbesar (Pasar Uang)
- `top10_concentration`: % 10 efek terbesar (Saham)
- `benchmark_series`: nama seri di market.csv yang menjadi benchmark resmi produk
- `event_mi_change`: Y + uraian di kolom value, mis. 'Y: MI berganti dari X ke Y'
- `event_fee_change`: Y: uraian perubahan fee
- `event_policy_change`: Y: uraian perubahan kebijakan investasi
