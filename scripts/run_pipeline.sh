#!/usr/bin/env bash
# Jalankan seluruh pipeline untuk satu periode: bash scripts/run_pipeline.sh 2026-10 [--fetch-snapshot]
set -euo pipefail
P="${1:?periode YYYY-MM}"; shift || true
cd "$(dirname "$0")"
python3 collect.py --period "$P" "$@"
python3 build_universe.py --period "$P"
python3 fetch_mi_nav.py --period "$P"   # NAB historis dari website MI (adapter per MI)
python3 fetch_market.py --period "$P"   # RF_USD dari US Treasury (CSV resmi)
python3 collect.py --period "$P"      # validasi ulang input terhadap funds.csv terbaru
python3 clean.py --period "$P"
python3 score.py --period "$P"
python3 report.py --period "$P"
python3 dashboard.py --period "$P"
