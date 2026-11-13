#!/usr/bin/env python3
"""Tahap 0b — fetch_mi_nav: ambil NAB historis langsung dari website Manajer Investasi (MI).

    python scripts/fetch_mi_nav.py --period 2026-10 [--mi batavia] [--delay 1.0]

Hanya MI yang website-nya menerbitkan NAB historis secara publik (sumber prioritas tertinggi:
fact sheet / website MI). Untuk setiap MI ada satu "adapter". Hasil:

    data/raw/<period>/mi_nav/<mi>/<kode>.json   respons mentah apa adanya (+ baris di manifest.csv)
    data/raw/<period>/nav/mi_<mi>.csv           fund_id,date,nav,source_url  (s.d. akhir periode)
    data/raw/<period>/fetch_data_gaps.csv       produk MI tsb. di universe yang tidak berhasil diambil

Pencocokan ke config/funds.csv: nama produk di situs MI (dinormalisasi) di antara produk MI tsb.,
lalu WAJIB lolos verifikasi: NAB situs pada tanggal snapshot Pasardana harus sama dengan NAB snapshot
(toleransi NAV_TOLERANCE). Yang tidak lolos tidak dipakai dan dicatat di fetch_data_gaps.csv.
Domain wajib ada di scoring.yaml -> sources.allowed_domains. Status per MI yang sudah dicek (2026-11-12):

    Batavia Prosperindo   bpam.co.id            OK  (NAB harian, endpoint JSON)
    Trimegah              trimegah-am.com       OK  (NAB harian tertanam di halaman detail produk)
    Syailendra            syailendracapital.com OK  (NAB harian tertanam di halaman produk)
    Panin                 panin-am.co.id        belum: NAB per tanggal lewat form ASP.NET (postback tidak berlaku)
    Sinarmas              sinarmas-am.co.id     belum: data dimuat JavaScript, endpoint belum ditemukan
    Danareksa (eks Mandiri) mandiri-investasi.co.id  HTTP 403 untuk akses otomatis -> tidak diambil
    Bahana, Eastspring, BNP Paribas             situs tidak merespons akses otomatis (timeout, 2026-11-12)
    Manulife, Sucorinvest                       HTTP 403 untuk akses otomatis -> tidak diambil
    BNP Paribas, Ashmore, Danareksa             tidak ada halaman NAB historis publik yang ditemukan
    Schroders                                   hanya fact sheet/dokumen, belum ada riwayat harga
"""
import argparse
import difflib
import hashlib
import html
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from urllib.parse import urljoin

import pandas as pd

from common import Ledger, domain_allowed, load_cfg, period_end, raw_dir, read_csv_if, read_funds

UA = "Mozilla/5.0 (compatible; fund-benchmark-research/0.1)"
NAV_TOLERANCE = 0.005          # selisih relatif maks. NAB situs MI vs snapshot Pasardana
SNAPSHOT_FILE = "pasardana_fundsearch_getall.json"


def norm(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", " ", str(name).lower())
    s = re.sub(r"\b(kelas a|reksa dana|rd)\b", " ", s)
    return " ".join(s.split())


def match_name(name, cands: pd.DataFrame):
    """fund_id dengan nama ternormalisasi sama, atau kemiripan >= 0.85 yang unik; selain itu None."""
    n = norm(name)
    exact = cands[cands["_n"] == n]
    if len(exact) == 1:
        return exact["fund_id"].iloc[0]
    scores = cands["_n"].map(lambda c: difflib.SequenceMatcher(None, n, c).ratio())
    top = scores.sort_values(ascending=False)
    if len(top) and top.iloc[0] >= 0.85 and (len(top) == 1 or top.iloc[0] - top.iloc[1] >= 0.05):
        return cands.loc[top.index[0], "fund_id"]
    return None


def load_snapshot(period):
    p = raw_dir(period) / SNAPSHOT_FILE
    if not p.exists():
        return {}
    return {f"PD{x['Id']}": (str(x.get("LastUpdate") or "")[:10], x.get("NetAssetValue"))
            for x in json.loads(p.read_text())}


class Fetcher:
    def __init__(self, cfg, delay):
        self.cfg, self.delay, self.last = cfg, delay, 0.0
        self.ctx = ssl.create_default_context()

    def get(self, url: str) -> bytes:
        if not domain_allowed(url, self.cfg):
            raise PermissionError(f"domain tidak ada di allowlist: {url}")
        wait = self.delay - (time.monotonic() - self.last)
        if wait > 0:
            time.sleep(wait)
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=60, context=self.ctx) as r:
                return r.read()
        finally:
            self.last = time.monotonic()


