#!/usr/bin/env python3
"""Server lokal dashboard + uploader fact sheet (OCR dengan LLM).

    python scripts/factsheet_server.py [--period 2026-10] [--port 8765]

Lalu buka http://127.0.0.1:8765/ . Server menyajikan reports/<period>.html dan menambah API:

    GET  /api/health              status server & LLM (model, API key ada/tidak)
    POST /api/ocr                 gambar/PDF fact sheet -> usulan angka (BELUM disimpan)
    POST /api/factsheet/save      angka yang sudah dicek manusia -> data/raw/<period>/factsheet.csv
    POST /api/rebuild             collect -> clean -> score -> report -> dashboard (tanpa unduh jaringan)
    GET  /api/pending             usulan OCR dari `fetch_factsheets.py --ocr` (PDF scan) yang belum dicek
    POST /api/pending/save        usulan OCR yang sudah dicek -> factsheet.csv (source_url = URL resmi fact sheet)

Aturan data (CLAUDE.md) tetap berlaku:
- Hasil OCR hanya USULAN; baru masuk factsheet.csv setelah dicek & disimpan dari dashboard.
- Setiap baris wajib as_of_date; source_url = 'upload:<nama file>' (file asli yang diunggah, tanpa URL).
- File asli disimpan apa adanya dengan nama aslinya di data/raw/<period>/factsheet_uploads/ + manifest.csv (sha256);
  keluaran mentah LLM dan baris yang disimpan dicatat di <nama file>.ocr.json untuk audit.
- Hanya field fact sheet (fee, AUM, YTM, durasi, rating, alokasi, konsentrasi). Return/risiko
  TIDAK diambil dari fact sheet (dihitung score.py dari NAB).

Konfigurasi LLM dibaca dari .env di root repo (tidak di-commit):
    LLM_BASE_URL=https://strangeshi.com/v1   # kosong = API resmi Anthropic
    LLM_API_KEY=...                          # (ANTHROPIC_API_KEY juga diterima)
    LLM_MODEL=claude-opus-5-5                # nama model di endpoint tsb.
    LLM_API_FORMAT=auto                      # auto | anthropic | openai
    LLM_PDF_MODE=auto                        # auto (gambar per halaman bila endpoint kustom) | images | native
"""
from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pandas as pd

from collect import FACTSHEET_FIELDS
from common import ROOT, UPLOAD_PREFIX, raw_dir, read_csv_if, read_funds

SCRIPTS = Path(__file__).resolve().parent
DEFAULT_MODEL = "claude-opus-5-5"
# model yang menerima server-side refusal fallback (fallbacks="default")
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
MAX_BODY = 25 * 1024 * 1024
MEDIA = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "application/pdf": "pdf"}
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
UPLOAD_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._()+ -]{0,150}\.(png|jpg|webp|gif|pdf)$")   # nama file tersimpan
# field yang diekstrak LLM (daftar eksplisit). Return/NAB (fs_ret_*, benchmark_ret_*, nav_last) TIDAK diambil lewat OCR;
# benchmark_series & event_* perlu pemetaan/penilaian manusia -> bisa ditambah manual di dashboard.
OCR_FIELDS = [k for k in ("mgmt_fee", "subscription_fee", "redemption_fee", "total_expense", "aum", "units",
                          "portfolio_ytm", "modified_duration", "avg_credit_rating", "govt_share", "corp_share",
                          "equity_alloc", "bond_alloc", "mm_alloc", "top5_placement_conc", "top10_concentration")
              if k in FACTSHEET_FIELDS]
TEXT_FIELDS = {"avg_credit_rating", "benchmark_series", "benchmark_name", "event_mi_change", "event_fee_change",
               "event_policy_change"}
STEPS = ["collect.py", "clean.py", "score.py", "report.py", "dashboard.py"]
_rebuild_lock = threading.Lock()


# ---------------------------------------------------------------- .env
def load_env(path: Path | None = None) -> dict:
    """Parser .env minimal (KEY=VALUE, # komentar, tanda kutip opsional). Tidak menimpa env yang sudah ada."""
    path = path or ROOT / ".env"
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip().removeprefix("export ").strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k] = v
        os.environ.setdefault(k, v)
    return out


def llm_model() -> str:
    return os.environ.get("LLM_MODEL") or DEFAULT_MODEL


def llm_key() -> str:
    return os.environ.get("LLM_API_KEY") or os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""


def llm_base_url() -> str:
    """Endpoint LLM, mis. https://strangeshi.com/v1 ; kosong = API resmi Anthropic."""
    return (os.environ.get("LLM_BASE_URL") or "").strip().rstrip("/")


