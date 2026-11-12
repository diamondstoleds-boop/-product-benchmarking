#!/usr/bin/env python3
"""Tahap 0c — fetch_market: unduh seri pasar dari sumber resmi yang menyediakan file unduhan publik.

    python scripts/fetch_market.py --period 2026-10 [--years 6]

Seri yang diambil:
    RF_USD   US T-bill 3 bulan, kolom "13 WEEKS COUPON EQUIVALENT" (% p.a.) dari file CSV resmi
             "Daily Treasury Bill Rates" di home.treasury.gov (data pemerintah AS, public domain).

    RF_IDR   yield SPN 3 bulan = "Yield rata-rata tertimbang yang dimenangkan" seri SPN03xxxxxx pada
             pengumuman resmi Hasil Lelang Surat Utang Negara DJPPR Kemenkeu (API publik situs DJPPR:
             api-djppr.kemenkeu.go.id/web/api/v1/page?url=hasillelangsuratutangnegarapadahari<hari>,tanggal<d><bulan><yyyy>).
             Nilai bulanan = lelang SPN03 terakhir s.d. akhir bulan (bulan tanpa lelang SPN03: nilai terakhir
             dibawa ke depan, source_url tetap halaman lelangnya). Lelang dicari tiap hari Selasa; bila satu
             bulan tidak ada SPN03, hari kerja lain di bulan itu ikut dicoba.

Belum otomatis (isi manual ke data/raw/<period>/market.csv dari sumber resmi):
    IHSG     idx.co.id menolak akses otomatis (HTTP 403)

Hasil:
    data/raw/<period>/market_raw/treasury/daily_treasury_bill_rates_<tahun>.csv   file mentah apa adanya
    data/raw/<period>/market/rf_usd.csv                                           series,date,value,source_url
    data/raw/<period>/market_raw/djppr/<slug>.json      halaman hasil lelang DJPPR apa adanya
    data/raw/<period>/market/rf_idr.csv                 series,date,value,source_url (akhir bulan)
    manifest.csv (sha256), fetch_market_status.json
"""
import argparse
import calendar
import hashlib
import html
import io
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from common import domain_allowed, load_cfg, period_end, raw_dir, read_csv_if

UA = "Mozilla/5.0 (compatible; fund-benchmark-research/0.1)"
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                "daily-treasury-rates.csv/{year}/all?type=daily_treasury_bill_rates"
                "&field_tdr_date_value={year}&page&_format=csv")
TBILL_COL = "13 WEEKS COUPON EQUIVALENT"
DJPPR_API = "https://api-djppr.kemenkeu.go.id/web/api/v1/page?url="
DJPPR_PAGE = "https://djppr.kemenkeu.go.id/"
HARI = ["senin", "selasa", "rabu", "kamis", "jumat"]
BULAN_ID = ["januari", "februari", "maret", "april", "mei", "juni", "juli", "agustus", "september", "oktober",
            "november", "desember"]
YIELD_ROW = re.compile(r"yield\s+rata-rata\s+tertimbang", re.I)


def get(url, cfg):
    if not domain_allowed(url, cfg):
        raise PermissionError(f"domain tidak ada di allowlist: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60, context=ssl.create_default_context()) as r:
        return r.read()


def parse_treasury(raw: bytes, url: str) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(raw))
    if TBILL_COL not in df.columns:
        raise ValueError(f"kolom '{TBILL_COL}' tidak ada; kolom: {list(df.columns)[:6]}…")
    out = pd.DataFrame({"series": "RF_USD",
                        "date": pd.to_datetime(df["Date"], format="%m/%d/%Y").dt.date.astype(str),
                        "value": pd.to_numeric(df[TBILL_COL], errors="coerce"),
                        "source_url": url})
    return out.dropna(subset=["value"])


# ----------------------------------------------------------------------------- RF_IDR (DJPPR)
def djppr_slug(d: date) -> str:
    return f"hasillelangsuratutangnegarapadahari{HARI[d.weekday()]},tanggal{d.day}{BULAN_ID[d.month - 1]}{d.year}"


