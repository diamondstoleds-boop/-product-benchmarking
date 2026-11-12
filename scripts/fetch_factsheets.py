#!/usr/bin/env python3
"""Unduh & ekstrak fund fact sheet (PDF) -> data/raw/<period>/factsheet.csv

    # unduh dari URL di config/factsheet_sources.csv lalu ekstrak
    python scripts/fetch_factsheets.py --period 2026-10 --download

    # hanya ekstrak PDF yang sudah ada (mis. diunduh manual / dikirim MI via email):
    #   taruh di data/raw/<period>/factsheets/<fund_id>.pdf dan isi index.csv
    #   (fund_id,file,source_url) -> source_url wajib URL resmi fact sheet tsb.
    python scripts/fetch_factsheets.py --period 2026-10

    # URL khusus periode (mis. salinan SMBCI yang path-nya berubah tiap bulan) menggantikan URL default:
    #   data/raw/<period>/factsheets/url_override.csv  (fund_id,factsheet_url,note)

    # PDF hasil scan (tanpa teks) dibaca LLM; hasilnya menunggu cek manual di dashboard:
    python scripts/fetch_factsheets.py --period 2026-10 --download --ocr

Aturan:
- Hanya domain di allowlist (config/scoring.yaml) yang diunduh/diterima sebagai source_url.
- Fact sheet yang posisinya bukan bulan <period> tidak dipakai (dicatat di data gaps).
- Nilai diekstrak dengan pola teks; setiap nilai disimpan bersama potongan teks aslinya di
  factsheets/extraction_log.csv untuk diperiksa. Pola yang tidak cocok = NA (tidak ditebak).
- Return dari fact sheet (fs_ret_*) hanya untuk REKONSILIASI; metrik kinerja tetap dihitung dari NAB.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import hashlib
import re
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from common import ROOT, domain_allowed, load_cfg, raw_dir, read_csv_if

BULAN = {"januari": 1, "februari": 2, "maret": 3, "april": 4, "mei": 5, "juni": 6, "juli": 7,
         "agustus": 8, "september": 9, "oktober": 10, "november": 11, "desember": 12,
         "january": 1, "february": 2, "march": 3, "may": 5, "june": 6, "july": 7, "august": 8,
         "october": 10, "december": 12, "agu": 8, "okt": 10, "des": 12, "mar": 3, "jan": 1,
         "feb": 2, "apr": 4, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}
MULT = {"triliun": 1e12, "trillion": 1e12, "tn": 1e12, "miliar": 1e9, "milyar": 1e9, "billion": 1e9,
        "bn": 1e9, "juta": 1e6, "million": 1e6, "mn": 1e6, "jt": 1e6}
NUM = r"-?\d[\d.,]*"


# ----------------------------------------------------------------------------- parsing helpers
def to_float(s: str) -> float | None:
    """Angka format Indonesia/Inggris: '966,714,447,793.31', '2,00', '1.234,5', '42625.04'."""
    s = s.strip().replace(" ", "")
    if not re.search(r"\d", s):
        return None
    neg = s.startswith("-")
    s = s.lstrip("-")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        s = s.replace(",", ".") if len(parts) == 2 and len(parts[1]) <= 2 else s.replace(",", "")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    elif "." in s and len(s.split(".")[1]) == 3 and len(s.split(".")[0]) <= 3 and False:
        pass
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


AS_OF_LABEL = r"(?:as\s+of|as\s+at|data\s+per|per\s+tanggal|posisi|semua\s+data\s+per|data\s+as\s+of)"


def find_as_of(text: str):
    """Tanggal posisi data. Utamakan frasa eksplisit ('All data expressed as of 30 October 2026',
    'Semua data per 28 Mei 2025') agar tidak tertukar dengan 'Issue Date' / tanggal cetak."""
    for m in re.finditer(AS_OF_LABEL + r"\s*:?\s*(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})\b", text, flags=re.I):
        if m.group(2).lower() in BULAN:
            d, mo, y = int(m.group(1)), BULAN[m.group(2).lower()], int(m.group(3))
            return f"{y:04d}-{mo:02d}-{d:02d}", m.group(0)
    m = re.search(AS_OF_LABEL + r"\s*:?\s*(\d{1,2})[./-](\d{1,2})[./-](20\d{2})\b", text, flags=re.I)
    if m and 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(1)) <= 31:   # 'Per tanggal 31.07.2026' (Ashmore)
        return f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-{int(m.group(1)):02d}", m.group(0)
    for ln in text.splitlines()[:10]:   # baris judul 'Juli 2026 Reksa Dana ...' (Manulife) -> akhir bulan itu
        m = re.match(r"\s*([A-Za-z]+)\s+(20\d{2})\b", ln)
        if m and m.group(1).lower() in BULAN:
            mo, y = BULAN[m.group(1).lower()], int(m.group(2))
            return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}", m.group(0)
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})\b", text)
    if m and m.group(2).lower() in BULAN:
        d, mo, y = int(m.group(1)), BULAN[m.group(2).lower()], int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", m.group(0)
    m = re.search(r"\b([A-Za-z]+)\s+(20\d{2})\b", text)
    if m and m.group(1).lower() in BULAN:
        mo, y = BULAN[m.group(1).lower()], int(m.group(2))
        return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}", m.group(0)
    return None, ""


def after(text: str, labels: str, pattern: str, window: int = 220, prefer: str | None = None):
    """Cari nilai `pattern` dalam `window` karakter setelah label pertama yang cocok.
    Bila `prefer` diberikan, kecocokan yang mengandung `prefer` diutamakan."""
    for lm in re.finditer(labels, text, flags=re.I):
        seg = text[lm.end(): lm.end() + window]
        hits = list(re.finditer(pattern, seg, flags=re.I))
        if not hits:
            continue
        if prefer:
            pref = [h for h in hits if re.search(prefer, h.group(0), flags=re.I)]
            if pref:
                hits = pref
        h = hits[0]
        snippet = (lm.group(0) + " … " + seg[max(0, h.start() - 30): h.end() + 10]).replace("\n", " ")
        return h, snippet
    return None, ""


def parse_amount(m) -> float | None:
    v = to_float(m.group("num"))
    if v is None:
        return None
    unit = (m.groupdict().get("unit") or "").lower()
    return v * MULT.get(unit, 1)


def holdings_percents(text: str):
    sec = re.search(r"(Kepemilikan Terbesar|Efek Terbesar|Top\s*(10|Ten|5|Five)?\s*Holdings|"
                    r"10 Efek|Portofolio Terbesar|Komposisi Portofolio Terbesar)", text, flags=re.I)
    if not sec:
        return [], ""
    seg = text[sec.end(): sec.end() + 1500]
    end = re.search(r"\n\s*(Kinerja|Performance|Grafik|Risiko|Tolok)", seg)
    seg = seg[: end.start()] if end else seg
    items = re.findall(r"(?:^|\s)(\d{1,2})\s*\.\s*([A-Za-z(][^%\n]{2,90}?)\s(\d{1,2}[.,]\d{1,2})\s*%", seg)
    seen, out = set(), []
    for no, name, pct in items:
        k = int(no)
        if 1 <= k <= 10 and k not in seen:
            seen.add(k)
            out.append((k, name.strip(), to_float(pct)))
    out.sort()
    return out, sec.group(0)


def returns_rows(text: str):
    """Baris tabel kinerja: header berisi '1 Tahun'/'1 Year', lalu baris produk & tolok ukur."""
    lines = text.splitlines()
    for i, ln in enumerate(lines):
        if re.search(r"1\s*(Tahun|Year|Thn|Y)\b", ln, re.I) and re.search(r"3\s*(Tahun|Year|Thn|Y)\b", ln, re.I):
            # (?![a-z]) bukan \b: header bisa menempel tanpa spasi, mis. '1 Month3 Month6 Month' (Schroders)
            cols = re.findall(r"(YTD|\d+\s*(?:Bulan|Bln|Month|Mo|M|Tahun|Thn|Year|Y)(?![a-z])|Sejak\s+Peluncuran|"
                              r"Since\s+Inception|Sejak\s+Awal|\bSI\b)", ln, re.I)
            keys = []
            for c in cols:
                c = c.lower()
                n = re.match(r"(\d+)", c)
                if c == "ytd":
                    keys.append("ytd")
                elif "sejak" in c or "since" in c or c == "si":
                    keys.append("si")
                elif re.search(r"tahun|thn|year|y$", c):
                    keys.append(f"{n.group(1)}y")
                else:
                    keys.append(f"{n.group(1)}m")
            rows = []
            for nxt in lines[i + 1: i + 8]:
                pcts = re.findall(r"(-?\d+[.,]\d+)\s*%", nxt)
                if len(pcts) >= len(keys) - 1 and len(pcts) >= 3:
                    row = dict(zip(keys, (to_float(p) for p in pcts[: len(keys)])))
                    rows.append((row, nxt.strip(), bool(re.search(r"tolok|benchmark|acuan", nxt, re.I))))
            if not rows:
                return None, None
            # Baris produk = baris tanpa kata 'benchmark'; bila semua baris memuatnya (tata letak dua kolom
            # menempelkan label kolom sebelah, mis. 'Benchmark Schroder Dana Likuid ...'), pakai urutan:
            # baris pertama = produk, kedua = tolok ukur.
            plain = [r for r in rows if not r[2]]
            marked = [r for r in rows if r[2]]
            if plain:
                fund, bench = plain[0], (marked[0] if marked else None)
            else:
                fund, bench = rows[0], (rows[1] if len(rows) > 1 else None)
            return (fund[0], fund[1]), ((bench[0], bench[1]) if bench else None)
    return None, None


RATING = r"(?:id|i)?(?:AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?)(?:\(sy\))?"


def parse_factsheet(text: str, currency: str | None = None):
    """Kembalikan list (field, value, snippet). Hanya nilai yang ditemukan pola."""
    out = []
    as_of, snip = find_as_of(text)
    out.append(("_as_of", as_of, snip))

    amt = (r"(?P<ccy>Rp\.?|IDR|USD|US\$)\s*(?P<num>\d[\d.,]*)\s*(?P<unit>triliun|trillion|miliar|milyar|"
           r"billion|juta|million|tn|bn|mn|jt)?")
    # AUM produk: label spesifik reksa dana dulu; "total dana kelolaan" di profil MI = AUM MI
    for lab in (r"(Total\s+Nilai\s+Aktiva\s+Bersih|Nilai\s+Aktiva\s+Bersih\s*\(NAB\)|Total\s+NAB\b)",
                r"(Fund\s+Size|Total\s+AUM\s+Reksa\s+Dana|AUM\s+Reksa\s+Dana|Dana\s+Kelolaan\s+Reksa\s+Dana)"):
        m, s = after(text, lab, amt, window=120)
        if m:
            out.append(("aum", parse_amount(m), s))
            break
    m, s = after(text, r"total\s+dana\s+kelolaan(?!\s+reksa)", amt, window=40)
    if m:
        out.append(("mi_total_aum_fs", parse_amount(m), s))

    nav_lab = r"(NAB\s*/\s*Unit|NAB\s+per\s+Unit|NAV\s*/\s*Unit|NAV\s+per\s+Unit)"
    m, s = after(text, nav_lab, r"(?:^|\n)[ \t]*(?P<num>\d[\d.,]*\d)[ \t]*(?=\n)", window=300)  # angka di baris sendiri
    if not m:
        m, s = after(text, nav_lab, r"(?P<num>\d[\d.,]*\d)", window=80)
    if m:
        out.append(("nav_last", to_float(m.group("num")), s))
    m, s = after(text, r"(Jumlah\s+O\w*standing\s+Unit|Unit\s+Beredar|Jumlah\s+Unit\s+Penyertaan\s+Beredar|"
                       r"Outstanding\s+Units?)", r"(?P<num>\d{1,3}(?:[.,]\d{3})+(?:[.,]\d+)?)", window=260)
    if m:
        out.append(("units", to_float(m.group("num")), s))

    # Fee wajib berkualifikasi (Maks./per tahun/dari nilai transaksi/p.a.) agar tidak tertukar dengan
    # persentase efek di kolom sebelahnya. "N/A"/"Tidak ada"/"Nihil" tepat setelah label = 0 (tidak dikenakan).
    qual = (r"(?:(?:Maks\.?|Maksimum|Max\.?|Maximum|Up\s+to|Sampai\s+dengan)\s*(?P<num>\d{1,2}(?:[.,]\d{1,2})?)\s*%"
            r"|(?P<num2>\d{1,2}(?:[.,]\d{1,2})?)\s*%\s*(?:per\s+tahun|p\.?a\.?|dari\s+nilai|of\s+(?:the\s+)?transaction))")
    for fld, lab in (("mgmt_fee", r"(Biaya\s+Manajemen|Imbalan\s+Jasa\s+Manajer\s+Investasi|Management\s+Fee)"),
                     ("subscription_fee", r"(Biaya\s+Pembelian|Subscription\s+Fee)"),
                     ("redemption_fee", r"(Biaya\s+Penjualan\s+Kembali|Redemption\s+Fee)"),
                     ("total_expense", r"(Total\s+Expense\s+Ratio|Rasio\s+Total\s+Biaya|\bTER\b)")):
        m, s = after(text, lab, qual, window=200)
        na = None
        lm = re.search(lab, text, flags=re.I)
        if lm and fld != "total_expense":
            seg = text[lm.end(): lm.end() + 160]
            nxt = re.search(r"Biaya|Fee\b|Kinerja", seg, flags=re.I)   # berhenti di label berikutnya
            seg = seg[: nxt.start()] if nxt else seg
            na = re.search(r"(?:^|\s)(N/A|Tidak\s+Ada|Nihil|Tidak\s+dikenakan)\b", seg, flags=re.I)
            s_na = (lm.group(0) + " … " + seg[max(0, na.start() - 30): na.end()]).replace("\n", " ") if na else ""
        if m and not na:
            out.append((fld, to_float(m.group("num") or m.group("num2")), s))
        elif na:
            out.append((fld, 0.0, s_na + " [N/A → 0, tidak dikenakan]"))

    for fld, lab in (("equity_alloc", r"\b(Saham|Ekuitas|Equity|Equities)"),
                     ("bond_alloc", r"\b(Obligasi|Efek\s+Bersifat\s+Utang|Pendapatan\s+Tetap|Sukuk|Fixed\s+Income|Bonds?)"),
                     ("mm_alloc", r"\b(Pasar\s+Uang|Money\s+Market|Kas\s+dan\s+Setara\s+Kas|Cash)")):
        # alokasi aktual: angka berdesimal tepat setelah label, bukan rentang kebijakan (0%-20%)
        m = re.search(lab + r"\s+(\d{1,3}[.,]\d{1,2})\s*%(?!\s*-)", text, flags=re.I)
        if m:
            out.append((fld, to_float(m.group(2)), m.group(0)))
    pct = r"\s+(\d{1,3}[.,]\d{1,2})\s*%(?!\s*-)"
    g = re.search(r"\b(Obligasi\s+Pemerintah|Obligasi\s+Negara|Surat\s+Berharga\s+Negara|SBN|Sukuk\s+Negara|"
                  r"Government\s+Bonds?)" + pct, text, flags=re.I)
    c = re.search(r"\b(Obligasi\s+Korporasi|Sukuk\s+Korporasi|Corporate\s+Bonds?)" + pct, text, flags=re.I)
    if g:
        out.append(("govt_share", to_float(g.group(2)), g.group(0)))
    if c:
        out.append(("corp_share", to_float(c.group(2)), c.group(0)))
    if (g or c) and not any(f == "bond_alloc" for f, _, _ in out):
        tot = sum(to_float(x.group(2)) for x in (g, c) if x)
        out.append(("bond_alloc", round(tot, 2), " + ".join(x.group(0) for x in (g, c) if x)))

    m, s = after(text, r"(Yield\s+to\s+Maturity|YTM|Imbal\s+Hasil\s+Hingga\s+Jatuh\s+Tempo)",
                 r"(?P<num>\d{1,2}[.,]\d{1,3})\s*%", window=80)
    if m:
        out.append(("portfolio_ytm", to_float(m.group("num")), s))
    m, s = after(text, r"(Modified\s+Duration|Durasi\s+Modifikasi|Durasi\s+Portofolio|Portfolio\s+Duration|Duration)",
                 r"(?P<num>\d{1,2}[.,]\d{1,3})", window=60)
    if m:
        out.append(("modified_duration", to_float(m.group("num")), s))
    m, s = after(text, r"(Average\s+(Credit\s+)?Rating|Rata-?rata\s+Peringkat|Peringkat\s+Rata-?rata)",
                 rf"(?P<num>{RATING})", window=60)
    if m:
        out.append(("avg_credit_rating", m.group("num"), s))

    hold, lab = holdings_percents(text)
    if hold:
        pcts = [p for _, _, p in hold if p is not None]
        out.append(("top10_concentration", round(sum(pcts[:10]), 2),
                    f"{lab}: " + "; ".join(f"{k}. {n[:30]} {p}%" for k, n, p in hold)))
        out.append(("top5_placement_conc", round(sum(sorted(pcts, reverse=True)[:5]), 2),
                    f"{lab}: 5 terbesar dari {len(pcts)} efek yang dipublikasikan"))

    fund, bench = returns_rows(text)
    if fund:
        row, line = fund
        for k, fld in (("1y", "fs_ret_1y"), ("3y", "fs_ret_3y_cum"), ("5y", "fs_ret_5y_cum")):
            if row.get(k) is not None:
                out.append((fld, row[k], line))
    if bench:
        row, line = bench
        for k, fld in (("1y", "benchmark_ret_1y"), ("3y", "benchmark_ret_3y_cum")):
            if row.get(k) is not None:
                out.append((fld, row[k], line))
    bname = None
    for m in re.finditer(r"(Tolok\s+Ukur|Benchmark)[ \t]*(?:\*[ \t]*)?:[ \t]*([^\n]{5,120})", text, flags=re.I):
        if not re.search(r"\d+[.,]\d+\s*%", m.group(2)):
            bname = (m.group(2).strip(" *:"), m.group(0))
            break
    if bname is None:  # gaya catatan kaki: "* Kinerja IHSG BEI"
        m = re.search(r"^\*[ \t]*(Kinerja[ \t]+[^\n]{3,60}?)(?:[ \t]{2,}|[ \t]+Risiko|$)", text, flags=re.M)
        if m:
            bname = (m.group(1).strip(), m.group(0))
    if bname:
        out.append(("benchmark_name", bname[0], bname[1]))
    return out


SCANNED_MIN_CHARS = 200   # PDF dengan teks lebih sedikit dari ini dianggap hasil scan (gambar)
OCR_PENDING_COLS = ["fund_id", "field", "value", "confidence", "evidence", "source_url", "as_of_date", "file",
                    "model", "ocr_at"]


def ocr_scanned(period, fund_id, path: Path, url: str, sha: str, gaps) -> list[dict]:
    """PDF hasil scan -> OCR LLM (konfigurasi .env, sama dengan uploader dashboard).
    Hasil hanya USULAN: ditulis ke factsheets/ocr_pending.csv untuk dicek di dashboard, BUKAN ke factsheet.csv.
    Keluaran mentah disimpan di factsheets/<fund_id>.ocr.json; file yang sama (sha256) tidak di-OCR ulang."""
    import json
    import factsheet_server as fsrv
    audit = path.with_name(f"{fund_id}.ocr.json")
    log = json.loads(audit.read_text()) if audit.exists() else {}
    if log.get("sha256") == sha and log.get("ocr"):
        out = log["ocr"]
    else:
        fsrv.load_env()
        if not fsrv.llm_ready():
            gaps.append((fund_id, "factsheet", "PDF hasil scan; LLM belum dikonfigurasi (.env) untuk OCR", url))
            return []
        try:
            out = fsrv.run_ocr(path.read_bytes(), "application/pdf")
        except fsrv.OcrError as e:
            gaps.append((fund_id, "factsheet", f"OCR gagal: {e}", url))
            return []
        log = {"sha256": sha, "source_url": url, "ocr_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "ocr": out}
        audit.write_text(json.dumps(log, indent=1, ensure_ascii=False))
    as_of = out.get("as_of_date") or ""
    if not as_of:
        gaps.append((fund_id, "factsheet", "OCR: tanggal posisi fact sheet tidak terbaca", url))
        return []
    if not as_of.startswith(period):
        gaps.append((fund_id, "factsheet", f"Fact sheet (scan) berposisi {as_of}, bukan {period} — tidak dipakai", url))
        return []
    rows = []
    for f in out.get("fields", []):
        try:
            val = fsrv.normalize_value(f["field"], f["value"])
        except fsrv.InputError as e:
            gaps.append((fund_id, f.get("field", "?"), f"OCR: nilai tidak valid ({e})", url))
            continue
        rows.append(dict(fund_id=fund_id, field=f["field"], value=val, confidence=f.get("confidence", ""),
                         evidence=str(f.get("evidence", ""))[:300], source_url=url, as_of_date=as_of,
                         file=path.name, model=out.get("_model", ""), ocr_at=log.get("ocr_at", "")))
    gaps.append((fund_id, "factsheet", f"PDF hasil scan: {len(rows)} nilai OCR menunggu cek manual di dashboard", url))
    return rows


def pdf_text(path: Path) -> str:
    import pdfplumber
    with pdfplumber.open(path) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages[:4])


# ----------------------------------------------------------------------------- main
OVERRIDE_COLS = ["fund_id", "factsheet_url", "note"]


def apply_override(period, src: pd.DataFrame, gaps) -> pd.DataFrame:
    """URL khusus periode ini (data/raw/<period>/factsheets/url_override.csv) MENGGANTIKAN URL default di
    config/factsheet_sources.csv — untuk salinan distributor yang path-nya berubah tiap bulan (mis. SMBCI)."""
    d = raw_dir(period) / "factsheets"
    path = d / "url_override.csv"
    if not path.exists():
        d.mkdir(parents=True, exist_ok=True)
        path.write_text(",".join(OVERRIDE_COLS) + "\n")
        return src
    ov = read_csv_if(path, dtype=str, keep_default_na=False)
    if ov is None:
        return src
    src = src.copy()
    for r in ov.itertuples():
        url = (r.factsheet_url or "").strip()
        if not url:
            continue
        m = src["fund_id"] == r.fund_id
        if not m.any():
            gaps.append((r.fund_id, "factsheet", "url_override: fund_id tidak ada di config/factsheet_sources.csv", url))
            continue
        src.loc[m, "factsheet_url"] = url
        print(f"  override {r.fund_id} -> {url}")
    return src


def download(period, cfg, gaps):
    src = read_csv_if(ROOT / "config/factsheet_sources.csv", dtype=str, keep_default_na=False)
    if src is None:
        print("config/factsheet_sources.csv kosong")
        return
    src = apply_override(period, src, gaps)
    d = raw_dir(period) / "factsheets"
    d.mkdir(parents=True, exist_ok=True)
    idx_path = d / "index.csv"
    idx = read_csv_if(idx_path, dtype=str)
    rows = [] if idx is None else idx.to_dict("records")
    # Lewati hanya file yang SUDAH TERPAKAI periode ini (ada barisnya di factsheet.csv atau menunggu cek OCR).
    # File yang ditolak (mis. masih edisi bulan lalu) diunduh ulang, karena MI memperbarui file di URL yang sama.
    used = set()
    fs = read_csv_if(raw_dir(period) / "factsheet.csv", dtype=str, keep_default_na=False)
    if fs is not None:
        used |= set(zip(fs["fund_id"], fs["source_url"]))
    pend = read_csv_if(d / "ocr_pending.csv", dtype=str, keep_default_na=False)
    if pend is not None:
        used |= set(zip(pend["fund_id"], pend["source_url"]))
    have = {r["fund_id"] for r in rows if (r["fund_id"], r["source_url"]) in used}
    ctx = ssl.create_default_context()
    for r in src.itertuples():
        url = (r.factsheet_url or "").strip()
        if not url:
            gaps.append((r.fund_id, "factsheet", "URL fact sheet belum diisi di config/factsheet_sources.csv", ""))
            continue
        if not domain_allowed(url, cfg):
            gaps.append((r.fund_id, "factsheet", "Domain fact sheet di luar allowlist", url))
            continue
        if r.fund_id in have:
            continue
        req = urllib.request.Request(url, headers={"User-Agent": "product-benchmarking/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=60, context=ctx) as resp:
                body = resp.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            gaps.append((r.fund_id, "factsheet", f"Gagal unduh ({e})", url))
            continue
        if not body.startswith(b"%PDF"):
            gaps.append((r.fund_id, "factsheet", "Respons bukan PDF (mungkin diblokir/halaman login)", url))
            continue
        f = d / f"{r.fund_id}.pdf"
        f.write_bytes(body)
        rows = [x for x in rows if x["fund_id"] != r.fund_id]   # entri lama (file yang ditolak) diganti
        rows.append(dict(fund_id=r.fund_id, file=f.name, source_url=url,
                         retrieved_at_utc=datetime.now(timezone.utc).date().isoformat(),
                         sha256=hashlib.sha256(body).hexdigest()))
        print(f"  unduh {r.fund_id} <- {url}")
    pd.DataFrame(rows, columns=["fund_id", "file", "source_url", "retrieved_at_utc", "sha256"]).to_csv(
        idx_path, index=False)


def extract(period, cfg, gaps, ocr=False):
    d = raw_dir(period) / "factsheets"
    idx = read_csv_if(d / "index.csv", dtype=str)
    if idx is None:
        print("Tidak ada PDF di", d)
        return 0
    recs, log, pending, text_funds, ocr_funds = [], [], [], set(), set()
    for r in idx.itertuples():
        url = r.source_url
        if not isinstance(url, str) or not domain_allowed(url, cfg):
            gaps.append((r.fund_id, "factsheet", "source_url kosong/di luar allowlist", str(url)))
            continue
        path = d / r.file
        try:
            text = pdf_text(path)
        except Exception as e:  # PDF rusak/terenkripsi
            gaps.append((r.fund_id, "factsheet", f"PDF tidak bisa dibaca ({e})", url))
            continue
        (d / f"{r.fund_id}.txt").write_text(text)
        if len(text.strip()) < SCANNED_MIN_CHARS:
            if ocr:
                ocr_funds.add(r.fund_id)
                pending += ocr_scanned(period, r.fund_id, path, url, getattr(r, "sha256", "") or "", gaps)
            else:
                gaps.append((r.fund_id, "factsheet", "PDF hasil scan (tanpa teks) — jalankan dengan --ocr "
                             "atau unggah lewat dashboard", url))
            continue
        text_funds.add(r.fund_id)
        vals = parse_factsheet(text)
        as_of = vals[0][1]
        if not as_of:
            gaps.append((r.fund_id, "factsheet", "Tanggal posisi fact sheet tidak ditemukan", url))
            continue
        if not as_of.startswith(period):
            gaps.append((r.fund_id, "factsheet", f"Fact sheet berposisi {as_of}, bukan {period} — tidak dipakai", url))
            continue
        for fld, val, snip in vals[1:]:
            if val is None:
                continue
            recs.append(dict(fund_id=r.fund_id, field=fld, value=val, source_url=url, as_of_date=as_of))
            log.append(dict(fund_id=r.fund_id, field=fld, value=val, snippet=snip[:300], as_of_date=as_of))
        found = {f for f, v, _ in vals[1:] if v is not None}
        for need in ("aum", "mgmt_fee", "subscription_fee", "redemption_fee"):
            if need not in found:
                gaps.append((r.fund_id, need, "Tidak ditemukan pola di fact sheet", url))
    pd.DataFrame(log, columns=["fund_id", "field", "value", "snippet", "as_of_date"]).to_csv(
        d / "extraction_log.csv", index=False)

    # gabungkan ke factsheet.csv: ganti baris lama dari URL fact sheet yang sama, HANYA untuk produk yang teksnya
    # diekstrak ulang di run ini (baris hasil OCR yang sudah dicek manusia tidak terhapus)
    fs_path = raw_dir(period) / "factsheet.csv"
    old = read_csv_if(fs_path, dtype=str)
    new = pd.DataFrame(recs, columns=["fund_id", "field", "value", "source_url", "as_of_date"])
    if old is not None:
        old = old[~(old["source_url"].isin(set(idx["source_url"])) & old["fund_id"].isin(text_funds))]
        new = pd.concat([old, new.astype(str)], ignore_index=True)
    new.to_csv(fs_path, index=False)

    if ocr:   # usulan OCR: ganti usulan lama untuk produk yang di-OCR di run ini
        pp = d / "ocr_pending.csv"
        oldp = read_csv_if(pp, dtype=str, keep_default_na=False)
        newp = pd.DataFrame(pending, columns=OCR_PENDING_COLS)
        if oldp is not None:
            newp = pd.concat([oldp[~oldp["fund_id"].isin(ocr_funds)], newp.astype(str)], ignore_index=True)
        newp.to_csv(pp, index=False)
        print(f"OCR: {len(pending)} nilai dari {len(ocr_funds)} PDF scan menunggu cek -> {pp.relative_to(ROOT)}")
    return len(recs)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", required=True)
    ap.add_argument("--download", action="store_true", help="unduh dari config/factsheet_sources.csv")
    ap.add_argument("--ocr", action="store_true",
                    help="PDF hasil scan dibaca LLM (.env); hasil ke factsheets/ocr_pending.csv untuk dicek di dashboard")
    args = ap.parse_args()
    cfg, gaps = load_cfg(), []
    if args.download:
        download(args.period, cfg, gaps)
    n = extract(args.period, cfg, gaps, ocr=args.ocr)
    gp = raw_dir(args.period) / "factsheets" / "factsheet_gaps.csv"
    gp.parent.mkdir(parents=True, exist_ok=True)
    with open(gp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["fund_id", "field", "reason", "sources_tried"])
        w.writerows(gaps)
    print(f"nilai diekstrak: {n} | gaps: {len(gaps)} -> {gp.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