def llm_format() -> str:
    """anthropic (POST {base}/messages) | openai (POST {base}/chat/completions) | auto (coba anthropic dulu)."""
    f = (os.environ.get("LLM_API_FORMAT") or "auto").strip().lower()
    return f if f in {"anthropic", "openai", "auto"} else "auto"


def llm_ready() -> bool:
    return bool(llm_key())


# ---------------------------------------------------------------- OCR
OCR_SCHEMA = {
    "type": "object",
    "properties": {
        "fund_name": {"type": "string", "description": "Nama produk persis seperti tertulis; '' bila tidak terbaca"},
        "fund_manager": {"type": "string", "description": "Nama manajer investasi; '' bila tidak terbaca"},
        "currency": {"type": "string", "enum": ["IDR", "USD", ""]},
        "as_of_date": {"type": "string", "description": "Tanggal posisi data, YYYY-MM-DD; '' bila tidak tertulis"},
        "fields": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string", "enum": OCR_FIELDS},
                    "value": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
                    "evidence": {"type": "string", "description": "Teks persis di dokumen yang menjadi dasar nilai"},
                },
                "required": ["field", "value", "confidence", "evidence"],
                "additionalProperties": False,
            },
        },
        "notes": {"type": "string"},
    },
    "required": ["fund_name", "fund_manager", "currency", "as_of_date", "fields", "notes"],
    "additionalProperties": False,
}

OCR_SYSTEM = """You read Indonesian mutual fund fact sheets (fund fact sheet / laporan bulanan reksa dana) and transcribe specific numbers exactly as printed. The numbers feed an internal benchmarking dataset that is audited, so a missing value is far better than a guessed one.

Rules:
- Only report a field if its value is printed in the document. Never estimate, compute from other numbers, or fill from general knowledge. If a field is absent or unreadable, leave it out.
- `evidence` must quote the text you read (label and number), so a reviewer can find it.
- Indonesian number format uses "." for thousands and "," for decimals ("1.234,56" = 1234.56). Output `value` as a plain number with "." as the decimal separator and no thousands separator, no "%" sign, no currency.
- Percent fields (fees, YTM, shares, allocations, concentrations): the percent number itself, e.g. "Biaya Manajemen maks. 2,00% p.a." -> "2.00". If the sheet states a maximum ("maks."), still report it and say so in `evidence`.
- `aum`: total net assets of the fund in the fund's currency as a full number ("Rp 1,23 Triliun" -> "1230000000000"; "USD 12,5 juta" -> "12500000"). If the sheet shows AUM for a specific share class only, mention that in `evidence`.
- `units`: outstanding units as a full number.
- `modified_duration`: years. `avg_credit_rating`: the rating text as printed, e.g. "idAA+".
- `equity_alloc` / `bond_alloc` / `mm_alloc` (money market / cash) / `govt_share` / `corp_share`: from the asset allocation table or chart labels.
- `top5_placement_conc` / `top10_concentration`: only if the sheet prints the total share of the top 5 / top 10 holdings, or lists all of their individual weights so the total can be read off the table; put the individual weights in `evidence`.
- Do not report returns, NAV, volatility, Sharpe or any performance number - those are computed elsewhere.
- `as_of_date`: the position date of the data (e.g. "Per 31 Oktober 2026" -> "2026-10-31"). If only a month is printed ("Oktober 2026"), give the last calendar day of that month and say so in `notes`.
- `confidence`: high = printed clearly with an unambiguous label; medium = readable but the label or unit is ambiguous; low = partly unreadable or inferred from a chart.
- Write `notes` in Indonesian, briefly: anything a reviewer should double-check."""


SCHEMA_HINT = (
    "\n\nOutput format - follow exactly. Respond with only one JSON object (no markdown fences, no prose) "
    "matching this JSON Schema:\n" + json.dumps(OCR_SCHEMA, ensure_ascii=False) +
    "\nEvery extracted number goes inside the `fields` array as {\"field\", \"value\", \"confidence\", \"evidence\"}, "
    "and `field` must be one of these exact names: " + ", ".join(OCR_FIELDS) + ". "
    "Top-level fund_name, fund_manager, currency, as_of_date and notes are plain strings. Example:\n"
    '{"fund_name":"Reksa Dana X","fund_manager":"PT Y","currency":"IDR","as_of_date":"2026-10-31",'
    '"fields":[{"field":"mgmt_fee","value":"1.75","confidence":"high","evidence":"Biaya Manajemen Maks. 1,75% p.a."}],'
    '"notes":""}')
