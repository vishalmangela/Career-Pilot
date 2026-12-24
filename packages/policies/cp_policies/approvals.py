"""Approval binding.

An approval authorises exactly one action on exactly one payload. The binding captures the
action, the recipient, every attached file (by content hash), the content hash of the message or
application package, the policy revision in force and the expiry. Any difference at dispatch
time — an edited body, a swapped attachment, a different recipient, a newer policy revision or a
lapsed expiry — makes the approval unusable.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class FileBinding(BaseModel):
    document_id: str
    sha256: str
    filename: str


class Binding(BaseModel):
    action: str
    recipient: str  # e-mail address or connector target
    application_id: str | None = None
    subject_type: str
    subject_id: str
    files: list[FileBinding] = Field(default_factory=list)
    content_hash: str
    policy_revision_id: str | None = None
    revisions: dict[str, str | None] = Field(default_factory=dict)  # jd / resume / cover_letter / questionnaire

    def canonical(self) -> dict[str, Any]:
        d = self.model_dump(mode="json")
        d["recipient"] = d["recipient"].strip().lower()
        d["files"] = sorted(d["files"], key=lambda f: (f["sha256"], f["filename"]))
        return d

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.canonical(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class Check(BaseModel):
    ok: bool
    reasons: list[str] = Field(default_factory=list)
    invalidate: bool = False  # the approval can never become valid again


def diff(approved: dict[str, Any], current: Binding) -> list[str]:
    """Human-readable differences between the approved binding and the payload about to be dispatched."""
    cur = current.canonical()
    out: list[str] = []
    if approved.get("action") != cur["action"]:
        out.append("action changed")
    if approved.get("recipient") != cur["recipient"]:
        out.append("recipient changed")
    if approved.get("content_hash") != cur["content_hash"]:
        out.append("content was edited after approval")
    if approved.get("files") != cur["files"]:
        out.append("attachments changed")
    if approved.get("policy_revision_id") != cur["policy_revision_id"]:
        out.append("policy revision changed")
    if approved.get("revisions") != cur["revisions"]:
        out.append("document revisions changed")
    if approved.get("subject_id") != cur["subject_id"] or approved.get("application_id") != cur["application_id"]:
        out.append("approval belongs to a different item")
    return out


def check(*, status: str, approved_binding: dict[str, Any], approved_hash: str, expires_at: datetime,
          current: Binding, now: datetime) -> Check:
    """Re-check immediately before dispatch. Deterministic; no model is consulted."""
    if status != "approved":
        return Check(ok=False, reasons=[f"approval is {status}, not approved"])
    if now >= expires_at:
        return Check(ok=False, reasons=["approval has expired"], invalidate=True)
    if approved_hash != current.digest():
        return Check(ok=False, reasons=diff(approved_binding, current) or ["binding hash mismatch"], invalidate=True)
    return Check(ok=True)
