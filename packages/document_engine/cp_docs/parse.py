"""Upload validation and text extraction with page-level provenance.

Documents are untrusted input. Type is decided from content (magic bytes and container structure),
never from the file name alone. Active content is rejected rather than stripped.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field

ALLOWED = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "txt": "text/plain",
    "csv": "text/csv",
    "png": "image/png",
    "jpg": "image/jpeg",
    "eml": "message/rfc822",
}
IMAGE_KINDS = {"png", "jpg"}
MAX_PAGES = 200
MAX_ZIP_RATIO = 120  # decompression-bomb guard
MAX_ZIP_ENTRIES = 2000
MAX_UNCOMPRESSED = 200 * 1024 * 1024


class RejectedUpload(ValueError):
    def __init__(self, message: str, code: str = "rejected"):
        super().__init__(message)
        self.code = code


@dataclass
class Page:
    page_no: int
    text: str
    ocr: bool = False


@dataclass
class ParsedDoc:
    kind: str
    mime: str
    pages: list[Page]
    meta: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)


def sniff(data: bytes, filename: str = "") -> str:
    """Return the detected kind or raise. The extension must agree with the content."""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ext = {"jpeg": "jpg", "text": "txt", "md": "txt"}.get(ext, ext)
    head = data[:8]
    if head.startswith(b"%PDF-"):
        kind = "pdf"
    elif head.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif head.startswith(b"\xff\xd8\xff"):
        kind = "jpg"
    elif head.startswith(b"PK\x03\x04"):
        kind = _zip_kind(data)
    elif head.startswith((b"MZ", b"\x7fELF", b"\xd0\xcf\x11\xe0", b"#!")) or head[:4] in (b"\xca\xfe\xba\xbe",):
        raise RejectedUpload("executable or legacy binary formats are not accepted", "disallowed_type")
    else:
        try:
            sample = data[:4096].decode("utf-8")
        except UnicodeDecodeError:
            try:
                sample = data[:4096].decode("utf-16")
            except UnicodeDecodeError as e:
                raise RejectedUpload("unrecognised binary content", "disallowed_type") from e
        if "\x00" in sample:
            raise RejectedUpload("unrecognised binary content", "disallowed_type")
        kind = ext if ext in ("csv", "eml") else "txt"
    if ext and ext in ALLOWED and ext != kind and not (ext in ("txt", "csv", "eml") and kind in ("txt", "csv", "eml")):
        raise RejectedUpload(f"file extension .{ext} does not match detected content ({kind})", "type_mismatch")
    if ext and ext not in ALLOWED:
        raise RejectedUpload(f"file type .{ext} is not accepted", "disallowed_type")
    return kind


def check_archive(data: bytes, *, max_uncompressed: int = 50 * 1024 * 1024) -> None:
    """Refuse a zip container that is malformed or expands beyond the limits (used for XLSX imports)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise RejectedUpload("file is not a valid archive", "bad_archive") from e
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise RejectedUpload("archive has too many entries", "zip_bomb")
    total = sum(i.file_size for i in infos)
    if total > max_uncompressed or (len(data) and total / max(1, len(data)) > MAX_ZIP_RATIO):
        raise RejectedUpload("archive expands beyond the allowed size", "zip_bomb")


def _zip_kind(data: bytes) -> str:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise RejectedUpload("corrupt archive", "corrupt") from e
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        raise RejectedUpload("archive has too many entries", "zip_bomb")
    total = sum(i.file_size for i in infos)
    if total > MAX_UNCOMPRESSED or (len(data) and total / max(1, len(data)) > MAX_ZIP_RATIO):
        raise RejectedUpload("archive expands beyond the allowed size", "zip_bomb")
    names = {i.filename for i in infos}
    if any(n.startswith(("/", "\\")) or ".." in n.replace("\\", "/").split("/") for n in names):
        raise RejectedUpload("archive contains unsafe paths", "unsafe_archive")
    lowered = {n.lower() for n in names}
    if any(n.endswith("vbaproject.bin") for n in lowered):
        raise RejectedUpload("documents with macros are not accepted", "macros")
    if any("oleobject" in n or n.endswith(".exe") for n in lowered):
        raise RejectedUpload("documents with embedded objects are not accepted", "embedded_object")
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    raise RejectedUpload("only DOCX and XLSX archives are accepted", "disallowed_type")


def scan(data: bytes, kind: str) -> dict:
    """Static safety scan. Returns ``{"status": "clean"|"blocked", "findings": [...]}``."""
    findings: list[str] = []
    if kind == "pdf":
        for marker, label in ((b"/JavaScript", "embedded JavaScript"), (b"/JS ", "embedded JavaScript"),
                              (b"/Launch", "launch action"), (b"/EmbeddedFile", "embedded file"),
                              (b"/OpenAction", "automatic action"), (b"/RichMedia", "rich media")):
            if marker in data and label not in findings:
                findings.append(label)
    if data.count(b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR"):
        findings.append("EICAR test signature")
    blocking = [f for f in findings if f != "automatic action"]
    return {"status": "blocked" if blocking else "clean", "findings": findings}


_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st",
              "\ufb06": "st"}