# nama yang sering dipakai model bila skema diabaikan gateway -> nama field resmi
FIELD_ALIASES = {
    "management_fee": "mgmt_fee", "manager_fee": "mgmt_fee", "subscription": "subscription_fee",
    "purchase_fee": "subscription_fee", "redemption": "redemption_fee", "ter": "total_expense",
    "total_expense_ratio": "total_expense", "expense_ratio": "total_expense", "aum_total": "aum",
    "total_aum": "aum", "nav_total": "aum", "outstanding_units": "units", "units_outstanding": "units",
    "ytm": "portfolio_ytm", "yield_to_maturity": "portfolio_ytm", "duration": "modified_duration",
    "credit_rating": "avg_credit_rating", "average_credit_rating": "avg_credit_rating",
    "government_bonds": "govt_share", "govt_bond_share": "govt_share", "government_share": "govt_share",
    "corporate_bonds": "corp_share", "corp_bond_share": "corp_share", "corporate_share": "corp_share",
    "equity_allocation": "equity_alloc", "stock_alloc": "equity_alloc", "bond_allocation": "bond_alloc",
    "top5_concentration": "top5_placement_conc", "top_5_placement_conc": "top5_placement_conc",
    "top10_conc": "top10_concentration", "top_10_concentration": "top10_concentration",
}
USER_TEXT = "Transcribe the fact sheet fields from this document."


class _NotThisFormat(Exception):
    """Endpoint tidak mengenal format API ini (404/405) -> coba format lain pada mode auto."""


def _plain(v) -> str:
    if isinstance(v, dict):
        v = v.get("value", "")
    return "" if v is None else str(v)


def _field_entry(name, v) -> dict | None:
    f = str(name or "").strip().lower()
    f = FIELD_ALIASES.get(f, f)
    if f not in OCR_FIELDS:
        return None
    if isinstance(v, dict):
        e = {"field": f, "value": _plain(v), "confidence": str(v.get("confidence") or "medium"),
             "evidence": str(v.get("evidence") or "")}
    else:
        e = {"field": f, "value": _plain(v), "confidence": "medium", "evidence": ""}
    if e["confidence"] not in ("high", "medium", "low"):
        e["confidence"] = "medium"
    return e if e["value"].strip() else None


def parse_json(text: str) -> dict:
    """Parse keluaran LLM; toleran terhadap gateway yang mengabaikan skema (field di top-level, alias nama)."""
    t = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    if not t.startswith("{") and "{" in t:
        t = t[t.index("{"): t.rindex("}") + 1]
    try:
        raw = json.loads(t)
    except json.JSONDecodeError as e:
        raise OcrError("Keluaran LLM bukan JSON yang valid") from e
    if not isinstance(raw, dict):
        raise OcrError("Keluaran LLM bukan objek JSON")
    meta = ("fund_name", "fund_manager", "currency", "as_of_date", "notes")
    out = {k: _plain(raw.get(k)) for k in meta}
    entries = []
    fl = raw.get("fields")
    if isinstance(fl, list):
        for f in fl:
            if isinstance(f, dict):
                entries.append(_field_entry(f.get("field") or f.get("name"), f))
    elif isinstance(fl, dict):
        entries += [_field_entry(k, v) for k, v in fl.items()]
    entries += [_field_entry(k, v) for k, v in raw.items() if k not in meta and k != "fields"]
    seen, out["fields"] = set(), []
    for e in entries:
        if e and e["field"] not in seen:
            seen.add(e["field"])
            out["fields"].append(e)
    if out["currency"] not in ("IDR", "USD"):
        c = out["currency"].upper()
        out["currency"] = "IDR" if ("IDR" in c or "RUPIAH" in c) else "USD" if "USD" in c else ""
    return out


