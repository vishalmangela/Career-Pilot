"""Tenant-scoped relational model.

Conventions
* every table except ``accounts`` and ``users`` carries ``tenant_id``; candidate data also carries ``user_id``
* foreign keys cascade on tenant/user deletion so account deletion leaves no orphans
* revisions (JD, resume, cover letter, questionnaire, policy) are immutable once written
* ``application_id`` is the shared link across job, correspondence, documents and interviews
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

JSON = JSONB
UUIDT = uuid.UUID


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)
    type_annotation_map = {dict[str, Any]: JSONB, list[Any]: JSONB, datetime: DateTime(timezone=True)}


def _fk(target: str, *, nullable: bool = False, ondelete: str = "CASCADE", index: bool = True) -> Mapped[Any]:
    return mapped_column(ForeignKey(target, ondelete=ondelete), nullable=nullable, index=index)


class IdMixin:
    id: Mapped[UUIDT] = mapped_column(primary_key=True, default=uuid.uuid4, server_default=text("gen_random_uuid()"))


class TimeMixin:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class TenantMixin(IdMixin, TimeMixin):
    tenant_id: Mapped[UUIDT] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), index=True)


class OwnedMixin(TenantMixin):
    user_id: Mapped[UUIDT] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


def jdict() -> Mapped[dict[str, Any]]:
    return mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))


def jlist() -> Mapped[list[Any]]:
    return mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


# --------------------------------------------------------------------------- identity


class Account(IdMixin, TimeMixin, Base):
    """A tenant."""

    __tablename__ = "accounts"
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    settings: Mapped[dict[str, Any]] = jdict()
    local_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    emergency_stop: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    emergency_stop_at: Mapped[datetime | None]
    emergency_stop_reason: Mapped[str | None] = mapped_column(Text)
    retention_days: Mapped[int] = mapped_column(Integer, default=730)


class User(IdMixin, TimeMixin, Base):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(320), unique=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str | None] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(20), default="active")
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    mfa_secret_enc: Mapped[str | None] = mapped_column(Text)
    mfa_recovery_hashes: Mapped[list[Any]] = jlist()
    sso_provider: Mapped[str | None] = mapped_column(String(30))
    sso_subject: Mapped[str | None] = mapped_column(String(200))
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None]
    last_login_at: Mapped[datetime | None]
    __table_args__ = (UniqueConstraint("sso_provider", "sso_subject"),)


class Membership(TenantMixin, Base):
    __tablename__ = "memberships"
    user_id: Mapped[UUIDT] = _fk("users.id")
    role: Mapped[str] = mapped_column(String(20), default="member")
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)


class Session(IdMixin, TimeMixin, Base):
    __tablename__ = "sessions"
    tenant_id: Mapped[UUIDT] = _fk("accounts.id")
    user_id: Mapped[UUIDT] = _fk("users.id")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(20), default="web")  # web | api | desktop
    label: Mapped[str] = mapped_column(String(120), default="")
    mfa_pending: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(300))


class Preference(OwnedMixin, Base):
    __tablename__ = "preferences"
    data: Mapped[dict[str, Any]] = jdict()
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)


class SecretReference(TenantMixin, Base):
    """Pointer to a secret. The API never returns secret material."""

    __tablename__ = "secret_references"
    name: Mapped[str] = mapped_column(String(120))
    backend: Mapped[str] = mapped_column(String(20))  # env | file | vault
    locator: Mapped[str | None] = mapped_column(String(400))  # env var name or file path
    ciphertext: Mapped[str | None] = mapped_column(Text)  # vault backend: AES-256-GCM envelope
    key_version: Mapped[int] = mapped_column(Integer, default=1)
    rotated_at: Mapped[datetime | None]
    created_by: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="SET NULL", index=False)
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)


class AuditEvent(IdMixin, Base):
    """Append-only, hash-chained per tenant."""

    __tablename__ = "audit_events"
    tenant_id: Mapped[UUIDT] = _fk("accounts.id")
    seq: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)
    actor_type: Mapped[str] = mapped_column(String(20))  # user | agent | policy | system | worker
    actor_id: Mapped[str | None] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80), index=True)
    target_type: Mapped[str | None] = mapped_column(String(60))
    target_id: Mapped[str | None] = mapped_column(String(80))
    detail: Mapped[dict[str, Any]] = jdict()
    ip: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64), index=True)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("tenant_id", "seq"),)


class Notification(OwnedMixin, Base):
    __tablename__ = "notifications"
    kind: Mapped[str] = mapped_column(String(40))
    severity: Mapped[str] = mapped_column(String(12), default="info")
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    link: Mapped[str | None] = mapped_column(String(300))
    read_at: Mapped[datetime | None]
    dedupe_key: Mapped[str | None] = mapped_column(String(120))
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "dedupe_key"),)


# --------------------------------------------------------------------------- documents & evidence


class Document(OwnedMixin, Base):
    __tablename__ = "documents"
    kind: Mapped[str] = mapped_column(String(30), index=True)
    filename: Mapped[str] = mapped_column(String(260))
    mime: Mapped[str] = mapped_column(String(120))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    storage_key: Mapped[str] = mapped_column(String(300))
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    scan_status: Mapped[str] = mapped_column(String(20), default="clean")
    scan_detail: Mapped[dict[str, Any]] = jdict()
    confidentiality: Mapped[str] = mapped_column(String(20), default="restricted")
    status: Mapped[str] = mapped_column(String(20), default="stored")  # stored | parsed | failed | deleted
    origin: Mapped[str] = mapped_column(String(20), default="upload")  # upload | generated | email
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    meta: Mapped[dict[str, Any]] = jdict()
    deleted_at: Mapped[datetime | None]


class DocumentPage(TenantMixin, Base):
    __tablename__ = "document_pages"
    document_id: Mapped[UUIDT] = _fk("documents.id")
    page_no: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    ocr: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("document_id", "page_no"),)


class CareerFact(OwnedMixin, Base):
    """One atomic, source-traceable statement about the candidate."""

    __tablename__ = "career_facts"
    fact_type: Mapped[str] = mapped_column(String(30), index=True)
    topic: Mapped[str | None] = mapped_column(String(40), index=True)
    title: Mapped[str] = mapped_column(String(300))
    statement: Mapped[str] = mapped_column(Text)
    value: Mapped[dict[str, Any]] = jdict()
    source_document_id: Mapped[UUIDT | None] = _fk("documents.id", nullable=True, ondelete="SET NULL")
    source_page: Mapped[int | None] = mapped_column(Integer)
    source_excerpt: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_on: Mapped[date | None] = mapped_column(Date)
    confidentiality: Mapped[str] = mapped_column(String(20), default="restricted")
    disclosure_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="unverified", index=True)
    verified_at: Mapped[datetime | None]
    verified_by: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="SET NULL", index=False)
    origin: Mapped[str] = mapped_column(String(24), default="import")  # import | manual | onboarding_draft
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    __table_args__ = (
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        CheckConstraint(
            "status IN ('unverified','verified','conflicting','expired','rejected')", name="status_valid"
        ),
    )


class FactRevision(TenantMixin, Base):
    """History of every change to a fact — verified facts are never silently modified."""

    __tablename__ = "fact_revisions"
    fact_id: Mapped[UUIDT] = _fk("career_facts.id")
    revision: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict[str, Any]] = jdict()
    changed_by: Mapped[str] = mapped_column(String(80))
    reason: Mapped[str] = mapped_column(String(200), default="")
    __table_args__ = (UniqueConstraint("fact_id", "revision"),)


class FactConflict(OwnedMixin, Base):
    __tablename__ = "fact_conflicts"
    kind: Mapped[str] = mapped_column(String(30))  # date_conflict | overlap | expired_credential | metric_inconsistency
    fact_ids: Mapped[list[Any]] = jlist()
    description: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | resolved | dismissed
    resolution: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "fingerprint"),)


class Project(OwnedMixin, Base):
    """Case library entry."""

    __tablename__ = "projects"
    title: Mapped[str] = mapped_column(String(300))
    industry: Mapped[str | None] = mapped_column(String(120))
    problem: Mapped[str] = mapped_column(Text, default="")
    constraints: Mapped[str] = mapped_column(Text, default="")
    architecture: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(Text, default="")
    investigation: Mapped[str] = mapped_column(Text, default="")
    root_cause: Mapped[str] = mapped_column(Text, default="")
    technical_actions: Mapped[str] = mapped_column(Text, default="")
    managerial_actions: Mapped[str] = mapped_column(Text, default="")
    resolution: Mapped[str] = mapped_column(Text, default="")
    impact: Mapped[str] = mapped_column(Text, default="")
    lessons: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list[Any]] = jlist()
    evidence_fact_ids: Mapped[list[Any]] = jlist()
    customer_name: Mapped[str | None] = mapped_column(String(200))
    customer_identity_cleared: Mapped[bool] = mapped_column(Boolean, default=False)
    internal_terms: Mapped[list[Any]] = jlist()  # strings that must be redacted unless cleared
    confidentiality: Mapped[str] = mapped_column(String(20), default="restricted")
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)  # draft | verified | rejected
    verified_at: Mapped[datetime | None]


class Embedding(TenantMixin, Base):
    """Retrieval index. Always filtered by tenant, user and (when set) application before ranking."""

    __tablename__ = "embeddings"
    user_id: Mapped[UUIDT] = _fk("users.id")
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    owner_type: Mapped[str] = mapped_column(String(30))  # fact | project | jd | resume | email | research
    owner_id: Mapped[UUIDT] = mapped_column(index=True)
    chunk_no: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    revision_key: Mapped[str] = mapped_column(String(80), default="")
    confidentiality: Mapped[str] = mapped_column(String(20), default="restricted")
    model: Mapped[str] = mapped_column(String(80))
    dims: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[Any] = mapped_column(Vector())
    tsv: Mapped[Any] = mapped_column(TSVECTOR, Computed("to_tsvector('english', content)", persisted=True))
    __table_args__ = (
        UniqueConstraint("owner_type", "owner_id", "chunk_no", "model"),
        Index("ix_embeddings_scope", "tenant_id", "user_id", "application_id", "owner_type"),
        Index("ix_embeddings_tsv", "tsv", postgresql_using="gin"),
    )


# --------------------------------------------------------------------------- jobs


class JobSource(OwnedMixin, Base):
    __tablename__ = "job_sources"
    source_key: Mapped[str] = mapped_column(String(40))
    label: Mapped[str] = mapped_column(String(120), default="")
    config: Mapped[dict[str, Any]] = jdict()
    secret_ref_id: Mapped[UUIDT | None] = _fk("secret_references.id", nullable=True, ondelete="SET NULL", index=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    cursor: Mapped[dict[str, Any]] = jdict()
    last_sync_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None]
    discovery_verified_at: Mapped[datetime | None]
    discovery_verification: Mapped[str] = mapped_column(String(20), default="untested")  # untested|mock|sandbox|live|failed
    submission_verified_at: Mapped[datetime | None]
    submission_verification: Mapped[str] = mapped_column(String(20), default="untested")
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "source_key", "label"),)


class Employer(OwnedMixin, Base):
    __tablename__ = "employers"
    name: Mapped[str] = mapped_column(String(200))
    normalized_name: Mapped[str] = mapped_column(String(200))
    industry: Mapped[str | None] = mapped_column(String(120))
    website: Mapped[str | None] = mapped_column(String(300))
    domains: Mapped[list[Any]] = jlist()
    research: Mapped[dict[str, Any]] = jdict()  # {items:[{claim, source, url, as_of}], technology:[], notes}
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "normalized_name"),)


class Recruiter(OwnedMixin, Base):
    __tablename__ = "recruiters"
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL")
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(40))
    title: Mapped[str | None] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(60), default="manual")
    authorized: Mapped[bool] = mapped_column(Boolean, default=False)  # candidate confirmed this is a recruiting contact
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "email"),)


class Job(OwnedMixin, Base):
    __tablename__ = "jobs"
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL")
    source_key: Mapped[str] = mapped_column(String(40), index=True)
    source_job_id: Mapped[str] = mapped_column(String(200))
    canonical_url: Mapped[str | None] = mapped_column(String(600))
    title: Mapped[str] = mapped_column(String(300))
    normalized_title: Mapped[str] = mapped_column(String(300), index=True)
    employer_name: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str | None] = mapped_column(String(200))
    locations: Mapped[list[Any]] = jlist()
    work_mode: Mapped[str | None] = mapped_column(String(20))  # onsite | hybrid | remote
    seniority: Mapped[str | None] = mapped_column(String(30))
    employment_type: Mapped[str | None] = mapped_column(String(30))  # permanent | contract
    industry: Mapped[str | None] = mapped_column(String(120))
    salary_min: Mapped[float | None] = mapped_column(Numeric(14, 2))
    salary_max: Mapped[float | None] = mapped_column(Numeric(14, 2))
    salary_currency: Mapped[str | None] = mapped_column(String(8))
    salary_period: Mapped[str | None] = mapped_column(String(12))
    posted_at: Mapped[datetime | None] = mapped_column(index=True)
    expires_at: Mapped[datetime | None]
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)  # active | expired | archived | duplicate
    saved: Mapped[bool] = mapped_column(Boolean, default=False)
    fingerprint: Mapped[str] = mapped_column(String(32), index=True)  # 64-bit simhash, hex
    dedupe_key: Mapped[str] = mapped_column(String(64), index=True)
    duplicate_of_id: Mapped[UUIDT | None] = _fk("jobs.id", nullable=True, ondelete="SET NULL")
    seen_sources: Mapped[list[Any]] = jlist()  # every (source_key, source_job_id, url) that resolved to this job
    current_revision_id: Mapped[UUIDT | None] = mapped_column()
    first_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "source_key", "source_job_id"),)


class JDRevision(TenantMixin, Base):
    """Immutable snapshot of a job description."""

    __tablename__ = "jd_revisions"
    job_id: Mapped[UUIDT] = _fk("jobs.id")
    revision_no: Mapped[int] = mapped_column(Integer)
    raw_text: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str] = mapped_column(String(64))
    parsed: Mapped[dict[str, Any]] = jdict()
    injection_flags: Mapped[list[Any]] = jlist()
    diff_from_prev: Mapped[dict[str, Any]] = jdict()
    __table_args__ = (UniqueConstraint("job_id", "revision_no"), UniqueConstraint("job_id", "text_hash"))


class Requirement(TenantMixin, Base):
    __tablename__ = "requirements"
    job_id: Mapped[UUIDT] = _fk("jobs.id")
    jd_revision_id: Mapped[UUIDT] = _fk("jd_revisions.id")
    category: Mapped[str] = mapped_column(String(30), index=True)
    key: Mapped[str] = mapped_column(String(80))
    text: Mapped[str] = mapped_column(Text)
    importance: Mapped[str] = mapped_column(String(12), default="must")  # must | preferred
    value: Mapped[dict[str, Any]] = jdict()
    source_excerpt: Mapped[str | None] = mapped_column(Text)


class Match(OwnedMixin, Base):
    __tablename__ = "matches"
    job_id: Mapped[UUIDT] = _fk("jobs.id")
    jd_revision_id: Mapped[UUIDT] = _fk("jd_revisions.id")
    weights: Mapped[dict[str, Any]] = jdict()
    earned_points: Mapped[float] = mapped_column(Float)
    unknown_weight: Mapped[float] = mapped_column(Float)
    known_weight: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float, index=True)
    band: Mapped[str] = mapped_column(String(12))
    eligibility: Mapped[str] = mapped_column(String(12))  # eligible | ineligible | review
    components: Mapped[list[Any]] = jlist()
    gates: Mapped[list[Any]] = jlist()
    profile_hash: Mapped[str] = mapped_column(String(64))
    engine_version: Mapped[str] = mapped_column(String(20))
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    __table_args__ = (UniqueConstraint("job_id", "jd_revision_id", "profile_hash", "user_id"),)


class SalaryDatum(OwnedMixin, Base):
    __tablename__ = "salary_data"
    role: Mapped[str] = mapped_column(String(200))
    location: Mapped[str | None] = mapped_column(String(120))
    employer: Mapped[str | None] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(8))
    period: Mapped[str] = mapped_column(String(12), default="year")
    low: Mapped[float | None] = mapped_column(Numeric(14, 2))
    median: Mapped[float | None] = mapped_column(Numeric(14, 2))
    high: Mapped[float | None] = mapped_column(Numeric(14, 2))
    source: Mapped[str] = mapped_column(String(200))
    source_url: Mapped[str | None] = mapped_column(String(600))
    as_of: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="")


# --------------------------------------------------------------------------- resume studio


class Resume(OwnedMixin, Base):
    __tablename__ = "resumes"
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(12), default="master")  # master | tailored
    variant_key: Mapped[str] = mapped_column(String(40))
    length: Mapped[str] = mapped_column(String(12), default="two_page")  # one_page | two_page | executive
    job_id: Mapped[UUIDT | None] = _fk("jobs.id", nullable=True, ondelete="SET NULL")
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL")
    current_revision_id: Mapped[UUIDT | None] = mapped_column()


class ResumeRevision(TenantMixin, Base):
    __tablename__ = "resume_revisions"
    resume_id: Mapped[UUIDT] = _fk("resumes.id")
    revision_no: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict[str, Any]] = jdict()  # structured resume; every claim carries fact ids
    content_hash: Mapped[str] = mapped_column(String(64))
    quality: Mapped[dict[str, Any]] = jdict()  # coverage, unsupported claims, readability, repetition, chronology
    ats_report: Mapped[dict[str, Any]] = jdict()
    export_status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | ok | blocked
    docx_document_id: Mapped[UUIDT | None] = _fk("documents.id", nullable=True, ondelete="SET NULL", index=False)
    pdf_document_id: Mapped[UUIDT | None] = _fk("documents.id", nullable=True, ondelete="SET NULL", index=False)
    filename_base: Mapped[str | None] = mapped_column(String(200))
    created_by: Mapped[str] = mapped_column(String(80), default="user")  # actor reference, e.g. user:<uuid>
    note: Mapped[str] = mapped_column(String(300), default="")
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)  # pinned by a submission, never deleted
    __table_args__ = (UniqueConstraint("resume_id", "revision_no"),)


class CoverLetter(OwnedMixin, Base):
    __tablename__ = "cover_letters"
    name: Mapped[str] = mapped_column(String(200))
    job_id: Mapped[UUIDT | None] = _fk("jobs.id", nullable=True, ondelete="SET NULL")
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL")
    current_revision_id: Mapped[UUIDT | None] = mapped_column()


class CoverLetterRevision(TenantMixin, Base):
    __tablename__ = "cover_letter_revisions"
    cover_letter_id: Mapped[UUIDT] = _fk("cover_letters.id")
    revision_no: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict[str, Any]] = jdict()
    content_hash: Mapped[str] = mapped_column(String(64))
    quality: Mapped[dict[str, Any]] = jdict()
    docx_document_id: Mapped[UUIDT | None] = _fk("documents.id", nullable=True, ondelete="SET NULL", index=False)
    pdf_document_id: Mapped[UUIDT | None] = _fk("documents.id", nullable=True, ondelete="SET NULL", index=False)
    filename_base: Mapped[str | None] = mapped_column(String(200))
    created_by: Mapped[str] = mapped_column(String(80), default="user")  # actor reference, e.g. user:<uuid>
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("cover_letter_id", "revision_no"),)


class ReusableAnswer(OwnedMixin, Base):
    """Stored answers to common application questions, encrypted at rest."""

    __tablename__ = "reusable_answers"
    question_key: Mapped[str] = mapped_column(String(80))
    question_text: Mapped[str] = mapped_column(Text)
    answer_enc: Mapped[str] = mapped_column(Text)
    sensitivity: Mapped[str] = mapped_column(String(20), default="normal")  # normal | sensitive | legal | compensation
    always_review: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "question_key"),)


class QuestionnaireRevision(TenantMixin, Base):
    __tablename__ = "questionnaire_revisions"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    revision_no: Mapped[int] = mapped_column(Integer)
    answers_enc: Mapped[str] = mapped_column(Text)
    review_items: Mapped[list[Any]] = jlist()  # questions that need candidate review and why
    content_hash: Mapped[str] = mapped_column(String(64))
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("application_id", "revision_no"),)


# --------------------------------------------------------------------------- applications


class Application(OwnedMixin, Base):
    __tablename__ = "applications"
    job_id: Mapped[UUIDT] = _fk("jobs.id")
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL")
    status: Mapped[str] = mapped_column(String(24), default="discovered", index=True)
    submission_mode: Mapped[str] = mapped_column(String(12), default="approval")
    connector_key: Mapped[str | None] = mapped_column(String(40))
    recipient: Mapped[str | None] = mapped_column(String(320))
    pinned_jd_revision_id: Mapped[UUIDT | None] = _fk("jd_revisions.id", nullable=True, ondelete="RESTRICT", index=False)
    pinned_resume_revision_id: Mapped[UUIDT | None] = _fk("resume_revisions.id", nullable=True, ondelete="RESTRICT", index=False)
    pinned_cover_letter_revision_id: Mapped[UUIDT | None] = _fk(
        "cover_letter_revisions.id", nullable=True, ondelete="RESTRICT", index=False
    )
    pinned_questionnaire_revision_id: Mapped[UUIDT | None] = mapped_column()
    resume_id: Mapped[UUIDT | None] = _fk("resumes.id", nullable=True, ondelete="SET NULL", index=False)
    cover_letter_id: Mapped[UUIDT | None] = _fk("cover_letters.id", nullable=True, ondelete="SET NULL", index=False)
    submitted_at: Mapped[datetime | None]
    lock_token: Mapped[str | None] = mapped_column(String(64))
    lock_expires_at: Mapped[datetime | None]
    version: Mapped[int] = mapped_column(Integer, default=1)
    priority: Mapped[str] = mapped_column(String(12), default="normal")
    notes: Mapped[str] = mapped_column(Text, default="")
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "job_id"),
        CheckConstraint(
            "status <> 'submitted' OR submitted_at IS NOT NULL", name="submitted_requires_timestamp"
        ),
    )


class ApplicationEvent(TenantMixin, Base):
    __tablename__ = "application_events"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    kind: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str | None] = mapped_column(String(24))
    actor: Mapped[str] = mapped_column(String(80))
    detail: Mapped[dict[str, Any]] = jdict()
    correlation_id: Mapped[str | None] = mapped_column(String(64))


class Approval(OwnedMixin, Base):
    """A decision bound to an exact action, recipient, file set, content hash and policy revision."""

    __tablename__ = "approvals"
    application_id: Mapped[UUIDT | None] = _fk("applications.id", nullable=True)
    action_type: Mapped[str] = mapped_column(String(30), index=True)
    target: Mapped[str] = mapped_column(String(400))
    subject_type: Mapped[str] = mapped_column(String(40))
    subject_id: Mapped[UUIDT] = mapped_column(index=True)
    binding: Mapped[dict[str, Any]] = jdict()
    binding_hash: Mapped[str] = mapped_column(String(64))
    policy_revision_id: Mapped[UUIDT | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    requested_by: Mapped[str] = mapped_column(String(80))
    decided_by: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="SET NULL", index=False)
    decided_at: Mapped[datetime | None]
    decision_note: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime]
    consumed_at: Mapped[datetime | None]
    invalidated_reason: Mapped[str | None] = mapped_column(String(200))
    summary: Mapped[dict[str, Any]] = jdict()


class SubmissionAttempt(TenantMixin, Base):
    __tablename__ = "submission_attempts"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    approval_id: Mapped[UUIDT | None] = _fk("approvals.id", nullable=True, ondelete="SET NULL", index=False)
    connector_key: Mapped[str] = mapped_column(String(40))
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    state: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    external_ref: Mapped[str | None] = mapped_column(String(200))
    dispatch_count: Mapped[int] = mapped_column(Integer, default=0)
    reconcile_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    dispatched_at: Mapped[datetime | None]
    reconcile_after: Mapped[datetime | None]
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        Index(
            "uq_submission_attempts_one_open",
            "application_id",
            unique=True,
            postgresql_where=text("state IN ('pending','dispatched','uncertain','confirmed')"),
        ),
    )


class SubmissionReceipt(TenantMixin, Base):
    __tablename__ = "submission_receipts"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    attempt_id: Mapped[UUIDT | None] = _fk("submission_attempts.id", nullable=True, ondelete="SET NULL", index=False)
    kind: Mapped[str] = mapped_column(String(30))  # connector_receipt | email_receipt | candidate_confirmation
    external_ref: Mapped[str | None] = mapped_column(String(200))
    evidence_label: Mapped[str] = mapped_column(String(12))
    payload: Mapped[dict[str, Any]] = jdict()
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    __table_args__ = (UniqueConstraint("application_id", "kind", "external_ref"),)


# --------------------------------------------------------------------------- mail & CRM


class MailAccount(OwnedMixin, Base):
    __tablename__ = "mail_accounts"
    provider: Mapped[str] = mapped_column(String(20))  # graph | gmail | smtp_imap | sandbox
    address: Mapped[str] = mapped_column(String(320))
    config: Mapped[dict[str, Any]] = jdict()
    secret_ref_id: Mapped[UUIDT | None] = _fk("secret_references.id", nullable=True, ondelete="SET NULL", index=False)
    status: Mapped[str] = mapped_column(String(20), default="disconnected")
    can_send: Mapped[bool] = mapped_column(Boolean, default=False)
    sync_cursor: Mapped[dict[str, Any]] = jdict()
    last_sync_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    verification: Mapped[str] = mapped_column(String(20), default="untested")
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "provider", "address"),)


class EmailThread(OwnedMixin, Base):
    __tablename__ = "email_threads"
    mail_account_id: Mapped[UUIDT | None] = _fk("mail_accounts.id", nullable=True, ondelete="SET NULL")
    application_id: Mapped[UUIDT | None] = _fk("applications.id", nullable=True, ondelete="SET NULL")
    employer_id: Mapped[UUIDT | None] = _fk("employers.id", nullable=True, ondelete="SET NULL", index=False)
    recruiter_id: Mapped[UUIDT | None] = _fk("recruiters.id", nullable=True, ondelete="SET NULL", index=False)
    subject: Mapped[str] = mapped_column(String(500), default="")
    provider_thread_id: Mapped[str | None] = mapped_column(String(300), index=True)
    counterpart: Mapped[str | None] = mapped_column(String(320), index=True)
    classification: Mapped[str | None] = mapped_column(String(24))
    match_status: Mapped[str] = mapped_column(String(16), default="unmatched")  # matched | ambiguous | unmatched
    match_candidates: Mapped[list[Any]] = jlist()
    last_message_at: Mapped[datetime | None] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(16), default="open")


class EmailMessage(TenantMixin, Base):
    __tablename__ = "email_messages"
    user_id: Mapped[UUIDT] = _fk("users.id")
    thread_id: Mapped[UUIDT] = _fk("email_threads.id")
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    direction: Mapped[str] = mapped_column(String(3))  # in | out
    kind: Mapped[str] = mapped_column(String(30), default="other")  # application | follow_up | thank_you | ...
    provider_message_id: Mapped[str | None] = mapped_column(String(400))
    in_reply_to: Mapped[str | None] = mapped_column(String(400))
    from_addr: Mapped[str] = mapped_column(String(320))
    to_addrs: Mapped[list[Any]] = jlist()
    cc_addrs: Mapped[list[Any]] = jlist()
    subject: Mapped[str] = mapped_column(String(500), default="")
    body_text: Mapped[str] = mapped_column(Text, default="")
    body_hash: Mapped[str] = mapped_column(String(64))
    attachments: Mapped[list[Any]] = jlist()  # [{document_id, filename, sha256}]
    status: Mapped[str] = mapped_column(String(20), default="draft", index=True)
    classification: Mapped[str | None] = mapped_column(String(24))
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    classification_evidence: Mapped[list[Any]] = jlist()
    injection_flags: Mapped[list[Any]] = jlist()
    idempotency_key: Mapped[str | None] = mapped_column(String(80), unique=True)
    error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None]
    received_at: Mapped[datetime | None]
    evidence_label: Mapped[str | None] = mapped_column(String(12))
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "direction", "provider_message_id"),)


class Suppression(OwnedMixin, Base):
    __tablename__ = "suppressions"
    email: Mapped[str] = mapped_column(String(320))
    reason: Mapped[str] = mapped_column(String(30))  # opt_out | permanent_bounce | manual
    source_message_id: Mapped[UUIDT | None] = mapped_column()
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "email"),)


class FollowUp(OwnedMixin, Base):
    __tablename__ = "follow_ups"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    thread_id: Mapped[UUIDT | None] = _fk("email_threads.id", nullable=True, ondelete="SET NULL", index=False)
    sequence_no: Mapped[int] = mapped_column(Integer)
    due_at: Mapped[datetime] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(20), default="scheduled", index=True)
    cancel_reason: Mapped[str | None] = mapped_column(String(60))
    message_id: Mapped[UUIDT | None] = mapped_column()
    workflow_id: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (UniqueConstraint("application_id", "sequence_no"),)


class CalendarEvent(OwnedMixin, Base):
    __tablename__ = "calendar_events"
    application_id: Mapped[UUIDT | None] = _fk("applications.id", nullable=True)
    interview_id: Mapped[UUIDT | None] = mapped_column()
    provider: Mapped[str] = mapped_column(String(20), default="internal")
    provider_event_id: Mapped[str | None] = mapped_column(String(400))
    title: Mapped[str] = mapped_column(String(300))
    starts_at: Mapped[datetime] = mapped_column(index=True)
    ends_at: Mapped[datetime | None]
    timezone: Mapped[str] = mapped_column(String(60), default="Asia/Kolkata")
    location: Mapped[str | None] = mapped_column(String(500))
    platform: Mapped[str | None] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="confirmed")
    reminder_at: Mapped[datetime | None]
    reminder_sent_at: Mapped[datetime | None]
    source_message_id: Mapped[UUIDT | None] = mapped_column()
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "provider", "provider_event_id"),)


# --------------------------------------------------------------------------- interviews


class Workspace(OwnedMixin, Base):
    """One preparation workspace per application."""

    __tablename__ = "workspaces"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    jd_revision_id: Mapped[UUIDT | None] = mapped_column()
    resume_revision_id: Mapped[UUIDT | None] = mapped_column()
    documents_state: Mapped[str] = mapped_column(String(12), default="draft")  # draft | submitted
    research: Mapped[dict[str, Any]] = jdict()
    skill_gaps: Mapped[list[Any]] = jlist()
    private_notes: Mapped[str] = mapped_column(Text, default="")
    library_config: Mapped[dict[str, Any]] = jdict()
    library_status: Mapped[dict[str, Any]] = jdict()
    index_revision: Mapped[str] = mapped_column(String(80), default="")
    __table_args__ = (UniqueConstraint("application_id"),)


class Interview(OwnedMixin, Base):
    __tablename__ = "interviews"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    round_name: Mapped[str] = mapped_column(String(120), default="Round 1")
    round_type: Mapped[str] = mapped_column(String(30), default="technical")
    scheduled_at: Mapped[datetime | None] = mapped_column(index=True)
    duration_min: Mapped[int] = mapped_column(Integer, default=60)
    platform: Mapped[str | None] = mapped_column(String(30))
    meeting_url: Mapped[str | None] = mapped_column(String(600))
    interviewers: Mapped[list[Any]] = jlist()
    status: Mapped[str] = mapped_column(String(20), default="scheduled")
    source_message_id: Mapped[UUIDT | None] = mapped_column()
    notes: Mapped[str] = mapped_column(Text, default="")


class Question(OwnedMixin, Base):
    __tablename__ = "questions"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    category: Mapped[str] = mapped_column(String(24), index=True)
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    topic: Mapped[str] = mapped_column(String(40), index=True)
    competency: Mapped[str] = mapped_column(String(80), default="")
    text: Mapped[str] = mapped_column(Text)
    norm_hash: Mapped[str] = mapped_column(String(64))
    rationale: Mapped[str] = mapped_column(Text, default="")
    concise_answer: Mapped[str] = mapped_column(Text, default="")
    detailed_answer: Mapped[str] = mapped_column(Text, default="")
    example: Mapped[dict[str, Any]] = jdict()
    evidence: Mapped[list[Any]] = jlist()
    follow_ups: Mapped[list[Any]] = jlist()
    mistakes: Mapped[list[Any]] = jlist()
    keywords: Mapped[list[Any]] = jlist()
    references: Mapped[list[Any]] = jlist()
    uncertainty: Mapped[str] = mapped_column(Text, default="")
    practice_status: Mapped[str] = mapped_column(String(16), default="new")
    is_prediction: Mapped[bool] = mapped_column(Boolean, default=True)
    jd_revision_id: Mapped[UUIDT | None] = mapped_column()
    requirement_keys: Mapped[list[Any]] = jlist()
    stale: Mapped[bool] = mapped_column(Boolean, default=False)
    answer_revision_key: Mapped[str] = mapped_column(String(80), default="")
    __table_args__ = (UniqueConstraint("application_id", "norm_hash"),)


class InterviewSession(OwnedMixin, Base):
    __tablename__ = "interview_sessions"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    interview_id: Mapped[UUIDT | None] = mapped_column()
    mode: Mapped[str] = mapped_column(String(12))  # typed | mock | live
    status: Mapped[str] = mapped_column(String(12), default="active")
    config: Mapped[dict[str, Any]] = jdict()
    consent: Mapped[dict[str, Any]] = jdict()
    history_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    history_expires_at: Mapped[datetime | None]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
    metrics: Mapped[dict[str, Any]] = jdict()  # latency samples and counts only — never transcript text


class SessionTurn(TenantMixin, Base):
    """Written only when the candidate opted in to encrypted history."""

    __tablename__ = "session_turns"
    session_id: Mapped[UUIDT] = _fk("interview_sessions.id")
    turn_no: Mapped[int] = mapped_column(Integer)
    payload_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(index=True)
    __table_args__ = (UniqueConstraint("session_id", "turn_no"),)


class Feedback(OwnedMixin, Base):
    __tablename__ = "feedback"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    session_id: Mapped[UUIDT | None] = _fk("interview_sessions.id", nullable=True, ondelete="SET NULL")
    overall: Mapped[float] = mapped_column(Float)
    scores: Mapped[dict[str, Any]] = jdict()
    evidence: Mapped[list[Any]] = jlist()
    missing_topics: Mapped[list[Any]] = jlist()
    report: Mapped[dict[str, Any]] = jdict()
    plan: Mapped[dict[str, Any]] = jdict()


class PracticeItem(OwnedMixin, Base):
    __tablename__ = "practice_items"
    application_id: Mapped[UUIDT] = _fk("applications.id")
    question_id: Mapped[UUIDT | None] = _fk("questions.id", nullable=True)
    feedback_id: Mapped[UUIDT | None] = _fk("feedback.id", nullable=True, ondelete="SET NULL", index=False)
    kind: Mapped[str] = mapped_column(String(20), default="drill")  # drill | review | daily
    topic: Mapped[str] = mapped_column(String(80), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    # place of the item in the plan that created it (weakest first). Items of one plan share their creation
    # instant and often their due date, so nothing else can keep them in the plan's order.
    position: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    due_on: Mapped[date] = mapped_column(Date, index=True)
    interval_days: Mapped[int] = mapped_column(Integer, default=1)
    ease: Mapped[float] = mapped_column(Float, default=2.5)
    repetitions: Mapped[int] = mapped_column(Integer, default=0)
    last_score: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12), default="due")


# --------------------------------------------------------------------------- AI gateway & agents


class Provider(TenantMixin, Base):
    __tablename__ = "providers"
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    endpoint: Mapped[str | None] = mapped_column(String(500))
    secret_ref_id: Mapped[UUIDT | None] = _fk("secret_references.id", nullable=True, ondelete="SET NULL", index=False)
    auth_type: Mapped[str] = mapped_column(String(20), default="bearer")
    region: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(160))
    embedding_model: Mapped[str | None] = mapped_column(String(160))
    deployment: Mapped[str | None] = mapped_column(String(160))
    api_version: Mapped[str | None] = mapped_column(String(40))
    context_window: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens: Mapped[int] = mapped_column(Integer, default=1024)
    temperature: Mapped[float] = mapped_column(Float, default=0.2)
    timeout_s: Mapped[float] = mapped_column(Float, default=60)
    rate_limit_rpm: Mapped[int | None] = mapped_column(Integer)
    price_in_per_mtok: Mapped[float | None] = mapped_column(Float)
    price_out_per_mtok: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    budget_daily: Mapped[float | None] = mapped_column(Float)
    budget_monthly: Mapped[float | None] = mapped_column(Float)
    privacy: Mapped[str] = mapped_column(String(20), default="public_cloud")
    data_destination_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    routes: Mapped[list[Any]] = jlist()  # routing classes this provider may serve
    quality_tier: Mapped[int] = mapped_column(Integer, default=2)  # 1 basic .. 3 best
    latency_tier: Mapped[int] = mapped_column(Integer, default=2)  # 1 fastest .. 3 slowest
    extra: Mapped[dict[str, Any]] = jdict()  # REST mapping, headers, etc. (no secrets)
    capabilities: Mapped[dict[str, Any]] = jdict()
    last_health: Mapped[dict[str, Any]] = jdict()
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)


class SpeechEngine(TenantMixin, Base):
    """A configured speech-to-text engine. Audio is never stored; this row only says where it may be sent."""

    __tablename__ = "speech_engines"
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    endpoint: Mapped[str | None] = mapped_column(String(500))
    secret_ref_id: Mapped[UUIDT | None] = _fk("secret_references.id", nullable=True, ondelete="SET NULL", index=False)
    region: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(160))
    timeout_s: Mapped[float] = mapped_column(Float, default=20)
    privacy: Mapped[str] = mapped_column(String(20), default="public_cloud")
    data_destination_approved: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    diarize: Mapped[bool] = mapped_column(Boolean, default=False)
    extra: Mapped[dict[str, Any]] = jdict()  # request/response mapping, model directory, etc. (no secrets)
    last_health: Mapped[dict[str, Any]] = jdict()
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)


class Usage(TenantMixin, Base):
    __tablename__ = "usage"
    user_id: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="SET NULL")
    provider_id: Mapped[UUIDT | None] = _fk("providers.id", nullable=True, ondelete="SET NULL")
    provider_name: Mapped[str] = mapped_column(String(120))
    agent_key: Mapped[str | None] = mapped_column(String(60), index=True)
    model: Mapped[str] = mapped_column(String(160), default="")
    operation: Mapped[str] = mapped_column(String(24))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    cost_estimated: Mapped[bool] = mapped_column(Boolean, default=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    correlation_id: Mapped[str | None] = mapped_column(String(64))


class QuotaReservation(TenantMixin, Base):
    __tablename__ = "quota_reservations"
    provider_id: Mapped[UUIDT] = _fk("providers.id")
    amount: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12), default="held")  # held | settled | released
    expires_at: Mapped[datetime]
    correlation_id: Mapped[str | None] = mapped_column(String(64))


class AgentConfig(TenantMixin, Base):
    __tablename__ = "agents"
    agent_key: Mapped[str] = mapped_column(String(60))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    route: Mapped[str] = mapped_column(String(12))
    provider_id: Mapped[UUIDT | None] = _fk("providers.id", nullable=True, ondelete="SET NULL", index=False)
    use_model: Mapped[bool] = mapped_column(Boolean, default=True)  # false = deterministic engine only
    budget_per_run: Mapped[float | None] = mapped_column(Float)
    budget_daily: Mapped[float | None] = mapped_column(Float)
    timeout_s: Mapped[float] = mapped_column(Float, default=30)
    retries: Mapped[int] = mapped_column(Integer, default=1)
    permitted_tools: Mapped[list[Any]] = jlist()
    __table_args__ = (UniqueConstraint("tenant_id", "agent_key"),)


class AgentRun(TenantMixin, Base):
    __tablename__ = "agent_runs"
    user_id: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="CASCADE")
    agent_key: Mapped[str] = mapped_column(String(60), index=True)
    status: Mapped[str] = mapped_column(String(16))  # ok | failed | skipped | denied | timeout
    engine: Mapped[str] = mapped_column(String(20), default="deterministic")  # deterministic | model | hybrid
    provider_name: Mapped[str | None] = mapped_column(String(120))
    input_redacted: Mapped[dict[str, Any]] = jdict()
    output_redacted: Mapped[dict[str, Any]] = jdict()
    decision: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[list[Any]] = jlist()
    error: Mapped[str | None] = mapped_column(Text)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0)
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), index=True)


# --------------------------------------------------------------------------- automation


class Policy(OwnedMixin, Base):
    __tablename__ = "policies"
    name: Mapped[str] = mapped_column(String(200))
    preset_key: Mapped[str | None] = mapped_column(String(60))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    current_revision_id: Mapped[UUIDT | None] = mapped_column()
    active_revision_id: Mapped[UUIDT | None] = mapped_column()
    last_run_at: Mapped[datetime | None]
    next_run_at: Mapped[datetime | None]
    schedule_id: Mapped[str | None] = mapped_column(String(200))
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "name"),)


class PolicyRevision(TenantMixin, Base):
    __tablename__ = "policy_revisions"
    policy_id: Mapped[UUIDT] = _fk("policies.id")
    revision_no: Mapped[int] = mapped_column(Integer)
    source_text: Mapped[str] = mapped_column(Text, default="")
    definition: Mapped[dict[str, Any]] = jdict()
    definition_hash: Mapped[str] = mapped_column(String(64))
    compile_notes: Mapped[list[Any]] = jlist()
    simulation: Mapped[dict[str, Any]] = jdict()
    created_by: Mapped[str] = mapped_column(String(80))
    activated_at: Mapped[datetime | None]
    __table_args__ = (UniqueConstraint("policy_id", "revision_no"),)


class PolicyCounter(TenantMixin, Base):
    """Server-side daily caps. Incremented under a row lock so concurrent workers cannot overshoot."""

    __tablename__ = "policy_counters"
    user_id: Mapped[UUIDT] = _fk("users.id")
    counter_key: Mapped[str] = mapped_column(String(40))
    day: Mapped[date] = mapped_column(Date)
    count: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "counter_key", "day"),
        CheckConstraint("count >= 0", name="count_non_negative"),
    )


class WorkflowRun(TenantMixin, Base):
    __tablename__ = "workflows"
    user_id: Mapped[UUIDT | None] = _fk("users.id", nullable=True, ondelete="CASCADE")
    kind: Mapped[str] = mapped_column(String(40), index=True)
    engine: Mapped[str] = mapped_column(String(16), default="temporal")  # temporal | inline
    workflow_id: Mapped[str] = mapped_column(String(200), unique=True)
    run_id: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)
    policy_id: Mapped[UUIDT | None] = mapped_column()
    policy_revision_id: Mapped[UUIDT | None] = mapped_column()
    application_id: Mapped[UUIDT | None] = mapped_column(index=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    input: Mapped[dict[str, Any]] = jdict()
    result: Mapped[dict[str, Any]] = jdict()
    steps: Mapped[list[Any]] = jlist()
    error: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]


class EffectLedger(TenantMixin, Base):
    """One row per external side effect, keyed so that a replayed step can never repeat it."""

    __tablename__ = "effect_ledger"
    effect_key: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(40))
    state: Mapped[str] = mapped_column(String(12), default="started")  # started | done | failed
    result: Mapped[dict[str, Any]] = jdict()
    __table_args__ = (UniqueConstraint("tenant_id", "effect_key"),)


class Outbox(IdMixin, Base):
    __tablename__ = "outbox"
    tenant_id: Mapped[UUIDT] = _fk("accounts.id")
    topic: Mapped[str] = mapped_column(String(60), index=True)
    payload: Mapped[dict[str, Any]] = jdict()
    dedupe_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    available_at: Mapped[datetime] = mapped_column(server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    dispatched_at: Mapped[datetime | None]


class ProcessedEvent(Base):
    __tablename__ = "processed_events"
    consumer: Mapped[str] = mapped_column(String(60), primary_key=True)
    event_id: Mapped[UUIDT] = mapped_column(primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DataRequest(OwnedMixin, Base):
    """Export and deletion requests (privacy operations)."""

    __tablename__ = "data_requests"
    kind: Mapped[str] = mapped_column(String(12))  # export | delete
    status: Mapped[str] = mapped_column(String(12), default="pending")
    storage_key: Mapped[str | None] = mapped_column(String(300))
    summary: Mapped[dict[str, Any]] = jdict()
    expires_at: Mapped[datetime | None]