# --------------------------------------------------------------------------- adapters
class Batavia:
    """PT Batavia Prosperindo Aset Manajemen — bpam.co.id.

    Halaman produk (/product/<kategori>/<slug>) memuat nama (.banner-title) dan kode (.banner-subtitle);
    grafiknya membaca /nav/get_navs_json?code=<kode> -> {"data": [{"date", "value"}, ...]}.
    Catatan: (1) code kosong mengembalikan data produk default, jadi kode wajib terisi;
    (2) "Kode ISIN" di halaman produk sama untuk semua produk (bug situs, 2026-11-12) -> tidak dipakai.
    """
    key, mi_match, base = "batavia", "Batavia Prosperindo", "https://bpam.co.id"

    def products(self, f: Fetcher):
        page = f.get(self.base + "/produk").decode("utf-8", "replace")
        links = sorted(set(re.findall(r'href="((?:https://bpam\.co\.id)?/product/[a-z_]+/[^"/]+)"', page)))
        for href in links:
            url = urljoin(self.base, href)
            body = f.get(url).decode("utf-8", "replace")
            code = re.search(r'class="banner-subtitle"[^>]*>\s*([^<\s]+)\s*<', body)
            name = re.search(r'class="banner-title"[^>]*>\s*([^<]+?)\s*<', body)
            yield {"page_url": url, "code": code and code.group(1), "name": name and html.unescape(name.group(1))}

    def nav_url(self, p):
        return f"{self.base}/nav/get_navs_json?code={p['code']}"

    @staticmethod
    def parse(raw: bytes):
        rows = json.loads(raw)["data"]
        return [(r["date"][:10], float(r["value"])) for r in rows if r.get("value") not in (None, "")]


class Trimegah:
    """PT Trimegah Asset Management — trimegah-am.com.

    Daftar produk: /id/reksadana -> tautan /id/reksadana/detail/<KODE> (satu halaman per kelas unit).
    Halaman detail memuat nama di <title> dan NAB harian lengkap di argumen ke-4
    initReksadanaChart(..., {"ALL": {"labels": ["25 Apr 2019", ...], "data": [1000, ...]}, ...}).
    """
    key, mi_match, base = "trimegah", "Trimegah", "https://www.trimegah-am.com"

    def products(self, f: Fetcher):
        page = f.get(self.base + "/id/reksadana").decode("utf-8", "replace")
        links = sorted(set(re.findall(r'href="(https://www\.trimegah-am\.com/id/reksadana/detail/([A-Za-z0-9_-]+))"', page)))
        for url, code in links:
            raw = f.get(url)
            body = raw.decode("utf-8", "replace")
            name = re.search(r"<title>\s*([^<]+?)\s*</title>", body)
            yield {"page_url": url, "code": code, "name": name and html.unescape(name.group(1)), "raw": raw}

    def nav_url(self, p):
        return p["page_url"]

    @staticmethod
    def parse(raw: bytes):
        body = raw.decode("utf-8", "replace")
        i = body.find("initReksadanaChart(")
        j = body.find('{"ALL"', i)
        if i < 0 or j < 0:
            raise ValueError("grafik NAB tidak ditemukan di halaman")
        obj, _ = json.JSONDecoder().raw_decode(body[j:])
        a = obj["ALL"]
        return [(datetime.strptime(d, "%d %b %Y").date().isoformat(), float(v))
                for d, v in zip(a["labels"], a["data"]) if v not in (None, "")]