def _ocr_anthropic(parts: list[tuple[bytes, str]]) -> dict:
    import anthropic  # impor di sini agar test & mode tanpa LLM tidak butuh paket ini
    base = llm_base_url()
    custom = bool(base)
    kw = {"api_key": llm_key()}
    if custom:
        # SDK menambahkan /v1/messages sendiri -> buang akhiran /v1 dari LLM_BASE_URL
        kw["base_url"] = base[:-3] if base.endswith("/v1") else base
        kw["default_headers"] = {"Authorization": f"Bearer {llm_key()}", "x-api-key": llm_key()}   # gateway: Bearer atau x-api-key
    client = anthropic.Anthropic(**kw)
    blocks = []
    for data, mt in parts:
        b64 = base64.standard_b64encode(data).decode()
        blocks.append({"type": "document" if mt == "application/pdf" else "image",
                       "source": {"type": "base64", "media_type": mt, "data": b64}})
    model = llm_model()
    base_kw = dict(model=model, max_tokens=16000,
                   messages=[{"role": "user", "content": [*blocks, {"type": "text", "text": USER_TEXT}]}])
    structured = dict(base_kw, system=OCR_SYSTEM + (SCHEMA_HINT if custom else ""),
                      output_config={"format": {"type": "json_schema", "schema": OCR_SCHEMA}})

    def call(kwargs):
        # refusal fallback hanya di API resmi; gateway pihak ketiga belum tentu mengenal beta ini
        if not custom and model in FALLBACK_MODELS:
            return client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
        return client.messages.create(**kwargs)

    try:
        try:
            resp = call(structured)
        except anthropic.BadRequestError:
            if not custom:
                raise
            resp = call(dict(base_kw, system=OCR_SYSTEM + SCHEMA_HINT))   # gateway tanpa structured outputs
    except anthropic.NotFoundError as e:
        if custom and "model" not in str(e.message).lower():
            raise _NotThisFormat() from e
        raise OcrError(f"Model/endpoint tidak ditemukan: {e.message}") from e
    except anthropic.AuthenticationError as e:
        raise OcrError("API key LLM ditolak (cek LLM_API_KEY di .env)") from e
    except anthropic.RateLimitError as e:
        raise OcrError("LLM sedang dibatasi (rate limit); coba lagi sebentar") from e
    except anthropic.BadRequestError as e:
        raise OcrError(f"Permintaan ditolak LLM: {e.message}") from e
    except anthropic.APIStatusError as e:
        if custom and e.status_code == 405:
            raise _NotThisFormat() from e
        raise OcrError(f"Galat LLM ({e.status_code}): {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise OcrError(f"Tidak bisa terhubung ke API LLM {base or 'Anthropic'} (jaringan)") from e

    if resp.stop_reason == "refusal":
        raise OcrError("LLM menolak memproses dokumen ini")
    if resp.stop_reason == "max_tokens":
        raise OcrError("Keluaran LLM terpotong (max_tokens)")
    out = parse_json(next((b.text for b in resp.content if b.type == "text"), ""))
    out["_model"], out["_request_id"], out["_api"] = resp.model, getattr(resp, "_request_id", None), "anthropic"
    return out


def _http_json(url: str, body: dict, timeout: int = 300) -> tuple[int, dict | str]:
    req = urllib.request.Request(url, json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {llm_key()}", "User-Agent": "wma-factsheet/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, raw
    except (urllib.error.URLError, TimeoutError) as e:
        raise OcrError(f"Tidak bisa terhubung ke API LLM {url} ({e})") from e


def _err_text(j) -> str:
    if isinstance(j, dict):
        e = j.get("error", j)
        return e.get("message", str(e)) if isinstance(e, dict) else str(e)
    return str(j)[:300]


def _ocr_openai(parts: list[tuple[bytes, str]]) -> dict:
    """Format OpenAI-compatible chat completions (untuk gateway yang memakai format ini)."""
    base = llm_base_url()
    if not base:
        raise OcrError("LLM_API_FORMAT=openai butuh LLM_BASE_URL")
    content = []
    for data, mt in parts:
        b64 = base64.standard_b64encode(data).decode()
        content.append({"type": "file", "file": {"filename": "factsheet.pdf", "file_data": f"data:{mt};base64,{b64}"}}
                       if mt == "application/pdf" else
                       {"type": "image_url", "image_url": {"url": f"data:{mt};base64,{b64}"}})
    body = {"model": llm_model(), "max_tokens": 16000,
            "messages": [{"role": "system", "content": OCR_SYSTEM + SCHEMA_HINT},
                         {"role": "user", "content": [*content, {"type": "text", "text": USER_TEXT}]}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "factsheet", "strict": True, "schema": OCR_SCHEMA}}}
    url = base + "/chat/completions"
    code, j = _http_json(url, body)
    if code == 400:   # gateway tanpa response_format json_schema -> minta JSON lewat prompt
        body.pop("response_format")
        code, j = _http_json(url, body)
    if code in (404, 405):
        raise _NotThisFormat()
    if code in (401, 403):
        raise OcrError(f"API key LLM ditolak (cek LLM_API_KEY di .env): {_err_text(j)}")
    if code == 429:
        raise OcrError("LLM sedang dibatasi (rate limit); coba lagi sebentar")
    if code != 200 or not isinstance(j, dict):
        raise OcrError(f"Galat LLM ({code}): {_err_text(j)}")
    try:
        choice = j["choices"][0]
        msg = choice["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise OcrError("Respons LLM tidak berformat chat completions") from e
    if msg.get("refusal"):
        raise OcrError(f"LLM menolak memproses dokumen ini: {msg['refusal']}")
    if choice.get("finish_reason") == "length":
        raise OcrError("Keluaran LLM terpotong (max_tokens)")
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(c.get("text", "") for c in content if isinstance(c, dict))
    out = parse_json(content or "")
    out["_model"], out["_request_id"], out["_api"] = j.get("model", llm_model()), j.get("id"), "openai"
    return out


MAX_PDF_PAGES = 8


def pdf_as_images() -> bool:
    """PDF dikirim sebagai gambar per halaman? auto = ya bila memakai endpoint kustom (gateway sering tak mendukung PDF)."""
    mode = (os.environ.get("LLM_PDF_MODE") or "auto").strip().lower()
    return mode == "images" or (mode != "native" and bool(llm_base_url()))


def pdf_to_pngs(data: bytes, max_pages: int = MAX_PDF_PAGES, scale: float = 2.0) -> list[bytes]:
    """Render halaman PDF ke PNG (±144 dpi) dengan pypdfium2."""
    try:
        import io
        import pypdfium2 as pdfium
    except ImportError as e:
        raise OcrError("PDF butuh paket pypdfium2 + pillow (pip install -r requirements.txt), atau unggah sebagai gambar") from e
    try:
        doc = pdfium.PdfDocument(data)
    except Exception as e:   # pdfium.PdfiumError dan sejenisnya
        raise OcrError(f"PDF tidak bisa dibuka: {e}") from e
    out = []
    try:
        if len(doc) == 0:
            raise OcrError("PDF tidak berisi halaman")
        for i in range(min(len(doc), max_pages)):
            buf = io.BytesIO()
            doc[i].render(scale=scale).to_pil().save(buf, format="PNG", optimize=True)
            out.append(buf.getvalue())
    finally:
        doc.close()
    return out


def run_ocr(data: bytes, media_type: str) -> dict:
    """Kirim fact sheet ke LLM (format sesuai LLM_API_FORMAT), kembalikan JSON terstruktur (OCR_SCHEMA)."""
    parts, note = [(data, media_type)], ""
    if media_type == "application/pdf" and pdf_as_images():
        pages = pdf_to_pngs(data)
        parts = [(png, "image/png") for png in pages]
        note = f"PDF dikirim sebagai {len(pages)} gambar halaman"
        if len(pages) == MAX_PDF_PAGES:
            note += f" (maks {MAX_PDF_PAGES} halaman pertama)"
    fmt = llm_format()
    order = ["anthropic", "openai"] if fmt == "auto" else [fmt]
    if fmt == "auto" and not llm_base_url():
        order = ["anthropic"]
    for f in order:
        try:
            out = (_ocr_anthropic if f == "anthropic" else _ocr_openai)(parts)
            if note:
                out["_input"] = note
            return out
        except _NotThisFormat:
            continue
    raise OcrError(f"Endpoint {llm_base_url()} tidak menerima format {' maupun '.join(order)} "
                   "(404/405); cek LLM_BASE_URL atau set LLM_API_FORMAT")


class OcrError(Exception):
    pass


class InputError(Exception):
    pass


# ---------------------------------------------------------------- simpan
def uploads_dir(period: str) -> Path:
    return raw_dir(period) / "factsheet_uploads"


def safe_name(filename: str, media_type: str) -> str:
    """Nama file asli yang aman disimpan (tanpa folder/karakter aneh), ekstensi sesuai jenis file."""
    ext = MEDIA[media_type]
    stem = Path(str(filename or "").replace("\\", "/")).name
    stem = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", stem)
    stem = re.sub(r"[^A-Za-z0-9._()+ -]+", "_", stem).strip(" ._-")[:140] or "factsheet"
    return f"{stem}.{ext}"


def store_upload(period: str, data: bytes, media_type: str, filename: str = "") -> tuple[str, Path]:
    """Simpan file asli apa adanya dengan nama aslinya; kembalikan (nama tersimpan, path).
    Nama sama + isi sama -> file lama dipakai; nama sama + isi beda -> diberi akhiran 8 karakter sha256."""
    sha = hashlib.sha256(data).hexdigest()
    d = uploads_dir(period)
    d.mkdir(parents=True, exist_ok=True)
    name = safe_name(filename, media_type)
    p = d / name
    if p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() != sha:
        stem, ext = name.rsplit(".", 1)
        p = d / f"{stem}-{sha[:8]}.{ext}"
    if not p.exists():
        p.write_bytes(data)
    return p.name, p


def upload_path(period: str, upload_id: str) -> Path:
    p = uploads_dir(period) / (upload_id or "")
    if not UPLOAD_RE.match(upload_id or "") or not p.is_file():
        raise InputError("file unggahan tidak ditemukan; unggah ulang")
    return p


def audit_path(up: Path) -> Path:
    return up.with_name(up.name + ".ocr.json")


def suggest_fund(name: str, funds: pd.DataFrame) -> list[dict]:
    """Usulan fund_id dari nama di fact sheet (fuzzy match terhadap funds.csv); OCBC diprioritaskan bila seri."""
    if not name.strip():
        return []
    norm = lambda s: re.sub(r"[^a-z0-9 ]", " ", s.lower()).split()
    target = " ".join(norm(name))
    scored = []
    for _, r in funds.iterrows():
        s = difflib.SequenceMatcher(None, target, " ".join(norm(r["fund_name"]))).ratio()
        scored.append((s, r.get("ocbc_distributed", "N") != "N", r))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [{"fund_id": r["fund_id"], "fund_name": r["fund_name"], "score": round(s, 3)}
            for s, _, r in scored[:5] if s >= 0.4]


def normalize_value(field: str, value: str) -> str:
    v = str(value).strip()
    if not v:
        raise InputError(f"{field}: nilai kosong")
    if field in TEXT_FIELDS:
        return v
    s = v.replace("%", "").replace(" ", "")
    if "," in s and "." not in s:
        s = s.replace(",", ".")          # "1,5" -> 1.5 (format Indonesia)
    elif "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    try:
        x = Decimal(s)
    except InvalidOperation:
        raise InputError(f"{field}: '{v}' bukan angka") from None
    if not x.is_finite():
        raise InputError(f"{field}: '{v}' bukan angka")
    return format(x.normalize(), "f")   # persis, tanpa notasi ilmiah: 1230000000000, 1.75


def _validate_rows(fund_id: str, as_of: str, rows: list[dict], source_url: str) -> list[dict]:
    funds = read_funds()
    if fund_id not in set(funds.fund_id):
        raise InputError(f"fund_id {fund_id!r} tidak ada di config/funds.csv")
    try:
        date.fromisoformat(as_of)
    except (TypeError, ValueError):
        raise InputError("as_of_date wajib, format YYYY-MM-DD") from None
    clean, seen = [], set()
    for r in rows:
        f = r.get("field")
        if f not in FACTSHEET_FIELDS:
            raise InputError(f"field tidak dikenali: {f!r}")
        if f in seen:
            raise InputError(f"field {f} muncul dua kali")
        seen.add(f)
        clean.append({"fund_id": fund_id, "field": f, "value": normalize_value(f, r.get("value", "")),
                      "source_url": source_url, "as_of_date": as_of})
    if not clean:
        raise InputError("tidak ada baris yang dipilih untuk disimpan")
    return clean


def _upsert_factsheet(period: str, clean: list[dict]) -> tuple[int, Path]:
    """Upsert ke factsheet.csv (kunci: fund_id, field, as_of_date); kembalikan (jumlah diganti, path)."""
    path = raw_dir(period) / "factsheet.csv"
    cols = ["fund_id", "field", "value", "source_url", "as_of_date"]
    old = read_csv_if(path, dtype=str, keep_default_na=False)
    new = pd.DataFrame(clean, columns=cols)
    replaced = 0
    if old is not None and len(old):
        key = lambda df: df["fund_id"] + "|" + df["field"] + "|" + df["as_of_date"]
        mask = key(old).isin(set(key(new)))
        replaced = int(mask.sum())
        new = pd.concat([old[~mask][cols], new], ignore_index=True)
    new.to_csv(path, index=False)
    return replaced, path


def save_rows(period: str, upload_id: str, fund_id: str, as_of: str, rows: list[dict],
              model: str | None = None) -> dict:
    """Validasi lalu upsert baris ke factsheet.csv (kunci: fund_id, field, as_of_date).
    source_url = 'upload:<nama file>' -> merujuk file asli di data/raw/<period>/factsheet_uploads/."""
    if not PERIOD_RE.match(period or ""):
        raise InputError("periode tidak valid")
    up = upload_path(period, upload_id)
    source_url = UPLOAD_PREFIX + up.name
    clean = _validate_rows(fund_id, as_of, rows, source_url)
    replaced, path = _upsert_factsheet(period, clean)
    d = raw_dir(period)
    man = d / "manifest.csv"
    mrow = pd.DataFrame([{
        "file": str(up.relative_to(d)), "source_url": source_url,
        "retrieved_at_utc": datetime.now(timezone.utc).date().isoformat(), "sha256": hashlib.sha256(up.read_bytes()).hexdigest(),
        "note": f"Fact sheet {fund_id} per {as_of} diunggah via dashboard; OCR LLM {model or llm_model()}; "
                f"{len(clean)} angka dicek manual sebelum disimpan ke factsheet.csv",
    }])
    mold = read_csv_if(man)
    (pd.concat([mold, mrow]) if mold is not None else mrow).drop_duplicates("file", keep="last").to_csv(man, index=False)

    audit = audit_path(up)
    log = json.loads(audit.read_text()) if audit.exists() else {}
    log.setdefault("saves", []).append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                        "fund_id": fund_id, "source_url": source_url, "as_of_date": as_of,
                                        "rows": clean})
    audit.write_text(json.dumps(log, indent=1, ensure_ascii=False))
    return {"saved": len(clean), "replaced": replaced, "file": str(path.relative_to(ROOT)), "source": source_url}


