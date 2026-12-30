"""Job sources: the capability matrix and the sync of permitted public feeds.

A source row belongs to one user and names one public board (a Greenhouse board token, a Lever site, a
SmartRecruiters company). A sync:

* reads the provider's whole public listing (paged where the provider pages);
* imports only postings that are new or whose change marker moved (incremental);
* marks postings that left the listing as expired and signals the change, so approvals and follow-ups
  scheduled for them are cancelled - but only when the listing was read completely;
* leaves cross-source de-duplication to the importer.

Where the request goes is decided by the installation, never by the user: the provider's documented API
origin in live mode, the bundled sandbox otherwise. Verification is recorded separately for discovery and
for submission, and says ``live`` only after a successful run against the real service.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from cp_connectors.importers import RawJob
from cp_connectors.sources import CAPABILITIES, FEEDS, FeedError, capability, feed_base, read_feed
from cp_contracts import Role, Topic
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from .. import models as m
from ..config import get_settings
from ..core import Ctx, audit, emit, owned, scoped, utcnow
from ..errors import Conflict, NotFound, PolicyBlocked, Unavailable, Unprocessable
from . import jobs

SYNC_EVERY = timedelta(hours=4)  # the specification's default discovery interval
MAX_SOURCES = 50

# Employers whose public boards listed openings in India when they were read on 2026-12-30.
# shortcut: a fixed list for one country, extend it (or key it by country) when candidates elsewhere need it
STARTER_BOARDS: dict[str, dict[str, str]] = {
    "greenhouse": {"okta": "Okta", "mongodb": "MongoDB", "zscaler": "Zscaler", "purestorage": "Pure Storage",
                   "databricks": "Databricks", "sigmoid": "Sigmoid", "rubrik": "Rubrik", "inmobi": "InMobi",
                   "highradius": "HighRadius", "nice": "NICE", "netskope": "Netskope", "twilio": "Twilio",
                   "sumologic": "Sumo Logic", "druva": "Druva", "elastic": "Elastic", "commvault": "Commvault",
                   "gitlab": "GitLab"},
    "lever": {"paytm": "Paytm", "meesho": "Meesho", "hevodata": "Hevo Data", "zeta": "Zeta", "saviynt": "Saviynt",
              "jumpcloud": "JumpCloud", "coupa": "Coupa"},
}
STARTER_PLACES = ["India", "Mumbai", "Pune", "Bengaluru", "Bangalore", "Hyderabad", "Gurgaon", "Gurugram", "Noida", "Chennai", "Delhi"]


class SourceIn(BaseModel):
    source_key: str = Field(min_length=1, max_length=40)
    label: str = Field(default="", max_length=120)  # shown to the user; also used as the employer name
    config: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class SourcePatch(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    config: dict[str, Any] | None = None
    enabled: bool | None = None


def feed_mode() -> str:
    s = get_settings()
    return s.job_feeds or s.external_actions


def _clean_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    try:
        clean = FEEDS[kind].validate(config)
    except FeedError as e:
        raise Unprocessable(str(e), code="bad_source_config") from e
    employer = str(config.get("employer") or "").strip()[:200]
    places = config.get("places") or []
    if not isinstance(places, list) or len(places) > 40 or not all(isinstance(p, str) and 0 < len(p.strip()) <= 80 for p in places):
        raise Unprocessable("places must be a list of at most 40 place names", code="bad_source_config")
    return {**clean, **({"employer": employer} if employer else {}), **({"places": [p.strip() for p in places]} if places else {})}


def _in_places(location: str | None, places: list[str]) -> bool:
    """Whole words only: "India" does not match "Indiana"."""
    return any(re.search(rf"\b{re.escape(p)}\b", location or "", re.I) for p in places)


def source_view(src: m.JobSource) -> dict[str, Any]:
    cap = capability(src.source_key)
    return {
        "id": str(src.id), "source_key": src.source_key, "label": src.label, "config": src.config, "enabled": src.enabled,
        "documentation": cap.documentation if cap else None,
        "last_sync_at": src.last_sync_at.isoformat() if src.last_sync_at else None,
        "last_error": src.last_error, "last_error_at": src.last_error_at.isoformat() if src.last_error_at else None,
        "postings_listed": len((src.cursor or {}).get("seen") or {}), "last_result": (src.cursor or {}).get("last"),
        "discovery": {"verification": src.discovery_verification,
                      "verified_at": src.discovery_verified_at.isoformat() if src.discovery_verified_at else None},
        "submission": {"verification": src.submission_verification,
                       "verified_at": src.submission_verified_at.isoformat() if src.submission_verified_at else None},
    }


async def list_sources(ctx: Ctx) -> list[dict[str, Any]]:
    rows = (await ctx.db.execute(scoped(ctx, m.JobSource).order_by(m.JobSource.created_at))).scalars().all()
    return [source_view(r) for r in rows]


async def matrix(ctx: Ctx) -> dict[str, Any]:
    """Every source the specification names: what is allowed, how it authenticates, where it is documented,
    and - separately for discovery and for submission - what has actually been verified."""
    mine: dict[str, list[m.JobSource]] = {}
    for r in (await ctx.db.execute(scoped(ctx, m.JobSource).order_by(m.JobSource.created_at))).scalars():
        mine.setdefault(r.source_key, []).append(r)
    counts = dict((await ctx.db.execute(select(m.Job.source_key, func.count()).where(
        m.Job.tenant_id == ctx.tenant_id, m.Job.user_id == ctx.user_id).group_by(m.Job.source_key))).all())
    sandbox_receipt = (await ctx.db.execute(select(func.max(m.SubmissionAttempt.created_at)).where(
        m.SubmissionAttempt.tenant_id == ctx.tenant_id, m.SubmissionAttempt.application_id.in_(
            select(m.Application.id).where(m.Application.tenant_id == ctx.tenant_id, m.Application.user_id == ctx.user_id)),
        m.SubmissionAttempt.connector_key == "sandbox_ats", m.SubmissionAttempt.state == "confirmed"))).scalar_one_or_none()
    rank = {"live": 3, "sandbox": 2, "mock": 1, "failed": 0, "untested": 0}
    out = []
    for cap in CAPABILITIES:
        rows = mine.get(cap.key, [])
        best = max(rows, key=lambda r: rank.get(r.discovery_verification, 0), default=None)
        last_sync = max((r.last_sync_at for r in rows if r.last_sync_at), default=None)
        err = max((r for r in rows if r.last_error_at), key=lambda r: r.last_error_at, default=None)
        submission_state = "untested"
        if cap.key == "sandbox_ats" and sandbox_receipt is not None:
            submission_state = "sandbox"
        out.append({
            **cap.model_dump(),
            "automated_discovery": cap.feed_kind is not None and cap.key != "sandbox_ats",
            "jobs_imported": int(counts.get(cap.key, 0)),
            "configured": [source_view(r) for r in rows],
            "last_sync_at": last_sync.isoformat() if last_sync else None,
            "last_error": err.last_error if err else None,
            "last_error_at": err.last_error_at.isoformat() if err else None,
            "discovery_status": {"verification": best.discovery_verification if best else "untested",
                                 "verified_at": best.discovery_verified_at.isoformat() if best and best.discovery_verified_at else None,
                                 "live_verified": bool(best and best.discovery_verification == "live")},
            "submission_status": {"verification": submission_state,
                                  "verified_at": sandbox_receipt.isoformat() if submission_state == "sandbox" else None,
                                  "live_verified": False},
        })
    return {"mode": feed_mode(), "sources": out,
            "legend": {"untested": "never run", "mock": "exercised with recorded or synthetic input only",
                       "sandbox": "run against the bundled sandbox service", "live": "run against the real service by you",
                       "failed": "the last run did not succeed"}}


async def create_source(ctx: Ctx, body: SourceIn) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    cap = capability(body.source_key)
    if cap is None or cap.key != body.source_key:
        raise Unprocessable("unknown job source", code="unknown_source")
    if cap.feed_kind is None:
        raise Unprocessable(f"{cap.label} has no feed this product may read. {cap.notes}", code="no_feed")
    n = (await ctx.db.execute(select(func.count()).select_from(m.JobSource).where(
        m.JobSource.tenant_id == ctx.tenant_id, m.JobSource.user_id == ctx.user_id))).scalar_one()
    if n >= MAX_SOURCES:
        raise Conflict(f"at most {MAX_SOURCES} job sources")
    config = _clean_config(cap.feed_kind, body.config)
    label = body.label.strip() or config.get("employer") or next((str(v) for k, v in config.items() if k != "region"), cap.label)
    dup = (await ctx.db.execute(select(m.JobSource.id).where(
        m.JobSource.tenant_id == ctx.tenant_id, m.JobSource.user_id == ctx.user_id, m.JobSource.source_key == cap.key,
        or_(m.JobSource.label == label, m.JobSource.config == config)))).first()
    if dup:
        raise Conflict("this source is already configured")
    src = m.JobSource(tenant_id=ctx.tenant_id, user_id=ctx.user_id, source_key=cap.key, label=label, config=config,
                      enabled=body.enabled, cursor={})
    ctx.db.add(src)
    await ctx.db.flush()
    await audit(ctx, "job_source.created", "job_source", src.id, {"source_key": cap.key, "label": label})
    await ctx.db.refresh(src)
    return source_view(src)


async def connect_starters(ctx: Ctx) -> dict[str, int]:
    """Connect the known employers' public boards in one step. The scheduler reads them; nothing is fetched here."""
    ctx.require(Role.MEMBER)
    if feed_mode() == "disabled":
        raise PolicyBlocked("reading job feeds is disabled on this installation", code="job_feeds_disabled")
    out = {"connected": 0, "already": 0}
    for kind, boards in STARTER_BOARDS.items():
        name_field = "board_token" if kind == "greenhouse" else "site"
        have = {r.config.get(name_field) for r in (await ctx.db.execute(scoped(ctx, m.JobSource).where(m.JobSource.source_key == kind))).scalars()}
        for token, employer in boards.items():
            if token in have:
                out["already"] += 1
                continue
            try:
                await create_source(ctx, SourceIn(source_key=kind, label=employer, config={
                    name_field: token, "employer": employer, "places": STARTER_PLACES}))
                out["connected"] += 1
            except Conflict:  # the same name is already in use, or the limit of sources is reached
                out["already"] += 1
    return out


