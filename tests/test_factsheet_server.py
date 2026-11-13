"""Uji uploader fact sheet (scripts/factsheet_server.py) di folder sementara; LLM di-mock (tanpa panggilan API).

    python -m unittest tests.test_factsheet_server -v
"""
import base64
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp())
os.environ["BENCH_ROOT"] = str(TMP)
sys.path.insert(0, str(REPO / "scripts"))
import common  # noqa: E402
import factsheet_server as fs  # noqa: E402

# Tes lain bisa sudah mengimpor `common` dengan ROOT repo asli (BENCH_ROOT dibaca saat impor pertama);
# paksa semua modul memakai folder sementara agar tes ini TIDAK PERNAH menulis ke data/ asli.
_REAL_ROOT = common.ROOT
common.ROOT = fs.ROOT = TMP

PERIOD = "2030-12"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")
FAKE_OCR = {"fund_name": "Manulife Saham Andalan", "fund_manager": "Manulife AM", "currency": "IDR",
            "as_of_date": "2030-12-31", "notes": "",
            "fields": [{"field": "mgmt_fee", "value": "2.00", "confidence": "high", "evidence": "Biaya Manajemen maks. 2,00%"}],
            "_model": "claude-opus-5-5", "_request_id": "req_test"}


def blank_pdf(pages: int) -> bytes:
    import io
    import pypdfium2 as pdfium
    doc, buf = pdfium.PdfDocument.new(), io.BytesIO()
    for _ in range(pages):
        doc.new_page(300, 400)
    doc.save(buf)
    return buf.getvalue()


def setUpModule():
    (TMP / "config").mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "config/scoring.yaml", TMP / "config/scoring.yaml")
    (TMP / "config/funds.csv").write_text(
        "fund_id,fund_name,ocbc_distributed\nF1,Manulife Saham Andalan,Y\nF2,Manulife Dana Kas II,N\nF3,Batavia Dana Saham,N\n")
    (TMP / "data/raw" / PERIOD).mkdir(parents=True, exist_ok=True)
    (TMP / "reports").mkdir(exist_ok=True)
    (TMP / "reports" / f"{PERIOD}.html").write_text("<html>dash</html>")


def tearDownModule():
    common.ROOT = fs.ROOT = _REAL_ROOT
    shutil.rmtree(TMP, ignore_errors=True)


class UnitTest(unittest.TestCase):
    def test_normalize_value(self):
        self.assertEqual(fs.normalize_value("mgmt_fee", "1,5%"), "1.5")
        self.assertEqual(fs.normalize_value("aum", "1.234.567,89"), "1234567.89")
        self.assertEqual(fs.normalize_value("aum", "1230000000000"), "1230000000000")
        self.assertEqual(fs.normalize_value("avg_credit_rating", "idAA+"), "idAA+")
        with self.assertRaises(fs.InputError):
            fs.normalize_value("mgmt_fee", "dua persen")

    def test_suggest_fund(self):
        s = fs.suggest_fund("MANULIFE SAHAM ANDALAN", fs.read_funds())
        self.assertEqual(s[0]["fund_id"], "F1")
        self.assertEqual(fs.suggest_fund("", fs.read_funds()), [])

    def test_load_env(self):
        p = TMP / "test.env"
        p.write_text("# komentar\nexport FOO_TEST_KEY='abc'\nLLM_MODEL_X=claude-opus-5-5\n")
        out = fs.load_env(p)
        self.assertEqual(out["FOO_TEST_KEY"], "abc")
        self.assertEqual(os.environ["FOO_TEST_KEY"], "abc")


