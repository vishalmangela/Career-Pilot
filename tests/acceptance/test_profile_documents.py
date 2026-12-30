"""Candidate memory and documents: provenance, conflicts, scoring, role variants, claim checks and export checks.

Acceptance tests 01-06. Evidence label ``local``: everything here runs inside this repository against the test
database with a synthetic candidate ("Aarav Deshmukh"); no external service is involved.
"""

from __future__ import annotations

import hashlib
import io
import re
from typing import Any

import pymupdf
import pytest

from tests import helpers as h
from tests.fixtures import synthetic

pytestmark = pytest.mark.evidence("local")


def alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


async def traced(api: Any, doc: dict[str, Any]) -> tuple[dict[int, str], list[dict[str, Any]]]:
    """Every fact extracted from a document must quote text that is really on the page it names."""
    detail = await api.get(f"/profile/documents/{doc['id']}")
    pages = {p["page_no"]: alnum(p["text"]) for p in detail["pages"]}
    facts = await api.get(f"/profile/facts?document_id={doc['id']}")
    assert facts, "nothing was extracted"
    for f in facts:
        assert f["origin"] == "import" and f["source_document_id"] == doc["id"]
        assert f["source_page"] in pages, (f["title"], f["source_page"])
        assert f["source_excerpt"] and alnum(f["source_excerpt"]) in pages[f["source_page"]], (f["title"], f["source_excerpt"])
        assert 0 < f["confidence"] <= 1 and f["status"] != "verified" and f["publishable"] is False
    return pages, facts