class Syailendra:
    """PT Syailendra Capital — syailendracapital.com.

    Daftar produk: /product -> halaman kategori /product/<kategori> -> /product/<kategori>/<slug>.
    Halaman produk memuat nama di <title> ('Nama (KODE) Kelas A | Syailendra Capital') dan NAB harian di
    `let dataMaster = [["YYYY-MM-DD", nab], ...];` (data grafik Highcharts).
    """
    key, mi_match, base = "syailendra", "Syailendra", "https://syailendracapital.com"

    def products(self, f: Fetcher):
        top = f.get(self.base + "/product").decode("utf-8", "replace")
        cats = sorted(set(re.findall(r'href="https://syailendracapital\.com/product/([a-z0-9-]+)"', top)))
        # Halaman kategori juga menampilkan satu produk (produk pertama kategori itu), dan daftar tautan produk
        # adalah menu situs yang sama di semua halaman -> kumpulkan keduanya, buang duplikat berdasarkan nama.
        pages, links = {}, set()
        for c in cats:
            url = f"{self.base}/product/{c}"
            pages[url] = (c, f.get(url))
            links |= set(re.findall(r'href="(https://syailendracapital\.com/product/[a-z0-9-]+/([a-z0-9-]+))"',
                                    pages[url][1].decode("utf-8", "replace")))
        for url, slug in sorted(links):
            if url not in pages:
                pages[url] = (slug, f.get(url))
        seen = set()
        for url, (code, raw) in pages.items():
            body = raw.decode("utf-8", "replace")
            t = re.search(r"<title>\s*([^<|]+?)\s*(?:\|[^<]*)?</title>", body)
            name = t and re.sub(r"\s*\([A-Z0-9-]{2,12}\)\s*", " ", html.unescape(t.group(1))).strip()
            if not name or name in seen or "dataMaster" not in body:
                continue
            seen.add(name)
            yield {"page_url": url, "code": code, "name": name, "raw": raw}

    def nav_url(self, p):
        return p["page_url"]

    @staticmethod
    def parse(raw: bytes):
        body = raw.decode("utf-8", "replace")
        m = re.search(r"let\s+dataMaster\s*=\s*(\[\[.*?\]\]);", body, re.S)
        if not m:
            raise ValueError("data NAB (dataMaster) tidak ditemukan di halaman")
        return [(d[:10], float(v)) for d, v in json.loads(m.group(1)) if v not in (None, "")]


ADAPTERS = {a.key: a for a in (Batavia(), Trimegah(), Syailendra())}


