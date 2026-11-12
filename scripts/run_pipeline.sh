#!/usr/bin/env bash
# Jalankan seluruh pipeline untuk satu periode:
#   bash scripts/run_pipeline.sh 2026-10            # pakai data yang sudah ada
#   bash scripts/run_pipeline.sh 2026-10 --fetch    # + unduh snapshot Pasardana & fact sheet MI
set -euo pipefail
P="${1:?periode YYYY-MM}"; FETCH="${2:-}"
cd "$(dirname "$0")"
if [[ "$FETCH" == "--fetch" ]]; then
  python3 collect.py --period "$P" --fetch-snapshot
fi
python3 build_universe.py --period "$P"
if [[ "$FETCH" == "--fetch" ]]; then
  python3 fetch_factsheets.py --period "$P" --download
elif [[ -f "../data/raw/$P/factsheets/index.csv" ]]; then
  python3 fetch_factsheets.py --period "$P"
fi
python3 collect.py --period "$P"      # template + validasi input
python3 clean.py --period "$P"
python3 score.py --period "$P"
python3 report.py --period "$P"
