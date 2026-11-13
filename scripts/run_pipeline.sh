#!/usr/bin/env bash
# Jalankan seluruh pipeline untuk satu periode:
#   bash scripts/run_pipeline.sh 2026-10            # pakai data yang sudah ada
#   bash scripts/run_pipeline.sh 2026-10 --fetch    # + unduh snapshot Pasardana & fact sheet MI
#   (--fetch-snapshot = alias lama dari --fetch, dipakai .github/workflows/monthly-benchmark.yml)
set -euo pipefail
P="${1:?periode YYYY-MM}"; FETCH="${2:-}"
[[ "$FETCH" == "--fetch-snapshot" ]] && FETCH="--fetch"
if [[ -n "$FETCH" && "$FETCH" != "--fetch" ]]; then
  echo "Opsi tidak dikenal: $FETCH (pakai --fetch)" >&2; exit 2
fi
cd "$(dirname "$0")"
if [[ "$FETCH" == "--fetch" ]]; then
  python3 collect.py --period "$P" --fetch-snapshot
fi
python3 build_universe.py --period "$P"
python3 fetch_mi_nav.py --period "$P"   # NAB historis dari website MI (adapter per MI)
python3 fetch_market.py --period "$P"   # RF_USD dari US Treasury (CSV resmi)
if [[ "$FETCH" == "--fetch" ]]; then
  python3 fetch_factsheets.py --period "$P" --download --ocr   # PDF scan -> usulan OCR (perlu .env; dicek di dashboard)
elif [[ -f "../data/raw/$P/factsheets/index.csv" ]]; then
  python3 fetch_factsheets.py --period "$P"
fi
python3 collect.py --period "$P"      # template + validasi ulang input terhadap funds.csv terbaru
python3 clean.py --period "$P"
python3 score.py --period "$P"
python3 report.py --period "$P"
python3 dashboard.py --period "$P"
