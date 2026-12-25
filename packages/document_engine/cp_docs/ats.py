"""Export validation and quality measurement.

Each export is re-read the way an applicant-tracking system would read it: the DOCX and the PDF are
both re-extracted to text, the essential fields and their reading order are compared, and the rendered
PDF pages are inspected for layout faults. A broken export is blocked instead of delivered.

Nothing here predicts or promises selection by any ATS; it measures parse fidelity and content quality.
"""

from __future__ import annotations

import difflib
import io
import re
from collections import Counter
from typing import Any

from cp_contracts.taxonomy import CERT_BY_KEY, SKILL_BY_KEY, find_certs, find_skills

from .extract import DEGREES
from .parse import parse_document
from .render import HEADINGS, PAGE_H, PAGE_W, export_text
from .resume import JDTerms, LetterContent, ResumeContent

DISCLAIMER = ("Parse-fidelity and content-quality measurements only. They do not predict or guarantee "
              "selection by any applicant-tracking system or employer.")


def _norm(text: str) -> str:
    text = text.replace("\u2022", " ").replace("•", " ")
    return re.sub(r"\s+", " ", re.sub(r"[^\w@.+%&/'’–-]+", " ", text)).strip().lower()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9@.+%&/'’-]+", text.lower())


def essential_fields(content: ResumeContent) -> list[tuple[str, str]]:
    """Fields an ATS must recover, in the order they appear in the document."""
    out: list[tuple[str, str]] = [("name", content.name)]
    out += [("contact", c.text) for c in content.contact]
    for key in ("summary", "highlights", "competencies"):
        if getattr(content, key):
            out.append(("heading", HEADINGS[key].upper()))
    if content.experience:
        out.append(("heading", HEADINGS["experience"].upper()))
        for r in content.experience:
            out += [("title", r.title), ("employer", r.employer), ("dates", r.dates)]
    if content.education:
        out.append(("heading", HEADINGS["education"].upper()))
        out += [("education", c.text) for c in content.education]
    if content.certifications:
        out.append(("heading", HEADINGS["certifications"].upper()))
        out += [("certification", c.text) for c in content.certifications]
    return [(k, export_text(v)) for k, v in out if v]


def _positions(fields: list[tuple[str, str]], text_norm: str) -> list[int]:
    pos, cursor = [], 0
    for _, value in fields:
        needle = _norm(value)
        i = text_norm.find(needle, cursor) if needle else -1
        if i < 0:
            i = text_norm.find(needle)
        pos.append(i)
        if i >= 0 and i >= cursor:
            cursor = i
    return pos