async def update_source(ctx: Ctx, source_id: uuid.UUID, body: SourcePatch) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    src = await owned(ctx, m.JobSource, source_id, lock=True, what="job source")
    cap = capability(src.source_key)
    if body.label is not None and body.label.strip():
        src.label = body.label.strip()
    if body.config is not None and cap is not None and cap.feed_kind:
        new = _clean_config(cap.feed_kind, body.config)
        if new != src.config:
            # a different board: what was listed before says nothing about this one
            src.config, src.cursor = new, {}
            src.discovery_verification, src.discovery_verified_at = "untested", None
    if body.enabled is not None:
        src.enabled = body.enabled
    await audit(ctx, "job_source.updated", "job_source", src.id, body.model_dump(exclude_unset=True))
    await ctx.db.flush()
    await ctx.db.refresh(src)
    return source_view(src)


async def delete_source(ctx: Ctx, source_id: uuid.UUID) -> None:
    ctx.require(Role.MEMBER)
    src = await owned(ctx, m.JobSource, source_id, lock=True, what="job source")
    await audit(ctx, "job_source.deleted", "job_source", src.id, {"source_key": src.source_key, "label": src.label})
    await ctx.db.delete(src)  # imported jobs stay; they simply stop being refreshed
    await ctx.db.flush()