# ---------------------------------------------------------------- usulan OCR dari fetch_factsheets.py --ocr
PENDING_FILE_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}\.pdf$")


def pending_path(period: str) -> Path:
    return raw_dir(period) / "factsheets" / "ocr_pending.csv"


def load_pending(period: str) -> list[dict]:
    """Usulan OCR yang belum dicek, dikelompokkan per produk."""
    df = read_csv_if(pending_path(period), dtype=str, keep_default_na=False)
    if df is None:
        return []
    names = dict(zip(read_funds().fund_id, read_funds().fund_name))
    out = []
    for fid, g in df.groupby("fund_id", sort=False):
        r0 = g.iloc[0]
        out.append({"fund_id": fid, "fund_name": names.get(fid, fid), "file": r0["file"], "source_url": r0["source_url"],
                    "as_of_date": r0["as_of_date"], "model": r0["model"],
                    "fields": [{"field": r.field, "value": r.value, "confidence": r.confidence, "evidence": r.evidence}
                               for r in g.itertuples()]})
    return out


def save_pending(period: str, fund_id: str, as_of: str, rows: list[dict]) -> dict:
    """Simpan usulan OCR yang sudah dicek: source_url = URL resmi fact sheet (dari ocr_pending.csv, wajib allowlist)."""
    if not PERIOD_RE.match(period or ""):
        raise InputError("periode tidak valid")
    item = next((p for p in load_pending(period) if p["fund_id"] == fund_id), None)
    if item is None:
        raise InputError(f"tidak ada usulan OCR untuk {fund_id}; jalankan fetch_factsheets.py --ocr")
    from common import domain_allowed, load_cfg
    if not domain_allowed(item["source_url"], load_cfg()):
        raise InputError("URL fact sheet di luar allowlist")
    clean = _validate_rows(fund_id, as_of, rows, item["source_url"])
    replaced, path = _upsert_factsheet(period, clean)
    pp = pending_path(period)
    df = pd.read_csv(pp, dtype=str, keep_default_na=False)
    df[df["fund_id"] != fund_id].to_csv(pp, index=False)
    audit = pp.parent / f"{fund_id}.ocr.json"
    log = json.loads(audit.read_text()) if audit.exists() else {}
    log.setdefault("saves", []).append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                        "fund_id": fund_id, "as_of_date": as_of, "rows": clean})
    audit.write_text(json.dumps(log, indent=1, ensure_ascii=False))
    return {"saved": len(clean), "replaced": replaced, "file": str(path.relative_to(ROOT)), "source": item["source_url"]}


