"""Canonical URLs and similarity-based deduplication for imported jobs."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from cp_contracts.taxonomy import find_cities, normalize_employer, normalize_title

TRACKING = re.compile(r"^(utm_|gh_src$|gh_jid$|source$|src$|ref$|refid$|trk|trackingid$|fbclid$|gclid$|mc_|lever-|"
                      r"origin$|from$|campaign|medium$|sid$|sessionid$|jobboard|icid$|cmpid$|s$)", re.I)
# query parameters that identify the job on common boards and therefore must be kept
KEEP = {"jk", "jobid", "job_id", "id", "currentjobid", "postingid", "reqid", "jid", "pid", "vjk"}
WORD = re.compile(r"[a-z0-9][a-z0-9+#.]*")
STOP = {"the", "and", "for", "with", "that", "this", "are", "you", "our", "will", "have", "from", "your", "who",
        "all", "per", "but", "not", "any", "can", "has", "was", "were", "their", "they", "them", "its", "into",
        "about", "role", "job", "work", "team", "years", "experience", "apply", "now", "we", "is", "in", "of", "to",
        "a", "an", "on", "or", "as", "at", "be", "by"}


def canonical_url(url: str | None) -> str | None:
    """Stable identity for a posting URL: lower-case host, no fragment, no tracking parameters."""
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        return None
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") and host.count(".") >= 2:
        host = host[2:]
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False)
             if k.lower() in KEEP or not TRACKING.match(k)]
    query.sort()
    path = re.sub(r"/+$", "", p.path) or "/"
    return urlunsplit(("https", host, path, urlencode(query), ""))


def original_url(url: str | None) -> str | None:
    """The posting link exactly as the source gave it, for the candidate to open. Only http(s), never an identity:
    ``canonical_url`` is what postings are compared by, and it may not be a link that still opens."""
    if not url:
        return None
    url = url.strip()
    if len(url) > 600 or not re.match(r"^https?://[^\s<>\"']+$", url, re.I):
        return None
    return url


def tokens(text: str) -> list[str]:
    return [w for w in WORD.findall(text.lower()) if w not in STOP and len(w) > 1]


def shingles(text: str, k: int = 3) -> set[str]:
    t = tokens(text)
    if len(t) < k:
        return set(t)
    return {" ".join(t[i:i + k]) for i in range(len(t) - k + 1)}


def simhash64(text: str) -> int:
    """64-bit SimHash over word 3-shingles: near-duplicate texts differ in few bits."""
    weights = [0] * 64
    feats = shingles(text) or set(tokens(text))
    for f in feats:
        h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
        for i in range(64):
            weights[i] += 1 if (h >> i) & 1 else -1
    out = 0
    for i, w in enumerate(weights):
        if w > 0:
            out |= 1 << i
    return out


def fingerprint_hex(text: str) -> str:
    return f"{simhash64(text):016x}"


def hamming(a_hex: str, b_hex: str) -> int:
    return (int(a_hex, 16) ^ int(b_hex, 16)).bit_count()


def jaccard(a: str, b: str) -> float:
    sa, sb = shingles(a), shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def dedupe_key(employer: str | None, title: str | None, location: str | None) -> str:
    """Coarse blocking key: normalised employer + normalised title + first recognised city."""
    cities = find_cities(location or "")
    basis = "|".join([normalize_employer(employer or ""), normalize_title(title or ""), cities[0] if cities else ""])
    return hashlib.sha256(basis.encode()).hexdigest()


STUB_TOKENS = 40  # fewer meaningful words than this is a headline (a job-alert entry), not a description


def is_stub(text: str) -> bool:
    """A posting known only by its headline: title, employer and place, as job-alert e-mails carry it."""
    return len(tokens(text)) < STUB_TOKENS


def is_duplicate(*, text_a: str, fp_a: str, text_b: str, fp_b: str, same_key: bool, max_hamming: int = 6,
                 min_jaccard: float = 0.72) -> tuple[bool, dict[str, float]]:
    """Two postings are the same job when their text is near-identical, or when employer/title/city
    agree and the text is substantially similar (cross-postings often add a boilerplate header/footer).

    When employer, title and city agree and one side is only a headline, there is no text to compare: the
    headline is taken to announce the same job. Without the same key a headline never matches anything."""
    dist = hamming(fp_a, fp_b)
    jac = jaccard(text_a, text_b)
    detail = {"hamming": float(dist), "jaccard": round(jac, 3)}
    if same_key and (is_stub(text_a) or is_stub(text_b)):
        return True, {**detail, "headline_only": 1.0}
    if is_stub(text_a) or is_stub(text_b):
        return False, detail
    if dist <= 3 and jac >= 0.5:
        return True, detail
    if same_key and (dist <= max_hamming or jac >= min_jaccard):
        return True, detail
    if jac >= 0.9:
        return True, detail
    return False, detail
