"""Shared contracts: enumerations, state machines and event names used by every module."""

from __future__ import annotations

from enum import StrEnum

ENGINE_VERSION = "2026.12.2"


class Role(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    MEMBER = "member"
    VIEWER = "viewer"


ROLE_RANK = {Role.VIEWER: 0, Role.MEMBER: 1, Role.ADMIN: 2, Role.OWNER: 3}


class FactStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    CONFLICTING = "conflicting"
    EXPIRED = "expired"
    REJECTED = "rejected"


class Confidentiality(StrEnum):
    PUBLIC = "public"  # may be disclosed in documents and provider payloads
    RESTRICTED = "restricted"  # may inform answers after redaction of identities
    CONFIDENTIAL = "confidential"  # never leaves the tenant boundary, never in answers


class EvidenceLabel(StrEnum):
    MOCK = "mock"
    SANDBOX = "sandbox"
    LOCAL = "local"
    LIVE = "live"
    MANUAL = "manual"


class AppStatus(StrEnum):
    DISCOVERED = "discovered"
    ANALYZED = "analyzed"
    SHORTLISTED = "shortlisted"
    RESUME_GENERATED = "resume_generated"
    REVIEW = "review"
    APPROVED = "approved"
    SUBMITTING = "submitting"
    UNCERTAIN = "uncertain"
    SUBMITTED = "submitted"
    RESPONDED = "responded"
    SCREENING = "screening"
    SCHEDULED = "scheduled"
    INTERVIEWED = "interviewed"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    CLOSED = "closed"


_S = AppStatus
_EXIT = {_S.WITHDRAWN, _S.CLOSED}

APP_TRANSITIONS: dict[AppStatus, set[AppStatus]] = {
    _S.DISCOVERED: {_S.ANALYZED} | _EXIT,
    _S.ANALYZED: {_S.SHORTLISTED} | _EXIT,
    _S.SHORTLISTED: {_S.RESUME_GENERATED} | _EXIT,
    _S.RESUME_GENERATED: {_S.REVIEW, _S.RESUME_GENERATED} | _EXIT,
    _S.REVIEW: {_S.APPROVED, _S.RESUME_GENERATED} | _EXIT,
    _S.APPROVED: {_S.SUBMITTING, _S.REVIEW, _S.SUBMITTED} | _EXIT,
    _S.SUBMITTING: {_S.SUBMITTED, _S.UNCERTAIN, _S.APPROVED},
    _S.UNCERTAIN: {_S.SUBMITTED, _S.APPROVED, _S.REVIEW},
    _S.SUBMITTED: {_S.RESPONDED, _S.SCREENING, _S.SCHEDULED, _S.OFFER, _S.REJECTED} | _EXIT,
    _S.RESPONDED: {_S.SCREENING, _S.SCHEDULED, _S.OFFER, _S.REJECTED} | _EXIT,
    _S.SCREENING: {_S.SCHEDULED, _S.OFFER, _S.REJECTED} | _EXIT,
    _S.SCHEDULED: {_S.SCHEDULED, _S.INTERVIEWED, _S.REJECTED} | _EXIT,
    _S.INTERVIEWED: {_S.SCHEDULED, _S.OFFER, _S.REJECTED} | _EXIT,
    _S.OFFER: {_S.REJECTED} | _EXIT,
    _S.REJECTED: {_S.CLOSED},
    _S.WITHDRAWN: {_S.CLOSED},
    _S.CLOSED: set(),
}

# Statuses that may only be entered with a receipt or an explicit candidate confirmation.
RECEIPT_REQUIRED = {_S.SUBMITTED}
# Once any of these is reached the submitted document revisions are frozen history.
POST_SUBMISSION = {
    _S.SUBMITTED, _S.RESPONDED, _S.SCREENING, _S.SCHEDULED, _S.INTERVIEWED,
    _S.OFFER, _S.REJECTED, _S.WITHDRAWN, _S.CLOSED,
}
# Statuses in which follow-ups and other scheduled outreach must be cancelled.
OUTREACH_STOP = {_S.REJECTED, _S.WITHDRAWN, _S.CLOSED, _S.OFFER}
KANBAN_ORDER = [s.value for s in AppStatus]


def can_transition(current: str, target: str) -> bool:
    try:
        return AppStatus(target) in APP_TRANSITIONS[AppStatus(current)]
    except (ValueError, KeyError):
        return False


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    INVALIDATED = "invalidated"
    CONSUMED = "consumed"


class ActionType(StrEnum):
    SEND_EMAIL = "send_email"
    SUBMIT_APPLICATION = "submit_application"


class SubmissionMode(StrEnum):
    MANUAL = "manual"
    APPROVAL = "approval"  # default
    POLICY = "policy"  # must be explicitly enabled


class EmailClass(StrEnum):
    RECEIPT = "receipt"
    SHORTLIST = "shortlist"
    INTERVIEW = "interview"
    ASSESSMENT = "assessment"
    DOCUMENT_REQUEST = "document_request"
    REJECTION = "rejection"
    OFFER = "offer"
    BOUNCE = "bounce"
    OPT_OUT = "opt_out"
    JOB_ALERT = "job_alert"
    OTHER = "other"


class Privacy(StrEnum):
    LOCAL = "local"  # runs on this host / private network, no third-party processor
    PRIVATE_CLOUD = "private_cloud"  # enterprise tenancy under the operator's agreement
    PUBLIC_CLOUD = "public_cloud"  # third-party hosted API


PRIVACY_RANK = {Privacy.LOCAL: 0, Privacy.PRIVATE_CLOUD: 1, Privacy.PUBLIC_CLOUD: 2}


class Route(StrEnum):
    COST = "cost"  # classification and other cheap, high-volume work
    QUALITY = "quality"  # resume and letter writing
    LATENCY = "latency"  # interview answers
    PRIVACY = "privacy"  # sensitive tasks


class ReleaseStage(StrEnum):
    DEVELOPMENT_ONLY = "DEVELOPMENT_ONLY"
    FUNCTIONAL_LOCAL_BUILD = "FUNCTIONAL_LOCAL_BUILD"
    STAGING_READY = "STAGING_READY"
    PRODUCTION_CANDIDATE = "PRODUCTION_CANDIDATE"
    PRODUCTION_VERIFIED = "PRODUCTION_VERIFIED"


class Topic:
    """Outbox topics. Consumers are idempotent on (consumer, event id)."""

    JOB_IMPORTED = "job.imported"
    JD_CHANGED = "jd.changed"
    FACT_CHANGED = "fact.changed"
    DOCUMENT_INGESTED = "document.ingested"
    DOCUMENT_DELETED = "document.deleted"
    APPLICATION_STATUS = "application.status_changed"
    APPROVAL_DECIDED = "approval.decided"
    EMAIL_RECEIVED = "email.received"
    EMAIL_SENT = "email.sent"
    FOLLOWUP_DUE = "followup.due"
    ELIGIBILITY_CHANGED = "eligibility.changed"
    EMERGENCY_STOP = "tenant.emergency_stop"


LANGUAGES = {
    "en": "English",
    "en-IN": "Indian English",
    "hi": "Hindi",
    "mr": "Marathi",
    "hinglish": "Hinglish",
}