def _destination(kind: str, config: dict[str, Any]) -> tuple[str, bool, str]:
    """(base URL, may reach a private address, evidence label) for this installation's mode."""
    s, mode = get_settings(), feed_mode()
    if mode == "disabled":
        raise PolicyBlocked("reading job feeds is disabled on this installation", code="job_feeds_disabled")
    sandbox = s.sandbox_url.rstrip("/")
    if kind == "sandbox_ats":
        return sandbox, True, "sandbox"
    if mode == "sandbox":
        return f"{sandbox}/feeds/{kind}", True, "sandbox"
    return feed_base(kind, config), False, "live"


async def _expire(ctx: Ctx, kind: str, gone: list[str], now: datetime) -> int:
    """Postings the provider no longer lists have been taken down."""
    n = 0
    for sid in gone:
        job = (await ctx.db.execute(scoped(ctx, m.Job).where(
            m.Job.status == "active",
            or_((m.Job.source_key == kind) & (m.Job.source_job_id == sid),
                m.Job.seen_sources.contains([{"source_key": kind, "source_job_id": sid}]))).with_for_update())).scalars().first()
        if job is None:
            continue
        job.status = "expired"
        await emit(ctx, Topic.ELIGIBILITY_CHANGED, {"job_id": str(job.id), "from": "active", "to": "expired"},
                   dedupe_key=f"expired:{job.id}:{now.date()}")
        n += 1
    return n