def record_ocr(period: str, upload_id: str, ocr: dict):
    audit = audit_path(upload_path(period, upload_id))
    log = json.loads(audit.read_text()) if audit.exists() else {}
    log.setdefault("ocr_runs", []).append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **ocr})
    audit.write_text(json.dumps(log, indent=1, ensure_ascii=False))


def rebuild(period: str) -> dict:
    """Jalankan ulang tahap lokal pipeline (tanpa unduhan jaringan)."""
    if not _rebuild_lock.acquire(blocking=False):
        raise InputError("hitung ulang sedang berjalan")
    try:
        log = []
        for step in STEPS:
            r = subprocess.run([sys.executable, str(SCRIPTS / step), "--period", period],
                               capture_output=True, text=True, env={**os.environ, "BENCH_ROOT": str(ROOT)})
            log.append(f"$ {step}\n{(r.stdout + r.stderr).strip()[-1500:]}")
            if r.returncode:
                return {"ok": False, "step": step, "log": "\n\n".join(log)}
        return {"ok": True, "log": "\n\n".join(log)}
    finally:
        _rebuild_lock.release()


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "WMAFactsheet/0.1"
    default_period = None

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{self.log_date_time_string()}] {fmt % args}\n")

    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise InputError(f"file terlalu besar (maks {MAX_BODY // 1024 // 1024} MB)")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except json.JSONDecodeError:
            raise InputError("body bukan JSON") from None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/":
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", f"/reports/{self.default_period}.html")
            self.end_headers()
            return
        if path == "/api/health":
            return self._json({"ok": True, "llm_ready": llm_ready(), "model": llm_model(),
                               "endpoint": llm_base_url() or "api.anthropic.com", "api_format": llm_format(),
                               "period": self.default_period, "fields": OCR_FIELDS,
                               "manual_fields": [k for k in FACTSHEET_FIELDS if k not in OCR_FIELDS],
                               "field_help": FACTSHEET_FIELDS})
        if path == "/api/pending":
            return self._json({"items": load_pending(self.default_period)})
        m = re.fullmatch(r"/raw/(\d{4}-\d{2})/factsheets/([^/]+)", path)
        if m and PERIOD_RE.match(m.group(1)) and PENDING_FILE_RE.match(m.group(2)):
            f = raw_dir(m.group(1)) / "factsheets" / m.group(2)
            if f.is_file():
                body = f.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        m = re.fullmatch(r"/reports/(\d{4}-\d{2})\.html", path)
        if m and (ROOT / "reports" / f"{m.group(1)}.html").exists():
            body = (ROOT / "reports" / f"{m.group(1)}.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
            return
        self._json({"error": "tidak ditemukan"}, 404)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            b = self._body()
            period = b.get("period") or self.default_period
            if not PERIOD_RE.match(period or ""):
                raise InputError("periode tidak valid")
            if path == "/api/ocr":
                mt = b.get("media_type")
                if mt not in MEDIA:
                    raise InputError("format file harus PNG, JPG, WEBP, GIF, atau PDF")
                try:
                    data = base64.b64decode(b.get("data_b64") or "", validate=True)
                except ValueError:
                    raise InputError("data file rusak") from None
                if not data:
                    raise InputError("file kosong")
                upload_id, _ = store_upload(period, data, mt, b.get("filename") or "")
                if not llm_ready():
                    raise OcrError("LLM belum dikonfigurasi: isi LLM_API_KEY di .env lalu jalankan ulang server")
                ocr = run_ocr(data, mt)
                record_ocr(period, upload_id, ocr)
                return self._json({"upload_id": upload_id, "ocr": ocr,
                                   "suggest": suggest_fund(ocr.get("fund_name", ""), read_funds())})
            if path == "/api/factsheet/save":
                res = save_rows(period, b.get("upload_id"), b.get("fund_id"), b.get("as_of_date"),
                                b.get("rows") or [], model=b.get("model"))
                return self._json(res)
            if path == "/api/pending/save":
                return self._json(save_pending(period, b.get("fund_id"), b.get("as_of_date"), b.get("rows") or []))
            if path == "/api/rebuild":
                return self._json(rebuild(period))
            self._json({"error": "tidak ditemukan"}, 404)
        except InputError as e:
            self._json({"error": str(e)}, 400)
        except OcrError as e:
            self._json({"error": str(e)}, 502)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--period", help="periode default (YYYY-MM); default = laporan terbaru di reports/")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    load_env()
    period = args.period or max((p.stem for p in (ROOT / "reports").glob("*.html") if PERIOD_RE.match(p.stem)), default=None)
    if not period:
        sys.exit("Belum ada reports/<period>.html — jalankan pipeline dulu.")
    Handler.default_period = period
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Dashboard: http://{args.host}:{args.port}/  (periode {period})")
    print(f"LLM: {llm_model()} @ {llm_base_url() or 'api.anthropic.com'} (format {llm_format()}) — "
          f"{'siap' if llm_ready() else 'BELUM dikonfigurasi (isi LLM_API_KEY di .env)'}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