class SaveTest(unittest.TestCase):
    def setUp(self):
        self.uid, _ = fs.store_upload(PERIOD, PNG, "image/png", "Manulife Saham Okt 2026.png")
        csv = TMP / "data/raw" / PERIOD / "factsheet.csv"
        csv.write_text("fund_id,field,value,source_url,as_of_date\n")

    def save(self, **kw):
        args = dict(period=PERIOD, upload_id=self.uid, fund_id="F1", as_of="2030-12-31",
                    rows=[{"field": "mgmt_fee", "value": "2,00"}])
        args.update(kw)
        return fs.save_rows(**args)

    def test_rejects_bad_input(self):
        for kw, msg in [({"fund_id": "ZZZ"}, "funds.csv"), ({"upload_id": "../factsheet.csv"}, "tidak ditemukan"), ({"as_of": "31/12/2030"}, "as_of_date"),
                        ({"rows": [{"field": "ret_1y", "value": "5"}]}, "tidak dikenali"),
                        ({"rows": []}, "tidak ada baris"), ({"upload_id": "tidak-ada.png"}, "tidak ditemukan")]:
            with self.subTest(kw=kw), self.assertRaisesRegex(fs.InputError, msg):
                self.save(**kw)

    def test_upsert_manifest_audit(self):
        self.assertEqual(self.uid, "Manulife Saham Okt 2026.png")
        audit_path = TMP / "data/raw" / PERIOD / "factsheet_uploads" / f"{self.uid}.ocr.json"
        before = len(json.loads(audit_path.read_text())["saves"]) if audit_path.exists() else 0
        r = self.save(rows=[{"field": "mgmt_fee", "value": "2,00"}, {"field": "avg_credit_rating", "value": "idAA+"}])
        self.assertEqual((r["saved"], r["replaced"]), (2, 0))
        r = self.save(rows=[{"field": "mgmt_fee", "value": "1.75"}])
        self.assertEqual((r["saved"], r["replaced"]), (1, 1))
        d = TMP / "data/raw" / PERIOD
        rows = (d / "factsheet.csv").read_text().strip().splitlines()
        self.assertEqual(len(rows), 3)
        self.assertIn(f"F1,mgmt_fee,1.75,upload:{self.uid},2030-12-31", rows)
        man = (d / "manifest.csv").read_text()
        self.assertIn(f"factsheet_uploads/{self.uid},upload:{self.uid}", man)
        audit = json.loads(audit_path.read_text())
        self.assertEqual(len(audit["saves"]) - before, 2)
        self.assertEqual(r["source"], f"upload:{self.uid}")

    def test_store_upload_names(self):
        n1, _ = fs.store_upload(PERIOD, b"%PDF-a", "application/pdf", "C:\\Users\\x\\Fact Sheet/../Okt?.PDF")
        self.assertEqual(n1, "Okt.pdf")
        n2, _ = fs.store_upload(PERIOD, b"%PDF-a", "application/pdf", "Okt?.pdf")   # sama isi -> file sama
        self.assertEqual(n2, n1)
        n3, _ = fs.store_upload(PERIOD, b"%PDF-b", "application/pdf", "Okt?.pdf")   # beda isi -> akhiran hash
        self.assertRegex(n3, r"^Okt-[0-9a-f]{8}\.pdf$")
        self.assertEqual(fs.store_upload(PERIOD, b"x", "image/png", "")[0], "factsheet.png")

    def test_pipeline_accepts_upload_source(self):
        from common import factsheet_source_ok, load_cfg, source_type_of
        cfg = load_cfg()
        self.assertTrue(factsheet_source_ok(f"upload:{self.uid}", cfg, PERIOD))
        self.assertFalse(factsheet_source_ok("upload:tidak-ada.png", cfg, PERIOD))
        self.assertFalse(factsheet_source_ok("upload:../factsheet.csv", cfg, PERIOD))
        self.assertFalse(factsheet_source_ok("https://random-blog.example/x", cfg, PERIOD))
        self.assertEqual(source_type_of(f"upload:{self.uid}"), "fact_sheet_mi")


class HttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fs.Handler.default_period = PERIOD
        fs.Handler.log_message = lambda *a: None
        cls.srv = fs.ThreadingHTTPServer(("127.0.0.1", 0), fs.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_flow(self):
        with urllib.request.urlopen(self.base + f"/reports/{PERIOD}.html") as r:
            self.assertEqual(r.read(), b"<html>dash</html>")
        with urllib.request.urlopen(self.base + "/api/health") as r:
            h = json.loads(r.read())
        self.assertIn("mgmt_fee", h["fields"])
        self.assertNotIn("benchmark_series", h["fields"])

        body = {"period": PERIOD, "media_type": "image/png", "data_b64": base64.b64encode(PNG).decode(),
                "filename": "MSA Oktober.png"}
        with mock.patch.object(fs, "llm_ready", return_value=False):
            code, j = self.post("/api/ocr", body)
        self.assertEqual(code, 502)
        self.assertIn(".env", j["error"])

        with mock.patch.object(fs, "llm_ready", return_value=True), \
                mock.patch.object(fs, "run_ocr", return_value=dict(FAKE_OCR)) as m:
            code, j = self.post("/api/ocr", body)
        self.assertEqual(code, 200, j)
        m.assert_called_once()
        self.assertEqual(j["suggest"][0]["fund_id"], "F1")
        self.assertEqual(j["ocr"]["fields"][0]["value"], "2.00")
        self.assertEqual(j["upload_id"], "MSA Oktober.png")

        code, j2 = self.post("/api/factsheet/save", {"period": PERIOD, "upload_id": j["upload_id"], "fund_id": "F1",
                                                     "as_of_date": "2030-12-31",
                                                     "rows": [{"field": "mgmt_fee", "value": "2.00"}]})
        self.assertEqual(code, 200, j2)
        self.assertEqual((j2["saved"], j2["source"]), (1, "upload:MSA Oktober.png"))

        code, j3 = self.post("/api/ocr", {**body, "media_type": "text/html"})
        self.assertEqual(code, 400)


class FakeGateway(fs.BaseHTTPRequestHandler):
    """Gateway LLM palsu: mode 'anthropic' (hanya /v1/messages) atau 'openai' (hanya /v1/chat/completions)."""
    mode, strict_ok, calls = "anthropic", True, []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGateway.calls.append((self.path, self.headers.get("Authorization"), self.headers.get("x-api-key"), body))
        payload = json.dumps({k: v for k, v in FAKE_OCR.items() if not k.startswith("_")})
        if self.mode == "anthropic" and self.path == "/v1/messages":
            if "output_config" in body and not self.strict_ok:
                return self._send(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "output_config not supported"}})
            return self._send(200, {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                                    "content": [{"type": "text", "text": payload}], "stop_reason": "end_turn",
                                    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}})
        if self.mode == "openai" and self.path == "/v1/chat/completions":
            if "response_format" in body and not self.strict_ok:
                return self._send(400, {"error": {"message": "response_format unsupported"}})
            return self._send(200, {"id": "cc_1", "model": body["model"], "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "```json\n" + payload + "\n```"}}]})
        self._send(404, {"error": {"type": "not_found_error", "message": "Not Found"}})

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


class GatewayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = fs.ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def ocr(self, mode, fmt="auto", strict_ok=True, media="image/png", pdf_mode="auto"):
        FakeGateway.mode, FakeGateway.strict_ok, FakeGateway.calls = mode, strict_ok, []
        env = {"LLM_BASE_URL": self.base, "LLM_API_KEY": "k-test", "LLM_MODEL": "some-model", "LLM_API_FORMAT": fmt,
               "LLM_PDF_MODE": pdf_mode}
        with mock.patch.dict(os.environ, env):
            return fs.run_ocr(blank_pdf(2) if media == "application/pdf" else PNG, media)

    def test_anthropic_format(self):
        out = self.ocr("anthropic")
        self.assertEqual((out["_api"], out["_model"]), ("anthropic", "some-model"))
        self.assertEqual(out["fields"][0]["field"], "mgmt_fee")
        path, bearer, xkey, body = FakeGateway.calls[0]
        self.assertEqual(path, "/v1/messages")                 # bukan /v1/v1/messages
        self.assertEqual((bearer, xkey), ("Bearer k-test", "k-test"))
        self.assertNotIn("fallbacks", body)                    # beta resmi tidak dikirim ke gateway

    def test_anthropic_without_structured_outputs(self):
        out = self.ocr("anthropic", strict_ok=False)
        self.assertEqual(out["fund_name"], "Manulife Saham Andalan")
        self.assertEqual(len(FakeGateway.calls), 2)
        self.assertIn("JSON Schema", FakeGateway.calls[1][3]["system"])

    def test_auto_switches_to_openai(self):
        out = self.ocr("openai", strict_ok=False, media="application/pdf", pdf_mode="native")
        self.assertEqual(out["_api"], "openai")
        self.assertEqual(out["as_of_date"], "2030-12-31")
        paths = [c[0] for c in FakeGateway.calls]
        self.assertEqual(paths, ["/v1/messages", "/v1/chat/completions", "/v1/chat/completions"])
        self.assertEqual(FakeGateway.calls[-1][3]["messages"][1]["content"][0]["type"], "file")

    def test_pdf_sent_as_page_images_to_gateway(self):
        out = self.ocr("anthropic", media="application/pdf")
        self.assertEqual(out["_input"], "PDF dikirim sebagai 2 gambar halaman")
        content = FakeGateway.calls[0][3]["messages"][0]["content"]
        self.assertEqual([c["type"] for c in content], ["image", "image", "text"])
        self.assertTrue(base64.b64decode(content[0]["source"]["data"]).startswith(b"\x89PNG"))

    def test_broken_pdf_reports_clearly(self):
        with mock.patch.dict(os.environ, {"LLM_BASE_URL": self.base, "LLM_API_KEY": "k"}), \
                self.assertRaisesRegex(fs.OcrError, "PDF tidak bisa dibuka"):
            fs.run_ocr(b"not a pdf", "application/pdf")

    def test_wrong_format_reports_clearly(self):
        with self.assertRaisesRegex(fs.OcrError, "tidak menerima format anthropic"):
            self.ocr("openai", fmt="anthropic")

    def test_parse_json_flat_shape_from_gateway(self):
        # bentuk yang benar-benar dikembalikan gateway yang mengabaikan skema
        raw = json.dumps({"as_of_date": {"value": "2026-10-31", "evidence": "Per 31 Oktober 2026", "confidence": "high"},
                          "management_fee": {"value": "1.75", "evidence": "Maks. 1,75%", "confidence": "high"},
                          "ytm": {"value": "6.84", "evidence": "YTM 6,84%", "confidence": "high"},
                          "currency": "Rupiah (IDR)", "nav": {"value": "1500"}, "notes": "cek"})
        out = fs.parse_json(raw)
        self.assertEqual((out["as_of_date"], out["currency"], out["notes"]), ("2026-10-31", "IDR", "cek"))
        self.assertEqual({f["field"]: f["value"] for f in out["fields"]}, {"mgmt_fee": "1.75", "portfolio_ytm": "6.84"})

    def test_parse_json_filters_unknown_fields(self):
        out = fs.parse_json('Here: {"fields":[{"field":"ret_1y","value":"9"},{"field":"aum","value":"1"}]}')
        self.assertEqual([f["field"] for f in out["fields"]], ["aum"])


class UrlOverrideTest(unittest.TestCase):
    """url_override.csv per periode menggantikan URL default; domain tetap wajib allowlist."""
    BCA = "https://www.bca.co.id/-/media/files/others/investasi/ffs/contoh.pdf"
    SMBCI = "https://www.smbci.com/pdf/sinaya/investment-product/2030-12/contoh--nov-2030.pdf"

    def setUp(self):
        import fetch_factsheets as ff
        self.ff = ff
        ff.ROOT = TMP
        self.d = TMP / "data/raw" / PERIOD / "factsheets"
        shutil.rmtree(self.d, ignore_errors=True)
        (TMP / "config/factsheet_sources.csv").write_text(
            "fund_id,fund_name,mi,peer_group,factsheet_url,product_page,note\n"
            f"F1,Manulife Saham Andalan,MI,Saham-IDR,{self.BCA},,\nF2,Manulife Dana Kas II,MI,Pasar Uang-IDR,{self.BCA},,\n")
        (TMP / "data/raw" / PERIOD / "factsheet.csv").write_text("fund_id,field,value,source_url,as_of_date\n")

    def download(self):
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        calls, gaps = [], []
        def fake(req, timeout=None, context=None):
            calls.append(req.full_url)
            return Resp(blank_pdf(1))
        with mock.patch.object(self.ff.urllib.request, "urlopen", side_effect=fake):
            self.ff.download(PERIOD, common.load_cfg(), gaps)
        return calls, gaps

    def test_template_created_then_override_wins(self):
        calls, _ = self.download()
        self.assertTrue((self.d / "url_override.csv").exists())          # template dibuat otomatis
        self.assertEqual(sorted(calls), [self.BCA, self.BCA])
        (self.d / "url_override.csv").write_text(
            f"fund_id,factsheet_url,note\nF1,{self.SMBCI},edisi terbaru\nF2,https://contoh-blog.example/x.pdf,\n")
        calls, gaps = self.download()                                    # file lama belum terpakai -> unduh ulang
        self.assertIn(self.SMBCI, calls)
        self.assertNotIn("https://contoh-blog.example/x.pdf", calls)
        self.assertTrue(any("di luar allowlist" in g[2] for g in gaps))
        idx = (self.d / "index.csv").read_text()
        self.assertIn(f"F1,F1.pdf,{self.SMBCI}", idx)
        self.assertEqual(idx.count("F1,F1.pdf"), 1)                       # entri lama diganti, tidak dobel

    def test_distributor_domains_allowlisted(self):
        cfg = common.load_cfg()
        for u in (self.SMBCI, "https://www.dbs.com/id/x.pdf", self.BCA):
            self.assertTrue(common.domain_allowed(u, cfg), u)
        self.assertFalse(common.domain_allowed("https://contoh-blog.example/x.pdf", cfg))


class OcrPendingTest(unittest.TestCase):
    """fetch_factsheets.py --ocr: PDF scan -> usulan (ocr_pending.csv) -> dicek di dashboard -> factsheet.csv."""
    URL = "https://www.manulifeim.co.id/content/dam/ffs/F1.pdf"

    def setUp(self):
        import hashlib
        import fetch_factsheets as ff
        self.ff = ff
        ff.ROOT = TMP
        self.d = TMP / "data/raw" / PERIOD / "factsheets"
        shutil.rmtree(self.d, ignore_errors=True)
        self.d.mkdir(parents=True)
        pdf = blank_pdf(1)                                   # tanpa teks = "hasil scan"
        (self.d / "F1.pdf").write_bytes(pdf)
        (self.d / "index.csv").write_text("fund_id,file,source_url,retrieved_at_utc,sha256\n"
                                          f"F1,F1.pdf,{self.URL},2030-12-31,{hashlib.sha256(pdf).hexdigest()}\n")
        (TMP / "data/raw" / PERIOD / "factsheet.csv").write_text(
            "fund_id,field,value,source_url,as_of_date\nF2,mgmt_fee,1,upload:x.png,2030-12-31\n")
        self.ocr = dict(FAKE_OCR, fields=[
            {"field": "mgmt_fee", "value": "2,00", "confidence": "high", "evidence": "Maks. 2,00%"},
            {"field": "aum", "value": "1.234,5", "confidence": "medium", "evidence": "Rp 1.234,5"}])

    def run_extract(self, ocr_out, ocr=True):
        gaps = []
        with mock.patch.object(fs, "llm_ready", return_value=True), \
                mock.patch.object(fs, "load_env", return_value={}), \
                mock.patch.object(fs, "run_ocr", return_value=ocr_out) as m:
            self.ff.extract(PERIOD, common.load_cfg(), gaps, ocr=ocr)
        return m, gaps

    def fs_rows(self):
        return (TMP / "data/raw" / PERIOD / "factsheet.csv").read_text().strip().splitlines()

    def test_without_ocr_flag_only_gap(self):
        m, gaps = self.run_extract(self.ocr, ocr=False)
        m.assert_not_called()
        self.assertTrue(any("--ocr" in g[2] for g in gaps))
        self.assertFalse((self.d / "ocr_pending.csv").exists())

    def test_pending_then_review_saves_with_official_url(self):
        m, gaps = self.run_extract(self.ocr)
        m.assert_called_once()
        self.assertEqual(len(self.fs_rows()), 2)             # factsheet.csv TIDAK diisi langsung
        items = fs.load_pending(PERIOD)
        self.assertEqual([(i["fund_id"], i["as_of_date"], len(i["fields"])) for i in items], [("F1", "2030-12-31", 2)])
        self.assertEqual(items[0]["fields"][1]["value"], "1234.5")

        m2, _ = self.run_extract(self.ocr)                   # file sama (sha256) -> hasil OCR lama dipakai
        m2.assert_not_called()

        r = fs.save_pending(PERIOD, "F1", "2030-12-31", [{"field": "mgmt_fee", "value": "2"}])
        self.assertEqual((r["saved"], r["source"]), (1, self.URL))
        self.assertIn(f"F1,mgmt_fee,2,{self.URL},2030-12-31", self.fs_rows())
        self.assertEqual(fs.load_pending(PERIOD), [])
        with self.assertRaisesRegex(fs.InputError, "tidak ada usulan"):
            fs.save_pending(PERIOD, "F1", "2030-12-31", [{"field": "mgmt_fee", "value": "2"}])

        self.run_extract(self.ocr)                           # run berikutnya tidak menghapus baris yang sudah dicek
        self.assertIn(f"F1,mgmt_fee,2,{self.URL},2030-12-31", self.fs_rows())

    def test_wrong_month_rejected(self):
        _, gaps = self.run_extract(dict(self.ocr, as_of_date="2030-11-30"))
        self.assertEqual(fs.load_pending(PERIOD), [])
        self.assertTrue(any("bukan 2030-12" in g[2] for g in gaps))

    def test_http_pending_and_pdf_preview(self):
        self.run_extract(self.ocr)
        fs.Handler.default_period = PERIOD
        srv = fs.ThreadingHTTPServer(("127.0.0.1", 0), fs.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with urllib.request.urlopen(base + "/api/pending") as r:
                self.assertEqual(json.loads(r.read())["items"][0]["source_url"], self.URL)
            with urllib.request.urlopen(base + f"/raw/{PERIOD}/factsheets/F1.pdf") as r:
                self.assertTrue(r.read().startswith(b"%PDF"))
            for bad in (f"/raw/{PERIOD}/factsheets/index.csv", f"/raw/{PERIOD}/factsheets/..%2Ffactsheet.csv"):
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(base + bad)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