def parse_djppr(raw: bytes) -> dict:
    """Halaman hasil lelang SUN -> {seri: yield % p.a.} dari baris 'Yield rata-rata tertimbang yang dimenangkan'.
    Tabel bisa terpecah (header seri di satu baris, nilai di baris lain); nilai disejajarkan dengan header seri."""
    d = json.loads(raw)
    data = d.get("Data") or {}
    blob = data.get("PageContentLive") or ""
    try:
        blob = json.dumps(json.loads(blob), ensure_ascii=False)
    except (TypeError, ValueError):
        pass
    konten = " ".join(json.loads('"' + m + '"') for m in re.findall(r'"@Konten":\s*"(.*?)(?<!\\)"', blob, re.S)) or blob
    out, header = {}, []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", konten, re.S | re.I):
        cells = [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        series = [c for c in cells if re.fullmatch(r"(SPN|FR|PBS|SPNS|ORI|SR|VR)[A-Z0-9]*", c)]
        if series and len(series) >= len(cells) - 1:
            header = series
            continue
        if cells and YIELD_ROW.search(cells[0]) and header:
            for ser, v in zip(header, cells[1:]):
                m = re.search(r"(-?\d+(?:[.,]\d+)?)\s*%", v)
                if m:
                    out[ser] = float(m.group(1).replace(".", "").replace(",", ".")) if "," in m.group(1) \
                        else float(m.group(1))
    return out


def fetch_rf_idr(period, cfg, years, manifest, status, delay=0.5):
    """Kumpulkan yield SPN03 per lelang lalu bentuk seri akhir bulan. Halaman yang sudah pernah diunduh
    (folder market_raw/djppr periode mana pun) dipakai ulang; tanggal tanpa lelang dicatat di _tanpa_lelang.txt."""
    d = raw_dir(period)
    end = period_end(period)
    out_dir = d / "market_raw" / "djppr"
    out_dir.mkdir(parents=True, exist_ok=True)
    cache = {p.stem: p for p in sorted(d.parent.glob("*/market_raw/djppr/*.json"))}
    misses = set()
    for p in d.parent.glob("*/market_raw/djppr/_tanpa_lelang.txt"):
        misses |= set(p.read_text().split())
    start = date(end.year - years + 1, 1, 1)
    auctions, tried, new_miss = {}, set(), set()

    def try_day(day):
        slug = djppr_slug(day)
        if slug in tried:
            return
        tried.add(slug)
        if slug in misses and (end - day).days > 14:
            return
        if slug in cache:
            raw = cache[slug].read_bytes()
        else:
            try:
                raw = get(DJPPR_API + slug, cfg)
                time.sleep(delay)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    new_miss.add(slug)
                    return
                raise
        # API DJPPR menjawab halaman yang tidak ada dengan HTTP 200 + Title "404" -> hanya judul "Hasil Lelang" yang sah
        if "hasil lelang" not in str((json.loads(raw).get("Data") or {}).get("Title") or "").lower():
            new_miss.add(slug)
            return
        y = {k: v for k, v in parse_djppr(raw).items() if k.startswith("SPN03")}
        f = out_dir / f"{slug}.json"
        if not f.exists():
            f.write_bytes(raw)
        manifest.append(dict(file=str(f.relative_to(d)), source_url=DJPPR_PAGE + slug,
                             retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                             sha256=hashlib.sha256(raw).hexdigest(),
                             note="Hasil lelang SUN DJPPR (API " + DJPPR_API + slug + "); RF_IDR = yield rata-rata "
                                  "tertimbang dimenangkan SPN03: " + (", ".join(f"{k} {v}%" for k, v in y.items()) or "tidak ada SPN03")))
        if y:
            auctions[day] = (sum(y.values()) / len(y), DJPPR_PAGE + slug, ", ".join(y))

    day = start + timedelta(days=(1 - start.weekday()) % 7)          # Selasa pertama
    while day <= end:
        try_day(day)
        day += timedelta(days=7)
    # bulan tanpa lelang SPN03 pada hari Selasa -> coba hari kerja lain di bulan itu
    m = date(start.year, start.month, 1)
    while m <= end:
        if not any(a.year == m.year and a.month == m.month for a in auctions):
            last = min(date(m.year, m.month, calendar.monthrange(m.year, m.month)[1]), end)
            dd = m
            while dd <= last:
                if dd.weekday() < 5:
                    try_day(dd)
                dd += timedelta(days=1)
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    if new_miss:
        (out_dir / "_tanpa_lelang.txt").write_text("\n".join(sorted(misses | new_miss)) + "\n")
    if not auctions:
        return None
    rows, carried = [], 0
    m = date(start.year, start.month, 1)
    while m <= end:
        me = min(date(m.year, m.month, calendar.monthrange(m.year, m.month)[1]), end)
        prior = [a for a in auctions if a <= me]
        if prior:
            a = max(prior)
            carried += (a.year, a.month) != (m.year, m.month)
            rows.append(("RF_IDR", me.isoformat(), round(auctions[a][0], 5), auctions[a][1]))
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    status["RF_IDR"] = {"lelang_spn03": len(auctions), "bulan": len(rows), "bulan_dibawa_ke_depan": carried,
                        "rentang": f"{rows[0][1]} s.d. {rows[-1][1]}" if rows else ""}
    return pd.DataFrame(rows, columns=["series", "date", "value", "source_url"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--years", type=int, default=6, help="jumlah tahun kalender ke belakang (default 6)")
    args = ap.parse_args()
    cfg, d = load_cfg(), raw_dir(args.period)
    end = period_end(args.period)
    status, manifest, frames = {"RF_USD": {}}, [], []
    for year in range(end.year - args.years + 1, end.year + 1):
        url = TREASURY_URL.format(year=year)
        try:
            raw = get(url, cfg)
            frames.append(parse_treasury(raw, url))
        except (urllib.error.URLError, TimeoutError, PermissionError, ValueError) as e:
            status["RF_USD"][str(year)] = f"gagal: {e}"
            continue
        f = d / "market_raw" / "treasury" / f"daily_treasury_bill_rates_{year}.csv"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
        manifest.append(dict(file=str(f.relative_to(d)), source_url=url,
                             retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                             sha256=hashlib.sha256(raw).hexdigest(),
                             note=f"US Treasury Daily Treasury Bill Rates {year}; RF_USD = {TBILL_COL}"))
        status["RF_USD"][str(year)] = f"{len(frames[-1])} baris"
        time.sleep(1)
    gaps = []
    if frames:
        rf = pd.concat(frames).query("date <= @end.isoformat()").sort_values("date")
        (d / "market").mkdir(parents=True, exist_ok=True)
        rf.to_csv(d / "market" / "rf_usd.csv", index=False)
        status["RF_USD"]["rentang"] = f"{rf['date'].min()} s.d. {rf['date'].max()}"
    else:
        gaps.append(dict(fund_id="*", field="RF_USD", reason="Unduhan US Treasury gagal untuk semua tahun",
                         sources_tried="home.treasury.gov"))
    if manifest:
        man = d / "manifest.csv"
        old = read_csv_if(man)
        allm = pd.concat([old, pd.DataFrame(manifest)]) if old is not None else pd.DataFrame(manifest)
        allm.drop_duplicates("file", keep="last").to_csv(man, index=False)
    if gaps:
        p = d / "fetch_data_gaps.csv"
        old = read_csv_if(p)
        pd.concat([old, pd.DataFrame(gaps)] if old is not None else [pd.DataFrame(gaps)]).drop_duplicates().to_csv(p, index=False)
    try:
        rf_idr = fetch_rf_idr(args.period, cfg, args.years, manifest, status)
    except (urllib.error.URLError, TimeoutError, PermissionError, ValueError) as e:
        rf_idr, status["RF_IDR"] = None, f"gagal: {e}"
    if rf_idr is not None and len(rf_idr):
        (d / "market").mkdir(parents=True, exist_ok=True)
        rf_idr.to_csv(d / "market" / "rf_idr.csv", index=False)
    else:
        gaps.append(dict(fund_id="*", field="RF_IDR", reason="Hasil lelang SPN03 DJPPR tidak berhasil diambil",
                         sources_tried="api-djppr.kemenkeu.go.id"))
    if manifest:
        man = d / "manifest.csv"
        old = read_csv_if(man)
        allm = pd.concat([old, pd.DataFrame(manifest)]) if old is not None else pd.DataFrame(manifest)
        allm.drop_duplicates("file", keep="last").to_csv(man, index=False)
    (d / "fetch_market_status.json").write_text(json.dumps(status, indent=2, ensure_ascii=False))
    print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()
