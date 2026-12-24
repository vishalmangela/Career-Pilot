"""Candidate-submission connectors.

A connector may only exist for a destination where automated candidate submission is authorised.
Today that is the bundled sandbox ATS (evidence label ``sandbox``). For every real board or ATS the
platform prepares the package and the candidate submits and confirms manually; see ``matrix.py``.
"""

from __future__ import annotations

import base64
from typing import Any, Literal, Protocol

import httpx
from cp_gateway.egress import EgressBlocked, EgressPolicy, guarded_client
from pydantic import BaseModel, Field


class FilePart(BaseModel):
    document_id: str
    filename: str
    sha256: str
    size: int
    content: bytes | None = None


class SubmissionPayload(BaseModel):
    job_ref: str
    candidate_name: str
    candidate_email: str
    files: list[FilePart] = Field(default_factory=list)
    answers: dict[str, Any] = Field(default_factory=dict)
    content_hash: str


class SubmitResult(BaseModel):
    outcome: Literal["accepted", "rejected", "uncertain"]
    external_ref: str | None = None
    received_at: str | None = None
    duplicate: bool = False
    detail: str = ""
    evidence_label: str = "sandbox"
    raw: dict[str, Any] = Field(default_factory=dict)


class LookupResult(BaseModel):
    outcome: Literal["found", "not_found", "unavailable"]
    external_ref: str | None = None
    received_at: str | None = None
    detail: str = ""
    raw: dict[str, Any] = Field(default_factory=dict)


class SubmissionConnector(Protocol):
    key: str
    evidence_label: str

    async def submit(self, payload: SubmissionPayload, idempotency_key: str) -> SubmitResult: ...

    async def lookup(self, idempotency_key: str) -> LookupResult: ...

    async def questions(self, job_ref: str) -> list[dict[str, Any]]: ...


class SandboxAtsConnector:
    """Submits to the bundled sandbox ATS. The sandbox host is the only destination it will contact."""

    key = "sandbox_ats"
    evidence_label = "sandbox"

    def __init__(self, base_url: str, *, timeout_s: float = 8.0, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        host = httpx.URL(self.base_url).host
        self.policy = EgressPolicy(allow_private=True, allow_hosts={host}, purpose="sandbox-ats")
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return guarded_client(self.policy, timeout=self.timeout_s, inner=self._transport)

    async def questions(self, job_ref: str) -> list[dict[str, Any]]:
        try:
            async with self._client() as c:
                r = await c.get(f"{self.base_url}/ats/jobs/{job_ref}/questions")
            return r.json() if r.status_code == 200 else []
        except (httpx.HTTPError, EgressBlocked):
            return []

    async def submit(self, payload: SubmissionPayload, idempotency_key: str) -> SubmitResult:
        body = {
            "job_ref": payload.job_ref, "candidate_name": payload.candidate_name,
            "candidate_email": payload.candidate_email, "answers": payload.answers, "content_hash": payload.content_hash,
            "files": [{"filename": f.filename, "sha256": f.sha256, "size": f.size,
                       "content_b64": base64.b64encode(f.content).decode() if f.content else None} for f in payload.files],
        }
        try:
            async with self._client() as c:
                r = await c.post(f"{self.base_url}/ats/applications", json=body,
                                 headers={"Idempotency-Key": idempotency_key})
        except EgressBlocked as e:
            return SubmitResult(outcome="rejected", detail=f"destination refused by egress policy: {e.reason}")
        except httpx.ConnectError as e:
            # the connection was never established, so nothing can have been delivered
            return SubmitResult(outcome="rejected", detail=f"could not connect: {type(e).__name__}")
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
            return SubmitResult(outcome="uncertain", detail=f"no response: {type(e).__name__}")
        if r.status_code in (200, 201):
            data = r.json()
            return SubmitResult(outcome="accepted", external_ref=data.get("application_ref"),
                                received_at=data.get("received_at"), duplicate=bool(data.get("duplicate")), raw=data)
        if r.status_code in (400, 401, 403, 404, 409, 422):
            return SubmitResult(outcome="rejected", detail=_detail(r))
        return SubmitResult(outcome="uncertain", detail=f"HTTP {r.status_code}: {_detail(r)}")

    async def lookup(self, idempotency_key: str) -> LookupResult:
        try:
            async with self._client() as c:
                r = await c.get(f"{self.base_url}/ats/applications/by-key/{idempotency_key}")
        except (httpx.HTTPError, EgressBlocked) as e:
            return LookupResult(outcome="unavailable", detail=type(e).__name__)
        if r.status_code == 200:
            data = r.json()
            return LookupResult(outcome="found", external_ref=data.get("application_ref"),
                                received_at=data.get("received_at"), raw=data)
        if r.status_code == 404:
            return LookupResult(outcome="not_found")
        return LookupResult(outcome="unavailable", detail=f"HTTP {r.status_code}")


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
        return str(d)[:300] if d else r.text[:300]
    except ValueError:
        return r.text[:300]