# --------------------------------------------------------------------------- main
def run_adapter(ad, period, f, funds, ledger, manifest, status):
    d = raw_dir(period)
    end = period_end(period).isoformat()
    mine = funds[funds["mi"].str.contains(ad.mi_match, case=False, na=False)].copy()
    mine["_n"] = mine["fund_name"].map(norm)
    snap = load_snapshot(period)
    got, rows, unmatched, rejected = set(), [], [], []
    try:
        products = list(ad.products(f))
    except (urllib.error.URLError, TimeoutError, PermissionError) as e:
        ledger.gap("*", "nav_history", f"{ad.key}: daftar produk gagal diambil: {e}", ad.base)
        status[ad.key] = f"gagal: {e}"
        return []
    for p in products:
        fid = match_name(p["name"], mine[~mine["fund_id"].isin(got)]) if p["name"] else None
        if not fid:
            unmatched.append(p["name"] or p["page_url"])
            continue
        if not p["code"]:
            ledger.gap(fid, "nav_history", f"{ad.key}: kode produk tidak ditemukan di halaman", p["page_url"])
            continue
        url = ad.nav_url(p)
        try:
            raw = p.get("raw") or f.get(url)   # adapter yang datanya ada di halaman produk sudah mengambilnya
            series = ad.parse(raw)
        except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
            ledger.gap(fid, "nav_history", f"{ad.key}: gagal mengambil/membaca NAB: {e}", url)
            continue
        # verifikasi pencocokan: NAB situs pada tanggal snapshot == NAB snapshot Pasardana
        s_date, s_nav = snap.get(fid, ("", None))
        site = dict(series)
        prior = [dt for dt in site if dt <= s_date] if s_date else []
        if not s_nav or not prior:
            rejected.append(p["name"])
            ledger.gap(fid, "nav_history", f"{ad.key}: '{p['name']}' tidak dapat diverifikasi (tidak ada NAB "
                       f"snapshot pembanding)", url)
            continue
        s_dt = max(prior)
        diff = abs(site[s_dt] / float(s_nav) - 1)
        if diff > NAV_TOLERANCE:
            rejected.append(p["name"])
            ledger.gap(fid, "nav_history", f"{ad.key}: '{p['name']}' ditolak — NAB situs {site[s_dt]} ({s_dt}) vs "
                       f"snapshot {s_nav} ({s_date}), selisih {diff:.2%}", url)
            continue
        out = d / "mi_nav" / ad.key / f"{p['code']}.{'json' if raw.lstrip()[:1] in (b'{', b'[') else 'html'}"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw)
        manifest.append(dict(file=str(out.relative_to(d)), source_url=url,
                             retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                             sha256=hashlib.sha256(raw).hexdigest(),
                             note=f"NAB historis {p['name']} ({fid}) dari website MI; halaman {p['page_url']}; "
                                  f"terverifikasi vs snapshot Pasardana {s_date} (selisih {diff:.3%})"))
        nonpos = [dt for dt, v in series if not v or v <= 0]   # mis. Batavia: baris NAB 0.0 (placeholder situs)
        if nonpos:
            ledger.gap(fid, "nav_history", f"{ad.key}: {len(nonpos)} baris NAB <= 0 dari situs dibuang "
                       f"({', '.join(nonpos[:3])}{'…' if len(nonpos) > 3 else ''})", url)
        kept = [(fid, dt, v, url) for dt, v in series if dt <= end and v and v > 0]
        if not kept:
            ledger.gap(fid, "nav_history", f"{ad.key}: tidak ada NAB s.d. {end}", url)
            continue
        rows += kept
        got.add(fid)
    flagged = {g["fund_id"] for g in ledger.gaps}
    for _, r in mine[~mine["fund_id"].isin(got | flagged)].iterrows():
        ledger.gap(r["fund_id"], "nav_history",
                   f"{ad.key}: tidak ditemukan di daftar produk ritel website MI", ad.base + "/produk")
    status[ad.key] = {"produk_situs": len(products), "dipakai": len(got), "universe_mi": len(mine),
                      "nama_tidak_cocok": unmatched, "ditolak_verifikasi": rejected, "baris_nab": len(rows)}
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--mi", choices=sorted(ADAPTERS), action="append", help="default: semua adapter")
    ap.add_argument("--delay", type=float, default=1.0, help="jeda antar-request (detik)")
    args = ap.parse_args()
    cfg = load_cfg()
    funds = read_funds()
    d = raw_dir(args.period)
    f, ledger, manifest, status = Fetcher(cfg, args.delay), Ledger(), [], {}
    for key in args.mi or sorted(ADAPTERS):
        ad = ADAPTERS[key]
        rows = run_adapter(ad, args.period, f, funds, ledger, manifest, status)
        dst = d / "nav" / f"mi_{key}.csv"
        if rows:
            dst.parent.mkdir(parents=True, exist_ok=True)
            pd.DataFrame(rows, columns=["fund_id", "date", "nav", "source_url"]).to_csv(dst, index=False)
        print(f"{key}: {json.dumps(status[key], ensure_ascii=False)}")
    if manifest:
        man = d / "manifest.csv"
        old = read_csv_if(man)
        new = pd.DataFrame(manifest)
        allm = pd.concat([old, new]) if old is not None else new
        allm.drop_duplicates("file", keep="last").to_csv(man, index=False)
    pd.DataFrame(ledger.gaps, columns=["fund_id", "field", "reason", "sources_tried"]).to_csv(
        d / "fetch_data_gaps.csv", index=False)
    (d / "fetch_mi_nav_status.json").write_text(json.dumps(status, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
