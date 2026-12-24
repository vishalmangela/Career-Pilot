"""DOCX and PDF rendering.

Layout rules (ATS-safe): one column, selectable text, standard section headings, readable dates,
contact details in the body (never in a header or footer), no tables, text boxes, images or hidden text.
"""

from __future__ import annotations

import io
import re
import unicodedata
from datetime import date

from .resume import LetterContent, ResumeContent

HEADINGS = {
    "summary": "Professional Summary",
    "highlights": "Career Highlights",
    "competencies": "Core Competencies",
    "experience": "Professional Experience",
    "education": "Education",
    "certifications": "Certifications",
}
PAGE_W, PAGE_H = 595.0, 842.0  # A4 in points
MARGIN = {"one_page": 34.0, "two_page": 42.0, "executive": 44.0}
BASE_PT = {"one_page": 9.2, "two_page": 10.0, "executive": 10.2}


_EXPORT_MAP = {"\u20b9": "INR ", "\u00a0": " ", "\u200b": "", "\u2011": "-", "\ufb01": "fi", "\ufb02": "fl",
               "\ufb00": "ff", "\ufb03": "ffi", "\ufb04": "ffl"}


def export_text(text: str) -> str:
    """Normalise text identically for DOCX and PDF so both exports carry the same characters."""
    for a, b in _EXPORT_MAP.items():
        text = text.replace(a, b)
    out = []
    for ch in text:
        if ord(ch) < 0x250 or ch in "\u2022\u2013\u2014\u2018\u2019\u201c\u201d\u00b7\u2026\n":
            out.append(ch)
        else:
            out.append(unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode() or "?")
    return re.sub(r"[ \t]{2,}", " ", "".join(out))


def sanitize_part(value: str, limit: int = 40) -> str:
    v = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    v = re.sub(r"[^A-Za-z0-9]+", "", v.title().replace(" ", "")) if " " in v or not v.isalnum() else v
    return v[:limit] or "NA"


def export_basename(candidate: str, employer: str, role: str, on: date, version: int) -> str:
    """``Candidate_Employer_Role_YYYYMMDD_vNN`` with every part sanitised to ASCII letters and digits."""
    if version < 1:
        raise ValueError("version starts at 1")
    return "_".join([sanitize_part(candidate), sanitize_part(employer), sanitize_part(role),
                     on.strftime("%Y%m%d"), f"v{version:02d}"])


# ----------------------------------------------------------------------------- DOCX


def _docx_base(length: str):
    import docx
    from docx.shared import Pt

    document = docx.Document()
    sec = document.sections[0]
    sec.page_width, sec.page_height = Pt(PAGE_W), Pt(PAGE_H)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Pt(MARGIN[length]))
    style = document.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(BASE_PT[length])
    style.paragraph_format.space_after = Pt(2)
    style.paragraph_format.space_before = Pt(0)
    return document


def _para(document, text: str, *, bold: bool = False, size: float | None = None, align: str | None = None,
          space_before: float = 0, space_after: float = 2, style: str | None = None, italic: bool = False):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    p = document.add_paragraph(style=style) if style else document.add_paragraph()
    run = p.add_run(export_text(text))
    run.bold = bold
    run.italic = italic
    if size:
        run.font.size = Pt(size)
    if align == "center":
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(space_after)
    return p


def render_resume_docx(content: ResumeContent) -> bytes:
    length = content.meta.get("length", "two_page")
    base = BASE_PT[length]
    d = _docx_base(length)
    _para(d, content.name, bold=True, size=base + 7, space_after=1)
    _para(d, content.headline, size=base + 0.5, space_after=1)
    if content.contact:
        _para(d, " | ".join(c.text for c in content.contact), space_after=4)

    def heading(key: str) -> None:
        _para(d, HEADINGS[key].upper(), bold=True, size=base + 1, space_before=6, space_after=2)

    if content.summary:
        heading("summary")
        _para(d, " ".join(c.text for c in content.summary))
    if content.highlights:
        heading("highlights")
        for c in content.highlights:
            _para(d, c.text, style="List Bullet", space_after=1)
    if content.competencies:
        heading("competencies")
        _para(d, " • ".join(c.text for c in content.competencies))
    if content.experience:
        heading("experience")
        for r in content.experience:
            head = " | ".join(x for x in (r.title, r.employer, r.location) if x)
            _para(d, head, bold=True, space_before=3, space_after=0)
            _para(d, r.dates, italic=True, space_after=1)
            for b in r.bullets:
                _para(d, b.text, style="List Bullet", space_after=1)
    if content.education:
        heading("education")
        for c in content.education:
            _para(d, c.text, space_after=1)
    if content.certifications:
        heading("certifications")
        for c in content.certifications:
            _para(d, c.text, space_after=1)
    d.core_properties.title = f"{content.name} - Resume"
    d.core_properties.author = content.name
    d.core_properties.keywords = ""  # no keyword metadata: nothing hidden from the reader
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def render_letter_docx(content: LetterContent) -> bytes:
    d = _docx_base("two_page")
    _para(d, content.name, bold=True, size=14, space_after=1)
    if content.contact:
        _para(d, " | ".join(c.text for c in content.contact), space_after=10)
    _para(d, content.date_line, space_after=8)
    _para(d, content.employer, space_after=8)
    _para(d, f"Subject: Application for {content.role_title}", bold=True, space_after=8)
    _para(d, content.salutation, space_after=6)
    for p in content.paragraphs:
        _para(d, p.text, space_after=6)
    _para(d, content.closing, space_before=6, space_after=12)
    _para(d, content.name)
    d.core_properties.title = f"{content.name} - Cover letter"
    d.core_properties.author = content.name
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------- PDF
#
# Pages are laid out with PyMuPDF's TextWriter, one glyph per character. The HTML "Story" engine is not
# used for exports because it substitutes ligature glyphs (U+FB01 "fi" and friends), which many résumé
# parsers extract as separate code points and then fail to match against keywords such as "Certified".