def inspect_pdf(pdf: bytes, *, max_pages: int | None = None) -> dict[str, Any]:
    """Layout inspection of the rendered pages."""
    import pymupdf as fitz

    doc = fitz.open(stream=pdf, filetype="pdf")
    problems: list[str] = []
    pages: list[dict[str, Any]] = []
    min_font = 99.0
    hidden = images = 0
    for pno, page in enumerate(doc, start=1):
        d = page.get_text("dict")
        blocks = [b for b in d["blocks"] if b.get("type") == 0 and any(
            s["text"].strip() for ln in b["lines"] for s in ln["spans"])]
        images += len([b for b in d["blocks"] if b.get("type") == 1]) + len(page.get_images())
        x0s, rects = [], []
        for b in blocks:
            for ln in b["lines"]:
                for s in ln["spans"]:
                    if not s["text"].strip():
                        continue
                    min_font = min(min_font, s["size"])
                    r, g, bl = (s["color"] >> 16) & 255, (s["color"] >> 8) & 255, s["color"] & 255
                    if min(r, g, bl) > 235 or s["size"] < 4:
                        hidden += 1
            x0, y0, x1, y1 = b["bbox"]
            x0s.append(x0)
            rects.append((x0, y0, x1, y1))
            if x0 < -1 or y0 < -1 or x1 > PAGE_W + 1 or y1 > PAGE_H + 1:
                problems.append(f"page {pno}: text extends beyond the page")
        # single column: no two text blocks sit side by side
        side_by_side = 0
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                v_overlap = min(a[3], b[3]) - max(a[1], b[1])
                h_gap = max(a[0], b[0]) - min(a[2], b[2])
                if v_overlap > 6 and h_gap > 12:
                    side_by_side += 1
        if side_by_side:
            problems.append(f"page {pno}: multi-column layout detected")
        pix = page.get_pixmap(dpi=50, colorspace=fitz.csGRAY)
        samples = pix.samples
        ink = sum(1 for v in samples[:: max(1, len(samples) // 20000)] if v < 200)
        if not blocks or ink == 0:
            problems.append(f"page {pno}: page is blank")
        used_bottom = max((r[3] for r in rects), default=0)
        pages.append({"page": pno, "blocks": len(blocks), "left_edges": sorted({round(x) for x in x0s})[:6],
                      "used_height_pct": round(100 * used_bottom / PAGE_H, 1)})
    if hidden:
        problems.append("hidden or near-invisible text detected")
    if images:
        problems.append("images detected; text must not be embedded in images")
    if min_font < 7.5:
        problems.append(f"smallest font is {min_font:.1f} pt; minimum is 7.5 pt")
    if max_pages and doc.page_count > max_pages:
        problems.append(f"{doc.page_count} pages rendered; this option allows {max_pages}")
    n = doc.page_count
    doc.close()
    return {"page_count": n, "min_font_pt": None if min_font == 99.0 else round(min_font, 1), "pages": pages,
            "hidden_text_spans": hidden, "images": images, "problems": problems}


def inspect_docx(docx_bytes: bytes) -> dict[str, Any]:
    """Structural inspection of the DOCX: tables, text boxes, hidden runs, header/footer content."""
    import docx
    from docx.oxml.ns import qn

    d = docx.Document(io.BytesIO(docx_bytes))
    problems: list[str] = []
    if d.tables:
        problems.append("tables are present; ATS parsers often scramble table text")
    body_xml = d.element.body.xml
    if "<w:txbxContent" in body_xml or "<wps:txbx" in body_xml:
        problems.append("text boxes are present")
    if "<w:drawing" in body_xml or "<w:pict" in body_xml:
        problems.append("drawings or pictures are present")
    hidden = 0
    for p in d.paragraphs:
        for r in p.runs:
            rpr = r._r.find(qn("w:rPr"))
            if rpr is not None and rpr.find(qn("w:vanish")) is not None and r.text.strip():
                hidden += 1
            color = r.font.color.rgb if r.font.color is not None and r.font.color.type is not None else None
            if color is not None and str(color).upper() in ("FFFFFF", "FEFEFE") and r.text.strip():
                hidden += 1
            if r.font.size is not None and r.font.size.pt < 4 and r.text.strip():
                hidden += 1
    if hidden:
        problems.append("hidden, white or microscopic text detected")
    for sec in d.sections:
        for part in (sec.header, sec.footer):
            if any(p.text.strip() for p in part.paragraphs):
                problems.append("header/footer contains text; contact details must be in the body")
                break
    cols = d.element.body.findall(".//" + qn("w:cols"))
    if any((c.get(qn("w:num")) or "1") not in ("1",) for c in cols):
        problems.append("multi-column section detected")
    return {"paragraphs": len(d.paragraphs), "tables": len(d.tables), "hidden_runs": hidden, "problems": problems}


def validate_exports(content: ResumeContent, docx_bytes: bytes, pdf_bytes: bytes, *,
                     reference_pdf: bytes | None = None) -> dict[str, Any]:
    """Re-extract both exports, compare essential fields and reading order, inspect the pages.

    ``reference_pdf`` is the DOCX converted by the sandboxed office converter, when available; it lets the
    DOCX be checked visually as well (page count and text of the converted pages).
    """
    fields = essential_fields(content)
    docx_text = parse_document(docx_bytes, "resume.docx").text
    pdf_text = parse_document(pdf_bytes, "resume.pdf").text
    nd, npdf = _norm(docx_text), _norm(pdf_text)
    problems: list[str] = []
    field_rows = []
    pos_d, pos_p = _positions(fields, nd), _positions(fields, npdf)
    for (kind, value), pd_, pp in zip(fields, pos_d, pos_p, strict=True):
        ok_d, ok_p = pd_ >= 0, pp >= 0
        field_rows.append({"kind": kind, "value": value, "in_docx": ok_d, "in_pdf": ok_p})
        if not ok_d:
            problems.append(f"DOCX re-extraction lost {kind}: {value}")
        if not ok_p:
            problems.append(f"PDF re-extraction lost {kind}: {value}")

    def ordered(pos: list[int]) -> bool:
        seq = [p for (k, _), p in zip(fields, pos, strict=True) if k in ("name", "heading", "dates") and p >= 0]
        return seq == sorted(seq)

    order_docx, order_pdf = ordered(pos_d), ordered(pos_p)
    if not order_docx:
        problems.append("DOCX reading order differs from the intended section order")
    if not order_pdf:
        problems.append("PDF reading order differs from the intended section order")
    import pymupdf as fitz

    with fitz.open(stream=pdf_bytes, filetype="pdf") as raw_doc:
        raw_pdf_text = "".join(pg.get_text("text") for pg in raw_doc)
    if any(0xFB00 <= ord(ch) <= 0xFB06 for ch in raw_pdf_text):
        problems.append("PDF contains ligature glyphs that parsers may not map back to plain letters")
    ratio = difflib.SequenceMatcher(a=_tokens(docx_text), b=_tokens(pdf_text), autojunk=False).ratio()
    if ratio < 0.93:
        problems.append(f"DOCX and PDF text differ (similarity {ratio:.2f}; minimum 0.93)")
    max_pages = int(content.meta.get("max_pages") or 2)
    pdf_layout = inspect_pdf(pdf_bytes, max_pages=max_pages)
    docx_layout = inspect_docx(docx_bytes)
    problems += pdf_layout["problems"] + docx_layout["problems"]
    visual: dict[str, Any] = {"docx_rendered": False,
                              "note": "DOCX was not rendered: the sandboxed office converter is not configured"}
    if reference_pdf is not None:
        ref_layout = inspect_pdf(reference_pdf)
        ref_text = parse_document(reference_pdf, "converted.pdf").text
        r2 = difflib.SequenceMatcher(a=_tokens(ref_text), b=_tokens(pdf_text), autojunk=False).ratio()
        visual = {"docx_rendered": True, "docx_pages": ref_layout["page_count"],
                  "pdf_pages": pdf_layout["page_count"], "rendered_text_similarity": round(r2, 3),
                  "docx_render_problems": ref_layout["problems"]}
        problems += [f"rendered DOCX: {p}" for p in ref_layout["problems"]]
        if ref_layout["page_count"] > max_pages:
            problems.append(f"rendered DOCX has {ref_layout['page_count']} pages; this option allows {max_pages}")
        if r2 < 0.9:
            problems.append(f"rendered DOCX text differs from the PDF (similarity {r2:.2f})")
    return {
        "status": "ok" if not problems else "blocked",
        "problems": problems,
        "fields": field_rows,
        "fields_total": len(fields),
        "fields_ok_docx": sum(1 for p in pos_d if p >= 0),
        "fields_ok_pdf": sum(1 for p in pos_p if p >= 0),
        "reading_order": {"docx": order_docx, "pdf": order_pdf},
        "text_similarity": round(ratio, 3),
        "pdf": pdf_layout,
        "docx": docx_layout,
        "visual": visual,
        "disclaimer": DISCLAIMER,
    }


def validate_letter_exports(content: LetterContent, docx_bytes: bytes, pdf_bytes: bytes) -> dict[str, Any]:
    docx_text = _norm(parse_document(docx_bytes, "letter.docx").text)
    pdf_text = _norm(parse_document(pdf_bytes, "letter.pdf").text)
    problems = []
    for label, value in [("name", content.name), ("employer", content.employer), ("role", content.role_title),
                         *[("paragraph", p.text[:60]) for p in content.paragraphs]]:
        v = _norm(value)
        if v not in docx_text:
            problems.append(f"DOCX re-extraction lost {label}")
        if v not in pdf_text:
            problems.append(f"PDF re-extraction lost {label}")
    layout = inspect_pdf(pdf_bytes, max_pages=1)
    problems += layout["problems"] + inspect_docx(docx_bytes)["problems"]
    return {"status": "ok" if not problems else "blocked", "problems": problems, "pdf": layout,
            "disclaimer": DISCLAIMER}


# ----------------------------------------------------------------------------- content quality

_VOWELS = "aeiouy"
STOP = set("a an the and or of to in for with on at by from as is are was were be been it its this that these "
           "those into across over under up out per via within while during including".split())


def _syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    return max(1, n)


def readability(text: str) -> dict[str, Any]:
    sents = [s for s in re.split(r"[.!?]+\s+|\n+", text) if len(s.split()) >= 3]
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", text)
    if not sents or not words:
        return {"flesch_reading_ease": None, "avg_sentence_words": None, "sentences": len(sents), "words": len(words)}
    asl = len(words) / len(sents)
    asw = sum(_syllables(w) for w in words) / len(words)
    return {"flesch_reading_ease": round(206.835 - 1.015 * asl - 84.6 * asw, 1),
            "avg_sentence_words": round(asl, 1), "sentences": len(sents), "words": len(words)}


def grammar_checks(lines: list[str]) -> list[dict[str, str]]:
    """Rule-based mechanical checks (not a full grammar checker; the limitation is stated in the report)."""
    issues: list[dict[str, str]] = []
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if re.search(r"\b(\w+)\s+\1\b", s, re.I) and not re.search(r"\b(that that|had had)\b", s, re.I):
            issues.append({"text": s, "issue": "repeated word"})
        if "  " in s:
            issues.append({"text": s, "issue": "double space"})
        if re.search(r"\s[,.;:]", s):
            issues.append({"text": s, "issue": "space before punctuation"})
        if re.search(r"[,;:](?=[A-Za-z])", s):
            issues.append({"text": s, "issue": "missing space after punctuation"})
        if s[0].isalpha() and s[0].islower():
            issues.append({"text": s, "issue": "does not start with a capital letter"})
        if s.count("(") != s.count(")"):
            issues.append({"text": s, "issue": "unbalanced parentheses"})
    return issues


def quality_report(content: ResumeContent, *, jd: JDTerms | None = None,
                   unsupported: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Measured content quality: coverage, unsupported claims, grammar, readability, repetition, chronology."""
    text = content.plain_text()
    bullets = [b.text for r in content.experience for b in r.bullets] + [h.text for h in content.highlights]
    words = [w for w in _tokens(text) if w not in STOP and len(w) > 2]
    counts = Counter(words)
    total_words = max(1, len(_tokens(text)))

    # requirement coverage against the JD
    present = set(find_skills(text))
    coverage: dict[str, Any] = {"measured": False, "note": "no target JD"}
    if jd and (jd.mandatory or jd.preferred or jd.mandatory_certs or jd.mandatory_degree):
        must = list(dict.fromkeys(jd.mandatory))
        pref = [k for k in dict.fromkeys(jd.preferred) if k not in must]
        # qualifications the JD makes mandatory count as requirements too: a certification by its catalogue key,
        # a degree by level (a higher degree satisfies a lower requirement)
        held_certs = set(find_certs(text))
        quals = [(CERT_BY_KEY[k].label, k in held_certs) for k in dict.fromkeys(jd.mandatory_certs) if k in CERT_BY_KEY]
        if jd.mandatory_degree:
            levels = [lvl for lvl, _, _ in DEGREES]
            need = levels.index(jd.mandatory_degree) if jd.mandatory_degree in levels else None
            if need is not None:
                held = any(pat.search(text) for i, (_, _, pat) in enumerate(DEGREES) if i <= need)
                quals.append((DEGREES[need][1], held))
        coverage = {
            "measured": True,
            "mandatory_total": len(must) + len(quals),
            "mandatory_covered": sum(1 for k in must if k in present) + sum(1 for _, ok in quals if ok),
            "mandatory_missing": [SKILL_BY_KEY[k].label for k in must if k not in present and k in SKILL_BY_KEY]
                                 + [label for label, ok in quals if not ok],
            "preferred_total": len(pref), "preferred_covered": sum(1 for k in pref if k in present),
            "preferred_missing": [SKILL_BY_KEY[k].label for k in pref if k not in present and k in SKILL_BY_KEY],
            "note": "a missing requirement means there is no verified evidence for it; it is never added to fill a gap",
        }

    # keyword stuffing: one term dominating the text, or the same competency listed repeatedly
    stuffing: list[dict[str, Any]] = []
    for key, hits in find_skills(text).items():
        share = len(hits) / total_words
        if len(hits) >= 9 and share > 0.03:
            stuffing.append({"term": SKILL_BY_KEY[key].label, "occurrences": len(hits),
                             "share_pct": round(share * 100, 1)})
    comp = [c.text.lower() for c in content.competencies]
    dupes = [t for t, n in Counter(comp).items() if n > 1]
    if dupes:
        stuffing.append({"term": ", ".join(dupes), "occurrences": 2, "share_pct": None, "kind": "duplicate competency"})
    unlinked = [c.text for c in content.competencies if not c.fact_ids]

    # repetition
    openers = Counter(b.split()[0].lower().strip(",.") for b in bullets if b.split())
    repeated_openers = {w: n for w, n in openers.items() if n >= 4}
    dup_bullets = [t for t, n in Counter(_norm(b) for b in bullets).items() if n > 1]

    # chronology
    chrono: list[str] = []
    roles = content.experience
    for a, b in zip(roles, roles[1:], strict=False):
        if a.start and b.start and a.start < b.start and not a.is_current:
            chrono.append(f"{a.employer} is listed before {b.employer} but started earlier")
    for r in roles:
        if r.start and r.end and r.end < r.start:
            chrono.append(f"{r.employer}: end date precedes start date")
    gaps = []
    ordered = sorted([r for r in roles if r.start], key=lambda r: r.start)  # type: ignore[arg-type,return-value]
    for a, b in zip(ordered, ordered[1:], strict=False):
        if a.end and b.start and (b.start - a.end).days > 183:
            gaps.append({"after": a.employer, "before": b.employer, "months": round((b.start - a.end).days / 30.4)})

    unsupported = unsupported or []
    grammar = grammar_checks([*bullets, *[c.text for c in content.summary]])
    blocking = []
    if unsupported:
        blocking.append(f"{len(unsupported)} unsupported claim(s)")
    if stuffing:
        blocking.append("keyword stuffing")
    if unlinked:
        blocking.append("competencies without evidence")
    if chrono:
        blocking.append("chronology errors")
    return {
        "coverage": coverage,
        "unsupported_claims": unsupported,
        "claims_total": len(content.claims()),
        "claims_with_evidence": sum(1 for c in content.claims() if c.fact_ids),
        "grammar": {"issues": grammar, "method": "rule-based mechanical checks; not a full grammar checker"},
        "readability": readability(" ".join(bullets + [c.text for c in content.summary])),
        "repetition": {"repeated_openers": repeated_openers, "duplicate_bullets": dup_bullets,
                       "most_common_terms": counts.most_common(8)},
        "keyword_stuffing": stuffing,
        "unlinked_competencies": unlinked,
        "chronology": {"errors": chrono, "gaps_over_6_months": gaps},
        "blocking": blocking,
        "disclaimer": DISCLAIMER,
    }
