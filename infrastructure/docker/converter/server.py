"""CareerPilot document converter: a tiny HTTP wrapper around LibreOffice (DOCX -> PDF) and Tesseract (image -> text).

It exists so that untrusted office documents are never opened inside the API process. The container it runs in
has no route to anything (an ``internal`` network), a read-only root filesystem, no capabilities and hard memory,
CPU and process limits; this file adds per-request limits on top.

Contract (the API's side is ``cp_api.domain.studio.convert_docx``):

    POST /convert   body: DOCX bytes, content-type application/vnd.openxmlformats-officedocument.wordprocessingml.document
                    -> 200 application/pdf
    POST /ocr       body: PNG/JPEG/TIFF bytes, optional ?lang=eng  -> 200 text/plain; charset=utf-8
    GET  /healthz   -> 200 {"status": "ok", "service": "careerpilot-converter", ...}

Only the Python standard library is used. Nothing from a request is logged: one line per request with the route,
status, sizes and duration.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PORT = int(os.environ.get("CONVERTER_PORT", "4105"))
MAX_BYTES = int(os.environ.get("CONVERTER_MAX_MB", "20")) * 1024 * 1024
CONVERT_TIMEOUT_S = int(os.environ.get("CONVERTER_TIMEOUT_S", "75"))  # the API gives up after 90 s
OCR_TIMEOUT_S = int(os.environ.get("CONVERTER_OCR_TIMEOUT_S", "45"))
WORK_ROOT = Path(os.environ.get("CONVERTER_WORK_DIR", tempfile.gettempdir()))
SLOTS = threading.BoundedSemaphore(int(os.environ.get("CONVERTER_CONCURRENCY", "2")))
LANG_RE = re.compile(r"^[a-z]{3}(\+[a-z]{3}){0,3}$")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# LibreOffice profile settings for every conversion: macros can never run, nothing is fetched, no Java.
PROFILE_XCU = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Java"><prop oor:name="Enabled" oor:op="fuse"><value>false</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Misc"><prop oor:name="FirstRun" oor:op="fuse"><value>false</value></prop></item>
</oor:items>
"""


class Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _run(cmd: list[str], *, cwd: Path, timeout: int, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run a tool in its own process group and kill the whole group when it overruns."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "TMPDIR": str(cwd), "LANG": "C.UTF-8"}
    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,  # noqa: S603
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        with_suppress_kill(proc.pid)
        proc.communicate()
        raise Refused(504, "timeout", "the conversion took too long") from None
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def with_suppress_kill(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        pass


def convert_docx(data: bytes) -> bytes:
    if data[:4] != b"PK\x03\x04":
        raise Refused(415, "not_docx", "the body is not a DOCX file")
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise Refused(503, "unavailable", "LibreOffice is not installed in this image")
    work = Path(tempfile.mkdtemp(prefix="conv-", dir=WORK_ROOT))
    try:
        profile = work / "profile"
        (profile / "user").mkdir(parents=True)
        (profile / "user" / "registrymodifications.xcu").write_text(PROFILE_XCU, encoding="utf-8")
        src = work / "input.docx"
        src.write_bytes(data)
        out_dir = work / "out"
        out_dir.mkdir()
        r = _run([soffice, "--headless", "--norestore", "--nolockcheck", "--nodefault", "--nofirststartwizard", "--nologo",
                  f"-env:UserInstallation=file://{profile}", "--convert-to", "pdf:writer_pdf_Export", "--outdir", str(out_dir),
                  str(src)], cwd=work, timeout=CONVERT_TIMEOUT_S)
        pdf = out_dir / "input.pdf"
        if r.returncode != 0 or not pdf.exists():
            raise Refused(422, "conversion_failed", "LibreOffice could not convert this document")
        body = pdf.read_bytes()
        if body[:5] != b"%PDF-":
            raise Refused(422, "conversion_failed", "LibreOffice did not produce a PDF")
        return body
    finally:
        shutil.rmtree(work, ignore_errors=True)


def ocr_image(data: bytes, lang: str) -> bytes:
    if not LANG_RE.match(lang):
        raise Refused(400, "bad_language", "lang must look like 'eng' or 'eng+hin'")
    kinds = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")
    if not data.startswith(kinds):
        raise Refused(415, "not_an_image", "the body is not a PNG, JPEG or TIFF image")
    exe = shutil.which("tesseract")
    if not exe:
        raise Refused(503, "unavailable", "Tesseract is not installed in this image")
    work = Path(tempfile.mkdtemp(prefix="ocr-", dir=WORK_ROOT))
    try:
        r = _run([exe, "stdin", "stdout", "-l", lang, "--psm", "6"], cwd=work, timeout=OCR_TIMEOUT_S, stdin=data)
        if r.returncode != 0:
            raise Refused(422, "ocr_failed", "Tesseract could not read this image")
        return r.stdout
    finally:
        shutil.rmtree(work, ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "careerpilot-converter/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:  # request lines are written by _done()
        return

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if status >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)

    def _problem(self, status: int, code: str, message: str) -> None:
        self._send(status, json.dumps({"error": {"code": code, "message": message}}).encode(), "application/json")

    def _done(self, route: str, status: int, size_in: int, size_out: int, started: float) -> None:
        print(json.dumps({"event": "converter.request", "route": route, "status": status, "bytes_in": size_in,
                          "bytes_out": size_out, "ms": round((time.perf_counter() - started) * 1000)}), flush=True)

    def do_GET(self) -> None:  # noqa: N802
        if urlsplit(self.path).path == "/healthz":
            ok = bool(shutil.which("soffice") or shutil.which("libreoffice"))
            body = {"status": "ok" if ok else "degraded", "service": "careerpilot-converter", "libreoffice": ok,
                    "tesseract": bool(shutil.which("tesseract"))}
            self._send(200 if ok else 503, json.dumps(body).encode(), "application/json")
            return
        self._problem(404, "not_found", "unknown path")

    def do_POST(self) -> None:  # noqa: N802
        started = time.perf_counter()
        url = urlsplit(self.path)
        route, size_in, size_out, status = url.path, 0, 0, 500
        try:
            if route not in ("/convert", "/ocr"):
                raise Refused(404, "not_found", "unknown path")
            try:
                size_in = int(self.headers.get("Content-Length") or "")
            except ValueError:
                raise Refused(411, "length_required", "Content-Length is required") from None
            if size_in <= 0:
                raise Refused(400, "empty", "the body is empty")
            if size_in > MAX_BYTES:
                raise Refused(413, "too_large", "the document is too large")
            data = self.rfile.read(size_in)
            if len(data) != size_in:
                raise Refused(400, "truncated", "the body ended early")
            if not SLOTS.acquire(timeout=20):
                raise Refused(429, "busy", "the converter is busy; retry shortly")
            try:
                if route == "/convert":
                    out, ctype = convert_docx(data), "application/pdf"
                else:
                    lang = (parse_qs(url.query).get("lang") or ["eng"])[0]
                    out, ctype = ocr_image(data, lang), "text/plain; charset=utf-8"
            finally:
                SLOTS.release()
            size_out, status = len(out), 200
            self._send(200, out, ctype)
        except Refused as e:
            status = e.status
            self._problem(e.status, e.code, e.message)
        except Exception as e:  # noqa: BLE001 - never leak details of an untrusted document
            status = 500
            print(json.dumps({"event": "converter.error", "route": route, "error_type": type(e).__name__}), flush=True)
            self._problem(500, "internal_error", "the conversion failed")
        finally:
            self._done(route, status, size_in, size_out, started)


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)  # noqa: S104 - reachable only on the internal network
    server.daemon_threads = True

    def stop(*_: object) -> None:  # graceful: finish what is running, then exit
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(json.dumps({"event": "converter.start", "port": PORT, "max_mb": MAX_BYTES // (1024 * 1024)}), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        print(json.dumps({"event": "converter.stop"}), flush=True)
    sys.exit(0)


if __name__ == "__main__":
    main()