class _Pdf:
    LEADING = 1.24

    def __init__(self, margin: float, base: float):
        import pymupdf as fitz

        self._fitz = fitz
        self.margin, self.base = margin, base
        self.fonts = {"r": fitz.Font("helv"), "b": fitz.Font("hebo"), "i": fitz.Font("heit")}
        self.doc = fitz.open()
        self.page = None
        self.tw = None
        self.y = margin
        self._new_page()

    def _new_page(self) -> None:
        if self.tw is not None:
            self.tw.write_text(self.page)
        self.page = self.doc.new_page(width=PAGE_W, height=PAGE_H)
        self.tw = self._fitz.TextWriter(self.page.rect, color=(0.07, 0.07, 0.07))
        self.y = self.margin

    def _wrap(self, text: str, font, size: float, width: float) -> list[str]:
        lines: list[str] = []
        for raw in text.split("\n"):
            cur = ""
            for word in raw.split():
                cand = f"{cur} {word}" if cur else word
                if font.text_length(cand, fontsize=size) <= width or not cur:
                    cur = cand
                else:
                    lines.append(cur)
                    cur = word
            lines.append(cur)
        return lines or [""]

    def para(self, text: str, *, size: float | None = None, style: str = "r", bullet: bool = False,
             before: float = 0, after: float = 2, keep: float = 0) -> None:
        size = size or self.base
        font = self.fonts[style]
        hang = size * 1.15 if bullet else 0
        width = PAGE_W - 2 * self.margin - hang
        lines = self._wrap(export_text(text), font, size, width)
        line_h = size * self.LEADING
        bottom = PAGE_H - self.margin
        if self.y > self.margin:
            self.y += before
        if self.y + line_h * min(len(lines), 2) + keep > bottom:
            self._new_page()
        for i, line in enumerate(lines):
            if self.y + line_h > bottom:
                self._new_page()
            baseline = self.y + size * 0.92
            if bullet and i == 0:
                self.tw.append((self.margin, baseline), "•", font=self.fonts["r"], fontsize=size)
            if line:
                self.tw.append((self.margin + hang, baseline), line, font=font, fontsize=size)
            self.y += line_h
        self.y += after

    def finish(self, title: str, author: str) -> bytes:
        self.tw.write_text(self.page)
        self.doc.set_metadata({"title": title, "author": author, "keywords": "", "producer": "CareerPilot AI",
                               "creator": "CareerPilot AI"})
        out = self.doc.tobytes(deflate=True, garbage=3)
        self.doc.close()
        return out


def render_resume_pdf(content: ResumeContent) -> bytes:
    length = content.meta.get("length", "two_page")
    base = BASE_PT[length]
    pdf = _Pdf(MARGIN[length], base)
    pdf.para(content.name, size=base + 7, style="b", after=1)
    pdf.para(content.headline, size=base + 0.5, after=1)
    if content.contact:
        pdf.para(" | ".join(c.text for c in content.contact), after=4)

    def heading(key: str) -> None:
        pdf.para(HEADINGS[key].upper(), size=base + 1, style="b", before=6, after=2, keep=base * 3)

    if content.summary:
        heading("summary")
        pdf.para(" ".join(c.text for c in content.summary))
    if content.highlights:
        heading("highlights")
        for c in content.highlights:
            pdf.para(c.text, bullet=True, after=1)
    if content.competencies:
        heading("competencies")
        pdf.para(" • ".join(c.text for c in content.competencies))
    if content.experience:
        heading("experience")
        for r in content.experience:
            head = " | ".join(x for x in (r.title, r.employer, r.location) if x)
            pdf.para(head, style="b", before=3, after=0, keep=base * 3)
            pdf.para(r.dates, style="i", after=1)
            for b in r.bullets:
                pdf.para(b.text, bullet=True, after=1)
    if content.education:
        heading("education")
        for c in content.education:
            pdf.para(c.text, after=1)
    if content.certifications:
        heading("certifications")
        for c in content.certifications:
            pdf.para(c.text, after=1)
    return pdf.finish(f"{content.name} - Resume", content.name)


def render_letter_pdf(content: LetterContent) -> bytes:
    pdf = _Pdf(56.0, 10.5)
    pdf.para(content.name, size=14, style="b", after=1)
    if content.contact:
        pdf.para(" | ".join(c.text for c in content.contact), after=10)
    pdf.para(content.date_line, after=8)
    pdf.para(content.employer, after=8)
    pdf.para(f"Subject: Application for {content.role_title}", style="b", after=8)
    pdf.para(content.salutation, after=6)
    for p in content.paragraphs:
        pdf.para(p.text, after=6)
    pdf.para(content.closing, before=6, after=12)
    pdf.para(content.name)
    return pdf.finish(f"{content.name} - Cover letter", content.name)


def render_text_pdf(title: str, lines: list[str], *, author: str = "CareerPilot AI") -> bytes:
    """Simple report PDF (used for report exports). A line starting with ``# `` is a heading."""
    pdf = _Pdf(42.0, 9.5)
    pdf.para(title, size=15, style="b", after=6)
    for ln in lines:
        if ln.startswith("# "):
            pdf.para(ln[2:], size=11, style="b", before=6, after=2, keep=24)
        else:
            pdf.para(ln, after=1)
    return pdf.finish(title, author)