@pytest.mark.acceptance(1)
async def test_01_resume_facts_trace_to_their_source_pages(api, make_user, evidence_note):
    up = await h.upload_resume(api)
    doc = up["document"]
    assert doc["page_count"] == 2 and doc["scan_status"] == "clean" and doc["sha256"] == hashlib.sha256(synthetic.resume_pdf()).hexdigest()
    pages, facts = await traced(api, doc)
    assert set(pages) == {1, 2}

    def page_of(needle: str, fact_type: str | None = None) -> set[int]:
        hit = [f for f in facts if needle.lower() in f"{f['title']} {f['statement']} {f['source_excerpt']}".lower()
               and (fact_type is None or f["fact_type"] == fact_type)]
        assert hit, f"no fact mentions {needle!r}"
        return {f["source_page"] for f in hit}

    # where each thing is printed in the synthetic resume
    assert page_of("Meridian Cloud Services", "employment") == {1}
    assert page_of("Northwind Infotech", "employment") == {1}
    assert page_of("Bluepeak Systems", "employment") == {2}
    assert page_of("38%") == {1} and page_of("ISO 27001") == {2}
    assert page_of("University of Mumbai", "education") == {2}
    assert page_of("AZ-305", "certification") == {2} and page_of("PMP", "certification") == {2}
    types = {f["fact_type"] for f in facts}
    assert {"identity", "contact", "employment", "education", "certification"} <= types and types & {"achievement", "metric"}

    # employment dates were read from the page, not guessed
    jobs = {f["value"].get("employer", f["title"]): f for f in facts if f["fact_type"] == "employment"}
    north = next(f for k, f in jobs.items() if "Northwind" in f"{k} {f['statement']}")
    assert north["start_date"] == "2013-07-01" and north["end_date"][:7] == "2019-03" and north["is_current"] is False
    meridian = next(f for k, f in jobs.items() if "Meridian" in f"{k} {f['statement']}")
    assert meridian["start_date"] == "2019-04-01" and meridian["is_current"] is True

    # the stored file is the uploaded file, and each fact keeps a revision history
    assert await api.get(f"/profile/documents/{doc['id']}/download") == synthetic.resume_pdf()
    hist = await api.get(f"/profile/facts/{north['id']}/history")
    assert isinstance(hist, list)

    # the same file again adds nothing: a fact already in the profile is not stored twice
    again = await h.upload_resume(api, filename="aarav-resume-copy.pdf")
    assert again["extraction"]["facts_created"] == 0 and again["extraction"]["facts_seen"] >= len(facts)
    assert len(await api.get("/profile/facts")) == len(facts)

    # the same holds for the other import formats (their own pages, their own excerpts), each in its own account
    counts = {"pdf": len(facts)}
    for label, content, name, mime in [("docx", synthetic.resume_docx(), "aarav.docx",
                                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                                       ("txt", synthetic.resume_txt(), "aarav.txt", "text/plain")]:
        other_api = await make_user()
        other = (await h.upload_resume(other_api, content=content, filename=name, mime=mime))["document"]
        _pages, more = await traced(other_api, other)
        counts[label] = len(more)
        assert {"employment", "education", "certification"} <= {f["fact_type"] for f in more}
    evidence_note(facts=counts, pages=2, checked="every fact's excerpt is on the page it cites")


async def test_accepting_a_resume_fills_the_profile_in_one_step(api, make_user):
    async def send(client: Any, **form: str) -> dict[str, Any]:
        return await client.post("/profile/documents", expect=201, data={"kind": "resume", **form},
                                 files={"file": ("aarav.pdf", synthetic.resume_pdf(), "application/pdf")})

    out = await send(api, accept="true")
    facts = await api.get("/profile/facts")
    done = [f for f in facts if f["status"] == "verified"]
    left = [f for f in facts if f["status"] != "verified"]
    assert done and len(done) == out["accepted"]["verified"] and all(f["publishable"] for f in done)
    # contradictions and expired credentials are never accepted wholesale
    assert {f["status"] for f in left} <= {"conflicting", "expired"} and len(left) == out["accepted"]["waiting"]
    prefs = await api.get("/profile/preferences")
    assert prefs["target_roles"] and prefs["locations"]

    # what the candidate already chose stays; without the statement nothing is verified
    other = await make_user()
    mine = await other.get("/profile/preferences")
    await other.put("/profile/preferences", {**mine, "target_roles": ["My own choice"]})
    first = await send(other)
    assert "accepted" not in first and not [f for f in await other.get("/profile/facts") if f["status"] == "verified"]
    # the same file under a stricter label is not accepted under the old one
    strict = {"kind": "resume", "confidentiality": "confidential"}
    r = await other.request("POST", "/profile/documents", data=strict,
                            files={"file": ("aarav.pdf", synthetic.resume_pdf(), "application/pdf")})
    assert r.status_code == 409 and not [f for f in await other.get("/profile/facts") if f["status"] == "verified"]
    assert (await send(other, accept="true"))["accepted"]["verified"] == len(done)
    assert (await other.get("/profile/preferences"))["target_roles"] == ["My own choice"]

    # verified facts outlive the deleted file; the stricter label of the new upload still reaches them
    kept = next(f for f in await other.get("/profile/facts") if f["status"] == "verified")
    await other.patch(f"/profile/facts/{kept['id']}", {"confidentiality": "public"})  # an edit changes the stored hash
    await other.delete(f"/profile/documents/{first['document']['id']}")
    await send(other, confidentiality="confidential")
    facts = await other.get("/profile/facts")
    assert facts and all(f["confidentiality"] == "confidential" and not f["publishable"] for f in facts)


@pytest.mark.acceptance(2)
async def test_02_conflicting_employment_dates_are_flagged(api, evidence_note):
    resume = (await h.upload_resume(api))["document"]
    letter = (await h.upload_resume(api, kind="letter", content=synthetic.letter_pdf(), filename="northwind-letter.pdf"))["document"]
    export = (await h.upload_resume(api, kind="profile_export", content=synthetic.profile_overlap_pdf(), filename="profile.pdf"))["document"]
    facts = {f["id"]: f for f in await api.get("/profile/facts")}
    conflicts = await api.get("/profile/conflicts")
    kinds = {c["kind"] for c in conflicts}
    assert {"date_conflict", "overlap", "expired_credential", "metric_inconsistency"} <= kinds, kinds

    # the resume says Northwind ended Mar 2019, the experience letter says Sep 2018
    dc = [c for c in conflicts if c["kind"] == "date_conflict"]
    assert len(dc) == 1
    a, b = (facts[i] for i in dc[0]["fact_ids"])
    assert {a["source_document_id"], b["source_document_id"]} == {resume["id"], letter["id"]}
    assert {a["end_date"][:7], b["end_date"][:7]} == {"2019-03", "2018-09"} and a["start_date"] == b["start_date"] == "2013-07-01"
    assert "Northwind" in dc[0]["description"] and a["status"] == b["status"] == "conflicting"

    # an engagement in 2018 from the profile export overlaps the Northwind tenure
    ov = [c for c in conflicts if c["kind"] == "overlap"]
    assert any(export["id"] in {facts[i]["source_document_id"] for i in c["fact_ids"]} for c in ov)
    # 18+ years on the resume against 22+ years on the profile export
    assert any("22" in c["description"] and "18" in c["description"] for c in conflicts if c["kind"] == "metric_inconsistency")
    # the AWS certificate expired in June 2024
    exp = next(c for c in conflicts if c["kind"] == "expired_credential")
    assert facts[exp["fact_ids"][0]]["status"] == "expired" and "AWS" in facts[exp["fact_ids"][0]]["statement"]

    # a conflicting fact cannot be verified, so it cannot be used as a personal claim
    res = await api.post("/profile/facts/verify", {"fact_ids": [a["id"], b["id"]], "disclosure_approved": True})
    assert res["verified"] == [] and {s["id"] for s in res["skipped"]} == {a["id"], b["id"]}
    assert all("conflicting" in s["reason"] for s in res["skipped"])
    summary = await api.get("/profile/summary")
    assert summary["open_conflicts"] >= 3

    # the candidate decides: the letter is right, the resume entry is rejected
    wrong = a if a["source_document_id"] == resume["id"] else b
    right = b if wrong is a else a
    bad = await api.request("POST", f"/profile/conflicts/{dc[0]['id']}", json={"action": "resolve", "reject_fact_ids": [next(iter(set(facts) - {a['id'], b['id']}))]})
    assert bad.status_code == 422  # a fact that is not part of the conflict cannot be rejected through it
    done = await api.post(f"/profile/conflicts/{dc[0]['id']}", {"action": "resolve", "resolution": "The experience letter is correct.",
                                                                "reject_fact_ids": [wrong["id"]]})
    assert done["status"] == "resolved"
    after = {f["id"]: f for f in await api.get("/profile/facts")}
    assert after[wrong["id"]]["status"] == "rejected"
    still_open = [c for c in await api.get("/profile/conflicts") if c["status"] == "open"]
    assert not [c for c in still_open if c["kind"] == "date_conflict"]
    # the letter's entry is still part of the overlap with the 2018 engagement, so it stays flagged until that is decided too
    others = [c for c in still_open if right["id"] in c["fact_ids"]]
    assert others and {c["kind"] for c in others} == {"overlap"} and after[right["id"]]["status"] == "conflicting"
    for c in others:
        assert (await api.post(f"/profile/conflicts/{c['id']}", {"action": "dismiss", "resolution": "A part-time advisory engagement; both are correct."}))["status"] == "dismissed"
    assert {f["id"]: f for f in await api.get("/profile/facts")}[right["id"]]["status"] != "conflicting"
    res = await api.post("/profile/facts/verify", {"fact_ids": [right["id"]], "disclosure_approved": True})
    assert res["verified"] == [right["id"]]
    # nothing was changed silently: the rejected fact keeps its history
    assert any("conflict" in (r.get("reason") or r.get("note") or str(r)) for r in await api.get(f"/profile/facts/{wrong['id']}/history"))
    evidence_note(conflict_kinds=sorted(kinds), open_before=len(conflicts), date_conflict={"resume": "2019-03", "letter": "2018-09"})


WEIGHTS = {"mandatory_skills": 25, "experience": 20, "leadership": 15, "technical_fit": 15, "industry": 10, "location": 5, "salary": 5,
           "certifications": 5}


def band(score: float) -> str:
    return "highest" if score >= 90 else "strong" if score >= 80 else "review" if score >= 70 else "low" if score >= 60 else "archive"


def check_arithmetic(s: dict[str, Any]) -> None:
    """Recompute the published totals from the published components."""
    comps = {c["key"]: c for c in s["components"]}
    assert {k: c["weight"] for k, c in comps.items()} == WEIGHTS and sum(WEIGHTS.values()) == 100
    earned = round(sum(c["earned"] for c in comps.values()), 2)
    unknown = round(sum(c["unknown_weight"] for c in comps.values()), 2)
    assert abs(earned - s["earned_points"]) < 0.02 and s["score"] == s["earned_points"]  # unknown weight earns nothing
    assert abs(unknown - s["unknown_weight"]) < 0.02 and abs(s["known_weight"] - (100 - unknown)) < 0.02
    assert all(0 <= c["earned"] <= c["weight"] and c["earned"] + c["unknown_weight"] <= c["weight"] + 0.01 for c in comps.values())
    assert s["band"] == band(s["score"]) and "not a hiring probability" in s["label"]
    for c in comps.values():
        if c["state"] == "unknown":
            assert c["earned"] == 0 and c["unknown_weight"] == c["weight"] and c["unknowns"]
        if c["earned"] > 0:
            assert c["evidence"], c["key"]  # points are never given without evidence


@pytest.mark.acceptance(3)
async def test_03_jd_scores_are_reproducible_including_unknown_and_hard_gate_cases(api, evidence_note):
    await h.onboard(api)

    # ---- a well-specified JD the profile fits
    job = await h.import_jd(api)
    s = job["score"]
    check_arithmetic(s)
    comps = {c["key"]: c for c in s["components"]}
    # the candidate has set no compensation expectation, so that dimension is unknown rather than assumed to fit
    assert s["eligibility"] == "eligible" and s["unknown_weight"] == 5 and comps["salary"]["state"] == "unknown"
    assert comps["salary"]["unknowns"] == ["no compensation expectation is set"] and comps["salary"]["earned"] == 0
    assert [k for k, c in comps.items() if c["state"] != "scored"] == ["salary"]
    assert all(g["status"] == "pass" for g in s["gates"]) and s["gates"]
    assert comps["mandatory_skills"]["earned"] == 25 and not comps["mandatory_skills"]["gaps"]
    assert comps["location"]["earned"] == 5 and comps["certifications"]["earned"] > 0
    again = (await api.post(f"/jobs/{job['id']}/score"))["score"]
    assert again["score"] == s["score"] and again["components"] == s["components"] and again["gates"] == s["gates"]
    # once the candidate states an expectation, the same JD is fully scored: 90-120 LPA covers a minimum of 85 LPA
    prefs = await api.get("/profile/preferences")
    await api.put("/profile/preferences", {**prefs, "salary_min": 8_500_000, "salary_currency": "INR", "salary_period": "year"})
    full = (await api.post(f"/jobs/{job['id']}/score"))["score"]
    check_arithmetic(full)
    fc = {c["key"]: c for c in full["components"]}
    assert full["unknown_weight"] == 0 and fc["salary"]["earned"] == 5 and full["score"] == round(s["score"] + 5, 2) and full["score"] >= 80
    assert {k: c for k, c in fc.items() if k != "salary"} == {k: c for k, c in comps.items() if k != "salary"}
    await api.put("/profile/preferences", prefs)

    # ---- a JD that says almost nothing: the missing dimensions are unknown, not guessed
    unk = (await h.import_jd(api, synthetic.JD_UNKNOWNS))["score"]
    check_arithmetic(unk)
    states = {c["key"]: c["state"] for c in unk["components"]}
    assert unk["unknown_weight"] >= 30 and unk["score"] < 60 and unk["band"] == "archive"
    assert states["salary"] == "unknown" and states["location"] == "unknown" and states["experience"] == "unknown"
    assert states["mandatory_skills"] == "scored"
    assert unk["eligibility"] == "review" and unk["review_reasons"]  # unknown eligibility needs a person
    assert unk["score_of_known"] is not None and unk["score_of_known"] > unk["score"]  # shown for reference, never used as the score

    # ---- hard gates are separate from points
    gate = (await h.import_jd(api, synthetic.JD_HARD_GATE))["score"]
    check_arithmetic(gate)
    failed = {g["key"]: g for g in gate["gates"] if g["status"] == "fail"}
    assert gate["eligibility"] == "ineligible" and len(failed) >= 3
    text = " ".join(f"{g['requirement']} {g['reason']}" for g in failed.values()).lower()
    assert "united states" in text and "cissp" in text and ("20" in text or "master" in text)
    assert gate["score"] > 0  # points are still reported; the gate decides eligibility

    # ---- the candidate's own weights change the points, reproducibly, and are validated
    prefs = await api.get("/profile/preferences")
    bad = await api.request("PUT", "/profile/preferences", json={**prefs, "weights": {**WEIGHTS, "salary": 50}})
    assert bad.status_code == 422  # weights must add up to 100
    await api.put("/profile/preferences", {**prefs, "weights": {**WEIGHTS, "mandatory_skills": 30, "industry": 5}})
    await api.post("/jobs/rescore")
    re1 = (await api.get(f"/jobs/{job['id']}"))["score"]
    w1 = {c["key"]: c["weight"] for c in re1["components"]}
    assert w1["mandatory_skills"] == 30 and w1["industry"] == 5 and abs(sum(w1.values()) - 100) < 1e-6
    assert abs(sum(c["earned"] for c in re1["components"]) - re1["score"]) < 0.02
    evidence_note(fit={"score": s["score"], "band": s["band"]}, unknown={"score": unk["score"], "unknown_weight": unk["unknown_weight"]},
                  hard_gate={"score": gate["score"], "failed_gates": sorted(failed)})


FIVE = ["cloud_ops_head", "vp_managed_services", "it_infra_director", "delivery_head", "enterprise_architect"]


def pdf_text(data: bytes) -> tuple[str, int]:
    with pymupdf.open(stream=data, filetype="pdf") as d:
        return "\n".join(p.get_text("text") for p in d), d.page_count


def all_claims(content: dict[str, Any]) -> list[dict[str, Any]]:
    out = [c for k in ("contact", "summary", "highlights", "competencies", "education", "certifications") for c in content.get(k, [])]
    for role in content.get("experience", []):
        out += role.get("bullets", [])
    return out


@pytest.mark.acceptance(4)
async def test_04_five_distinct_role_variants_from_one_profile(api, evidence_note):
    await h.onboard(api)
    catalogue = await api.get("/studio/variants")
    assert len(catalogue["variants"]) == 14 and catalogue["lengths"] == ["one_page", "two_page", "executive"]
    assert "do not predict or guarantee selection" in catalogue["disclaimer"]
    publishable = {f["id"] for f in await api.get("/profile/facts") if f["publishable"]}

    made, texts = {}, {}
    for key in FIVE:
        r = await api.post("/studio/resumes", {"variant_key": key, "length": "two_page"})
        rev = r["revision"]
        assert r["variant_key"] == key and rev["export_status"] == "ok" and rev["ats_status"] == "ok", (key, rev["ats_report"]["problems"])
        assert re.fullmatch(r"AaravDeshmukh_[A-Za-z0-9]+_[A-Za-z0-9]+_\d{8}_v\d{2}", rev["filename_base"]), rev["filename_base"]
        pdf = await api.get(f"/profile/documents/{rev['pdf_document_id']}/download")
        docx = await api.get(f"/profile/documents/{rev['docx_document_id']}/download")
        assert pdf[:5] == b"%PDF-" and docx[:2] == b"PK"
        text, n_pages = pdf_text(pdf)
        assert "Aarav Deshmukh" in text and synthetic.EMAIL in text and n_pages <= 2
        # every personal claim cites verified, disclosure-approved facts
        claims = all_claims(rev["content"])
        assert claims and all(c["structural"] or (c["fact_ids"] and set(c["fact_ids"]) <= publishable) for c in claims), key
        made[key], texts[key] = rev, text

    assert len({r["content_hash"] for r in made.values()}) == 5
    assert len({r["content"]["headline"] for r in made.values()}) == 5
    assert len({r["filename_base"] for r in made.values()}) == 5

    def lead(key: str) -> list[str]:  # what the variant puts first
        c = made[key]["content"]
        return [x["text"] for x in c["highlights"][:3]] + [x["text"] for x in c["competencies"][:6]]

    assert len({tuple(lead(k)) for k in FIVE}) == 5  # each role leads with different accomplishments and competencies
    # the facts are the same person's: the same employers in every variant, never an invented one
    employers = [{r["employer"] for r in made[k]["content"]["experience"]} for k in FIVE]
    assert all(e <= {"Meridian Cloud Services Pvt Ltd", "Northwind Infotech Ltd", "Bluepeak Systems Ltd"} and e for e in employers)

    # one-page, two-page and executive options of one variant
    pages = {}
    for length in ("one_page", "two_page", "executive"):
        r = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head", "length": length, "name": f"Lengths {length}"})
        assert r["revision"]["export_status"] == "ok", r["revision"]["ats_report"]["problems"]
        pages[length] = pdf_text(await api.get(f"/profile/documents/{r['revision']['pdf_document_id']}/download"))[1]
    assert pages["one_page"] == 1 and pages["two_page"] <= 2 and pages["executive"] <= 3
    listed = await api.get("/studio/resumes")
    assert len(listed) >= 8
    evidence_note(variants=FIVE, filenames=[made[k]["filename_base"] for k in FIVE], pages_by_length=pages)


@pytest.mark.acceptance(5)
async def test_05_unsupported_personal_claims_are_rejected(api, evidence_note):
    await h.onboard(api)
    r = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head"})
    resume_id, content = r["id"], r["revision"]["content"]
    facts = await api.get("/profile/facts")
    mttr = next(f for f in facts if "38%" in f["statement"])

    def with_bullet(text: str, fact_ids: list[str]) -> dict[str, Any]:
        c = {**content, "experience": [dict(x) for x in content["experience"]]}
        c["experience"][0] = {**c["experience"][0], "bullets": [*c["experience"][0]["bullets"], {"text": text, "fact_ids": fact_ids, "structural": False}]}
        return c

    async def rejected(c: dict[str, Any]) -> dict[str, Any]:
        res = await api.request("POST", f"/studio/resumes/{resume_id}/revisions", json={"content": c})
        assert res.status_code == 422 and res.json()["error"]["code"] == "unsupported_claims", res.text
        return res.json()["error"]

    # an achievement nobody verified
    err = await rejected(with_bullet("Cut cloud spend by 70% and led a team of 900 engineers.", []))
    assert err["detail"] and "70%" in str(err["detail"])
    # a real fact cited for a number it does not contain
    await rejected(with_bullet("Reduced major incident MTTR by 83% through automated runbooks.", [mttr["id"]]))
    # a qualification that is not in the profile
    await rejected(with_bullet("Hold the CISSP certification and a Master's degree in Computer Science.", []))
    # a fact the candidate typed but has not verified
    typed = await api.post("/profile/facts", {"fact_type": "achievement", "title": "Award", "statement": "Won the Global Delivery Excellence award in 2022."})
    assert typed["status"] == "unverified" and typed["publishable"] is False
    await rejected(with_bullet("Won the Global Delivery Excellence award in 2022.", [typed["id"]]))
    # verified, but not approved for disclosure
    await api.post("/profile/facts/verify", {"fact_ids": [typed["id"]], "disclosure_approved": False})
    await rejected(with_bullet("Won the Global Delivery Excellence award in 2022.", [typed["id"]]))
    assert [x["revision_no"] for x in await api.get(f"/studio/resumes/{resume_id}/revisions")] == [1]  # nothing rejected was stored

    # once the candidate verifies it and approves disclosure, the same sentence is accepted
    await api.post(f"/profile/facts/{typed['id']}/approve_disclosure")
    ok = await api.post(f"/studio/resumes/{resume_id}/revisions", {"content": with_bullet("Won the Global Delivery Excellence award in 2022.", [typed["id"]])})
    assert ok["revision_no"] == 2 and ok["export_status"] == "ok"
    diff = await api.get(f"/studio/resumes/{resume_id}/diff?a=1&b=2")
    assert any("Global Delivery Excellence" in str(d) for d in diff)

    # withdrawing disclosure takes the claim out of the next generated document
    assert "38%" in str(content)
    await api.post(f"/profile/facts/{mttr['id']}/revoke_disclosure")
    fresh = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head", "name": "After withdrawal"})
    assert "38%" not in str(fresh["revision"]["content"])

    # a requirement without evidence is reported as missing, never written in to match the JD
    job = await h.import_jd(api, synthetic.JD_HARD_GATE)
    tailored = await api.post("/studio/resumes", {"variant_key": "custom_jd", "job_id": job["id"]})
    cov = tailored["revision"]["quality"]["coverage"]
    assert cov["measured"] and cov["mandatory_missing"] and "never added" in cov["note"]
    assert "CISSP" not in str(tailored["revision"]["content"]) and not tailored["revision"]["quality"].get("stuffing")

    # the same check guards cover letters
    letter = await api.post("/studio/letters", {"job_id": job["id"]})
    lc = letter["revision"]["content"]
    bad = {**lc, "paragraphs": [*lc["paragraphs"], {"text": "I hold the CISSP certification and grew revenue by 300%.", "fact_ids": [], "structural": False}]}
    res = await api.request("POST", f"/studio/letters/{letter['id']}/revisions", json={"content": bad})
    assert res.status_code == 422 and res.json()["error"]["code"] == "unsupported_claims"
    audit = await api.get("/audit?action=resume.rejected_unsupported")
    assert len(audit["items"] if isinstance(audit, dict) else audit) >= 5
    evidence_note(rejected=["unverified achievement", "number not in the cited fact", "qualification not in profile", "unverified typed fact",
                            "verified but not disclosure-approved", "cover letter claim"], accepted_after="verification and disclosure approval")


@pytest.mark.acceptance(6)
async def test_06_pdf_and_docx_extraction_and_layout_are_compared(api, make_user, evidence_note):
    await h.onboard(api)
    job = await h.import_jd(api)
    r = await api.post("/studio/resumes", {"variant_key": "custom_jd", "job_id": job["id"]})
    rev, content = r["revision"], r["revision"]["content"]
    rep = rev["ats_report"]
    assert rep["status"] == "ok" and rep["problems"] == []
    assert rep["fields_total"] >= 15 and rep["fields_ok_docx"] == rep["fields_ok_pdf"] == rep["fields_total"]
    assert rep["reading_order"] == {"docx": True, "pdf": True} and rep["text_similarity"] >= 0.93
    assert rep["visual"]["docx_rendered"] is False and "converter" in rep["visual"]["note"] and rep["converter"] == "unavailable"

    # ---- our own re-extraction of both files, independent of the stored report
    from cp_docs.parse import parse_document

    pdf = await api.get(f"/profile/documents/{rev['pdf_document_id']}/download")
    docx = await api.get(f"/profile/documents/{rev['docx_document_id']}/download")
    t_pdf, t_docx = alnum(parse_document(pdf, "r.pdf").text), alnum(parse_document(docx, "r.docx").text)
    essential = [content["name"], synthetic.EMAIL, *[c["text"] for c in content["contact"]],
                 *[x for role in content["experience"] for x in (role["employer"], role["title"])],
                 *[c["text"] for c in content["education"]], *[c["text"] for c in content["certifications"]],
                 *[b["text"] for role in content["experience"] for b in role["bullets"]]]
    for field in essential:
        assert alnum(field) in t_pdf, f"PDF lost: {field}"
        assert alnum(field) in t_docx, f"DOCX lost: {field}"
    headings = ["PROFESSIONAL SUMMARY", "PROFESSIONAL EXPERIENCE", "EDUCATION", "CERTIFICATIONS"]
    for text in (t_pdf, t_docx):
        pos = [text.find(alnum(x)) for x in headings]
        assert all(p >= 0 for p in pos) and pos == sorted(pos), "section order differs"
    order_pdf = [t_pdf.find(alnum(x)) for x in essential]
    order_docx = [t_docx.find(alnum(x)) for x in essential]
    assert sorted(range(len(essential)), key=order_pdf.__getitem__) == sorted(range(len(essential)), key=order_docx.__getitem__)

    # ---- the rendered PDF pages: A4, one column, selectable text inside the margins, no text hidden or drawn as images
    with pymupdf.open(stream=pdf, filetype="pdf") as d:
        assert 1 <= d.page_count <= 2
        for page in d:
            assert abs(page.rect.width - 595) < 2 and abs(page.rect.height - 842) < 2
            blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
            assert blocks and not page.get_images()
            assert all(b[0] >= 30 and b[2] <= page.rect.width - 30 and b[1] >= 20 and b[3] <= page.rect.height - 20 for b in blocks)
            lefts = sorted({round(b[0]) for b in blocks})
            assert lefts[-1] - lefts[0] < 60, "text starts in more than one column"
            for span in (s for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) for s in ln["spans"]):
                assert span["size"] >= 8 and span["color"] != 0xFFFFFF  # nothing tiny, nothing white-on-white
            pix = page.get_pixmap(dpi=50)
            assert pix.width > 0 and len(set(pix.samples[:: max(1, len(pix.samples) // 5000)])) > 1  # the page is not blank
    import docx as pydocx

    w = pydocx.Document(io.BytesIO(docx))
    assert not w.tables and len(w.sections) == 1 and not w.inline_shapes  # single column, no tables, no images
    assert content["name"] in [p.text for p in w.paragraphs][:2]  # contact details are body text, not a header
    assert not any(p.text.strip() for s in w.sections for p in s.header.paragraphs)

    # ---- a broken export is blocked by the same check
    from cp_docs import ats, render
    from cp_docs.resume import ResumeContent

    parsed = ResumeContent(**content)
    other = ResumeContent(**{**content, "experience": content["experience"][:1], "certifications": []})
    broken = ats.validate_exports(parsed, render.render_resume_docx(parsed), render.render_resume_pdf(other))
    assert broken["status"] == "blocked" and any("PDF" in p for p in broken["problems"])
    assert broken["fields_ok_pdf"] < broken["fields_total"] == broken["fields_ok_docx"]

    # ---- the uploaded PDF and DOCX of one resume give the same essential facts
    def essentials(facts: list[dict[str, Any]]) -> set[tuple[str, str]]:
        return {(f["fact_type"], alnum(f["statement"])) for f in facts if f["fact_type"] in ("employment", "education", "certification")}

    a, b = await make_user(), await make_user()
    fa = (await traced(a, (await h.upload_resume(a))["document"]))[1]
    fb = (await traced(b, (await h.upload_resume(b, content=synthetic.resume_docx(), filename="aarav.docx",
                                                 mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document"))["document"]))[1]
    assert essentials(fa) == essentials(fb) and len(essentials(fa)) >= 8
    evidence_note(fields=rep["fields_total"], text_similarity=rep["text_similarity"], pdf_pages=rep["pdf"]["page_count"],
                  docx_visual_render="not performed: the sandboxed office converter is not configured on this host (LibreOffice is not installed)",
                  uploaded_formats_agree=len(essentials(fa)))


async def test_a_model_may_reword_a_resume_and_a_letter_but_adds_nothing(api, sandbox, monkeypatch):
    from cp_api.domain import gateway

    await h.onboard(api)
    job = await h.import_jd(api)
    plain = (await api.post("/studio/resumes", {"variant_key": "cloud_ops_head"}))["revision"]["content"]
    plain_letter = (await api.post("/studio/letters", {"job_id": job["id"]}))["revision"]["content"]

    # a public service that may not receive personal data is not asked at all
    public = await h.add_provider(api, sandbox, "public")
    r = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head"})
    assert r["revision"]["content"]["experience"] == plain["experience"] and await sandbox.llm_requests("public") == []

    # approved for it, the simulator invents achievements: none of them is stored
    await api.post(f"/providers/{public['id']}/destination", {"approved": True, "sensitive": True})
    await sandbox.llm("public", behaviour="invent")
    r = await api.post("/studio/resumes", {"variant_key": "cloud_ops_head"})
    assert len(await sandbox.llm_requests("public")) >= 1
    assert r["revision"]["content"]["experience"] == plain["experience"] and r["revision"]["export_status"] == "ok"

    # one harmless rewording and one inflated line: the first is used, the second keeps its draft
    async def model(ctx, agent_key, prompt_key, variables, **kw):
        assert kw["sensitive"] is True
        lines = variables["draft"].split("\n")
        lines[0] = "- " + lines[0].rstrip(".") + ", in this role."
        lines[1] = lines[1].rstrip(".") + ", winning 97% praise from Contoso."
        return gateway.ModelOutcome(used=True, text="\n".join(lines), provider="public", prompt_version=prompt_key)

    monkeypatch.setattr(gateway, "model_call", model)
    r = (await api.post("/studio/resumes", {"variant_key": "cloud_ops_head"}))["revision"]
    before, after = ([c["text"] for c in [*x["highlights"], *[b for role in x["experience"] for b in role["bullets"]]]] for x in (plain, r["content"]))
    assert after[0] == before[0].rstrip(".") + ", in this role." and after[1:] == before[1:] and r["export_status"] == "ok"
    letter = (await api.post("/studio/letters", {"job_id": job["id"]}))["revision"]["content"]
    was, now = ([p["text"] for p in x["paragraphs"]] for x in (plain_letter, letter))
    assert sum(a != b for a, b in zip(was, now, strict=True)) == 1 and "Contoso" not in str(now)
    runs = await api.get("/agents/resume_writing/runs")
    assert any((x.get("output_redacted") or {}).get("wording", {}).get("reworded") == 1 for x in runs), runs[:1]
