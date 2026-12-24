"""Keyword + vector retrieval over a user's own material.

Scope is applied in the WHERE clause before any ranking: tenant, user and (when given) application.
Embeddings are computed locally with a hashing embedder, so indexing and search need no model
provider and send nothing outside the installation. Confidential content is never indexed.
"""

from __future__ import annotations

import hashlib
import math
import re
import uuid
from typing import Any

from sqlalchemy import delete, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from .. import models as m
from ..core import Ctx

DIMS = 256
MODEL = "hash-256-v1"
_WORD = re.compile(r"[a-z0-9][a-z0-9+#./&-]*")


def embed(text_: str) -> list[float]:
    """Deterministic local embedding: signed feature hashing of unigrams and bigrams, L2-normalised."""
    toks = _WORD.findall(text_.lower())
    vec = [0.0] * DIMS
    feats = toks + [f"{a} {b}" for a, b in zip(toks, toks[1:], strict=False)]
    for f in feats:
        h = hashlib.blake2b(f.encode(), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "big") % DIMS
        vec[idx] += 1.0 if h[4] & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def chunks(text_: str, size: int = 700, overlap: int = 80) -> list[str]:
    text_ = re.sub(r"[ \t]+", " ", text_).strip()
    if not text_:
        return []
    paras = [p.strip() for p in re.split(r"\n{2,}|\n(?=[-*•\d])", text_) if p.strip()]
    out: list[str] = []
    buf = ""
    for p in paras:
        if len(buf) + len(p) + 1 <= size:
            buf = f"{buf}\n{p}".strip()
            continue
        if buf:
            out.append(buf)
        while len(p) > size:
            out.append(p[:size])
            p = p[size - overlap:]
        buf = p
    if buf:
        out.append(buf)
    return out


async def index_owner(ctx: Ctx, *, owner_type: str, owner_id: uuid.UUID, content: str, revision_key: str,
                      application_id: uuid.UUID | None = None, confidentiality: str = "internal") -> int:
    """(Re)index one piece of content. Confidential content is removed from the index instead."""
    await ctx.db.execute(delete(m.Embedding).where(m.Embedding.tenant_id == ctx.tenant_id, m.Embedding.owner_type == owner_type,
                                                   m.Embedding.owner_id == owner_id))
    if confidentiality == "confidential":
        return 0
    rows = [{"tenant_id": ctx.tenant_id, "user_id": ctx.user_id, "application_id": application_id, "owner_type": owner_type,
             "owner_id": owner_id, "chunk_no": i, "content": c, "content_hash": hashlib.sha256(c.encode()).hexdigest(),
             "revision_key": revision_key[:80], "confidentiality": confidentiality, "model": MODEL, "dims": DIMS, "embedding": embed(c)}
            for i, c in enumerate(chunks(content))]
    if rows:
        await ctx.db.execute(pg_insert(m.Embedding).values(rows).on_conflict_do_nothing())
    return len(rows)


async def purge_owner(ctx: Ctx, owner_type: str, owner_id: uuid.UUID) -> int:
    r = await ctx.db.execute(delete(m.Embedding).where(m.Embedding.tenant_id == ctx.tenant_id, m.Embedding.owner_type == owner_type,
                                                       m.Embedding.owner_id == owner_id))
    return r.rowcount or 0


async def purge_application(ctx: Ctx, application_id: uuid.UUID) -> int:
    r = await ctx.db.execute(delete(m.Embedding).where(m.Embedding.tenant_id == ctx.tenant_id, m.Embedding.user_id == ctx.user_id,
                                                       m.Embedding.application_id == application_id))
    return r.rowcount or 0


async def search(ctx: Ctx, query: str, *, application_id: uuid.UUID | None = None, owner_types: list[str] | None = None,
                 k: int = 6) -> list[dict[str, Any]]:
    """Hybrid search. Rows outside the caller's tenant, user and application are excluded before ranking."""
    q = embed(query)
    vec = "[" + ",".join(f"{v:.6f}" for v in q) + "]"
    where = ["tenant_id = :tenant", "user_id = :user", "confidentiality <> 'confidential'", "model = :model"]
    params: dict[str, Any] = {"tenant": ctx.tenant_id, "user": ctx.user_id, "model": MODEL, "vec": vec, "q": query[:500], "k": k}
    if application_id is not None:
        where.append("(application_id = :app OR application_id IS NULL)")
        params["app"] = application_id
    else:
        where.append("application_id IS NULL")
    if owner_types:
        where.append("owner_type = ANY(:types)")
        params["types"] = owner_types
    sql = text(f"""
        SELECT owner_type, owner_id, application_id, chunk_no, content, revision_key,
               1 - (embedding <=> CAST(:vec AS vector)) AS sim,
               ts_rank(tsv, plainto_tsquery('english', :q)) AS kw
        FROM embeddings WHERE {' AND '.join(where)}
        ORDER BY (0.65 * (1 - (embedding <=> CAST(:vec AS vector))) + 0.35 * LEAST(1.0, ts_rank(tsv, plainto_tsquery('english', :q)) * 4)) DESC
        LIMIT :k""")  # noqa: S608 - the WHERE fragments are fixed strings; all values are bound parameters
    rows = (await ctx.db.execute(sql, params)).mappings().all()
    return [{"owner_type": r["owner_type"], "owner_id": str(r["owner_id"]), "application_id": str(r["application_id"]) if r["application_id"] else None,
             "chunk_no": r["chunk_no"], "content": r["content"], "revision_key": r["revision_key"], "similarity": round(float(r["sim"]), 4),
             "keyword_rank": round(float(r["kw"]), 4)} for r in rows]