def _clean(text: str) -> str:
    for lig, plain in _LIGATURES.items():
        text = text.replace(lig, plain)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u200b", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip("\n")


def parse_document(data: bytes, filename: str = "", *, ocr: Callable[[bytes], str] | None = None) -> ParsedDoc:
    """Extract text page by page. ``ocr`` is an optional callable used for images and scanned PDF pages."""
    kind = sniff(data, filename)
    mime = ALLOWED[kind]
    warnings: list[str] = []
    if kind == "pdf":
        import pymupdf as fitz

        try:
            doc = fitz.open(stream=data, filetype="pdf")
        except Exception as e:  # noqa: BLE001 - PyMuPDF raises several types
            raise RejectedUpload("PDF could not be opened", "corrupt") from e
        if doc.needs_pass:
            raise RejectedUpload("password-protected PDFs are not accepted", "encrypted")
        if doc.page_count > MAX_PAGES:
            raise RejectedUpload(f"PDF has more than {MAX_PAGES} pages", "too_large")
        pages = []
        for i, page in enumerate(doc, start=1):
            text = _clean(page.get_text("text", sort=True))
            used_ocr = False
            if len(text) < 20 and ocr is not None:
                pix = page.get_pixmap(dpi=200)
                recognised = _clean(ocr(pix.tobytes("png")))
                used_ocr = bool(recognised)
                if used_ocr:
                    text = recognised
                else:   # say so: an empty page must not look like a page that was read
                    warnings.append(f"page {i} has no selectable text and no text was recognised in its image "
                                    "(OCR is not installed, is switched off, or found nothing readable)")
            elif len(text) < 20:
                warnings.append(f"page {i} has no selectable text and OCR is unavailable")
            pages.append(Page(i, text, used_ocr))
        meta = {"page_count": doc.page_count}
        doc.close()
        return ParsedDoc(kind, mime, pages, meta, warnings)
    if kind == "docx":
        return ParsedDoc(kind, mime, _docx_pages(data), {"page_count_estimated": True}, warnings)
    if kind == "xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        pages = []
        for i, ws in enumerate(wb.worksheets, start=1):
            rows = []
            for r, row in enumerate(ws.iter_rows(values_only=True)):
                if r >= 5000:
                    warnings.append(f"sheet {ws.title} truncated at 5000 rows")
                    break
                rows.append("\t".join("" if c is None else str(c) for c in row))
            pages.append(Page(i, _clean("\n".join(rows))))
        return ParsedDoc(kind, mime, pages, {"sheets": [ws.title for ws in wb.worksheets]}, warnings)
    if kind in IMAGE_KINDS:
        if ocr is None:
            return ParsedDoc(kind, mime, [Page(1, "", False)], {}, ["OCR is unavailable; image stored without text"])
        text = _clean(ocr(data))
        if not text:
            warnings.append("no text was recognised in the image (OCR is not installed, is switched off, or found "
                            "nothing readable); the image is stored without text")
        return ParsedDoc(kind, mime, [Page(1, text, bool(text))], {}, warnings)
    text = _decode(data)
    if kind == "csv":
        rows = list(csv.reader(io.StringIO(text)))
        return ParsedDoc(kind, mime, [Page(1, _clean("\n".join("\t".join(r) for r in rows)))], {"rows": len(rows)},
                         warnings)
    # plain text: form feeds are page breaks
    chunks = text.split("\f")
    return ParsedDoc(kind, mime, [Page(i, _clean(c)) for i, c in enumerate(chunks, start=1)], {}, warnings)


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _docx_pages(data: bytes) -> list[Page]:
    """DOCX has no fixed pagination. Pages are split at explicit page breaks and section breaks,
    which is what a reader sees in the common case; the result is flagged as estimated."""
    import docx
    from docx.oxml.ns import qn

    document = docx.Document(io.BytesIO(data))
    pages: list[list[str]] = [[]]
    body = document.element.body
    for child in body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            texts: list[str] = []
            for node in child.iter():
                ntag = node.tag.rsplit("}", 1)[-1]
                if ntag == "t" and node.text:
                    texts.append(node.text)
                elif ntag == "tab":
                    texts.append("\t")
                elif ntag == "br":
                    if node.get(qn("w:type")) == "page":
                        pages[-1].append("".join(texts))
                        texts = []
                        pages.append([])
                    else:
                        texts.append("\n")
                elif ntag == "lastRenderedPageBreak" and "".join(texts).strip() == "" and pages[-1]:
                    pages.append([])
            pages[-1].append("".join(texts))
            if child.find(".//" + qn("w:sectPr")) is not None and pages[-1]:
                pages.append([])
        elif tag == "tbl":
            for row in child.iter(qn("w:tr")):
                cells = []
                for cell in row.iter(qn("w:tc")):
                    cells.append(" ".join(t.text or "" for t in cell.iter(qn("w:t"))))
                pages[-1].append("\t".join(cells))
    out = [Page(i, _clean("\n".join(lines))) for i, lines in enumerate(pages, start=1)]
    return [p for p in out if p.text or p.page_no == 1] or [Page(1, "")]