async def sync_source(ctx: Ctx, source_id: uuid.UUID, *, now: datetime | None = None) -> dict[str, Any]:
    ctx.require(Role.MEMBER)
    now = now or utcnow()
    src = (await ctx.db.execute(scoped(ctx, m.JobSource).where(m.JobSource.id == source_id)
                                .with_for_update(skip_locked=True))).scalar_one_or_none()
    if src is None:
        if (await ctx.db.execute(select(m.JobSource.id).where(
                m.JobSource.id == source_id, m.JobSource.tenant_id == ctx.tenant_id, m.JobSource.user_id == ctx.user_id))).first():
            raise Conflict("this source is being synchronised right now", code="sync_in_progress")
        raise NotFound("job source not found")
    cap = capability(src.source_key)
    if cap is None or cap.feed_kind is None:
        raise Unprocessable("this source has no feed to synchronise", code="no_feed")
    kind = cap.feed_kind
    base, private, label = _destination(kind, src.config)
    known: dict[str, str] = dict((src.cursor or {}).get("seen") or {})
    try:
        res = await read_feed(kind, src.config, known, base_url=base, allow_private=private)
    except FeedError as e:
        src.last_error, src.last_error_at = f"{e.reason}: {e}"[:500], now
        if src.discovery_verification in ("untested", "failed"):
            src.discovery_verification = "failed"
        await audit(ctx, "job_source.sync_failed", "job_source", src.id, {"reason": e.reason})
        await ctx.db.commit()  # the failure is recorded even though the request fails
        raise Unavailable(f"could not read {cap.label}: {e}", code=f"feed_{e.reason}") from e
    employer = src.config.get("employer") or (src.label if src.label != cap.label else None)
    items = [i if i.employer else i.model_copy(update={"employer": employer}) for i in res.items]
    if src.config.get("places"):
        items = [i for i in items if _in_places(i.location, src.config["places"])]
    imported = await jobs.import_jobs(ctx, [RawJob(**i.model_dump()) for i in items], now=now) if items else {
        "created": 0, "updated": 0, "duplicates": 0, "revised": 0, "unchanged": 0, "items": []}
    gone = sorted(set(known) - set(res.markers)) if res.complete else []
    expired = await _expire(ctx, kind, gone, now)
    seen = dict(res.markers) if res.complete else {**known, **res.markers}
    summary = {"listed": len(res.markers), "changed": len(items), "created": imported["created"], "revised": imported["revised"],
               "duplicates": imported["duplicates"], "unchanged_skipped": len(res.markers) - len(items), "expired": expired,
               "requests": res.requests, "complete": res.complete, "evidence_label": label, "at": now.isoformat()}
    src.cursor = {"seen": seen, "last": summary}
    src.last_sync_at, src.last_error, src.last_error_at = now, None, None
    src.discovery_verification, src.discovery_verified_at = label, now
    await audit(ctx, "job_source.synced", "job_source", src.id, {k: v for k, v in summary.items() if k != "at"})
    await ctx.db.flush()
    return {"source": source_view(src), **summary, "jobs": [i for i in imported["items"] if i.get("job_id")][:200]}


async def sync_due(ctx: Ctx, now: datetime | None = None) -> dict[str, int]:
    """Scheduler tick: refresh every enabled source that has not been read within the discovery interval."""
    now = now or utcnow()
    out = {"synced": 0, "failed": 0}
    if feed_mode() == "disabled":
        return out
    ids = (await ctx.db.execute(select(m.JobSource.id).where(
        m.JobSource.tenant_id == ctx.tenant_id, m.JobSource.user_id == ctx.user_id, m.JobSource.enabled.is_(True),
        or_(m.JobSource.last_sync_at.is_(None), m.JobSource.last_sync_at <= now - SYNC_EVERY),
        # a failing source is retried once an hour, not on every tick
        or_(m.JobSource.last_error_at.is_(None), m.JobSource.last_error_at <= now - timedelta(hours=1))))).scalars().all()
    for sid in ids:
        try:
            await sync_source(ctx, sid, now=now)
            await ctx.db.commit()
            out["synced"] += 1
        except (Unavailable, Conflict, PolicyBlocked, Unprocessable):
            await ctx.db.rollback()
            out["failed"] += 1
    return out
