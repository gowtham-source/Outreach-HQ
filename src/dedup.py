"""Deduplication — never touch the same job/person twice.

Rules:
  • Two scraped jobs are duplicates if they share (company_name, normalized
    title) OR a normalized apply_url. We pick the most-recent record and
    mark the rest as duplicates so the service skips them.
  • A person is "already contacted" if their email, linkedin_url, or
    (name + company_name) appears in jb_recipient_index.
  • An outreach is recorded in jb_recipient_index the moment it succeeds.
  • A job is "already processed" once it has resume_status != 'pending'.
"""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Optional

from . import db

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
# Fingerprint computation
# ─────────────────────────────────────────────────────────────────────

_URL_NORMALIZE_RE = re.compile(r"[?#].*$")
_NON_ALNUM_RE     = re.compile(r"[^a-z0-9]+")


def _norm(s: Optional[str]) -> str:
    return (s or "").strip().lower()


def _norm_title(t: str) -> str:
    """Strip seniority qualifiers and punctuation."""
    t = _norm(t)
    t = re.sub(r"\(.*?\)", "", t)
    t = re.sub(r"\b(senior|sr\.?|lead|principal|staff|junior|jr\.?|associate|"
               r"intern|m/f/d|f/m/d|remote|onsite|hybrid)\b", "", t)
    t = _NON_ALNUM_RE.sub(" ", t).strip()
    return t


def _norm_url(u: str) -> str:
    u = _norm(u)
    u = _URL_NORMALIZE_RE.sub("", u)        # strip query + fragment
    u = u.rstrip("/")
    return u


def job_fingerprint(job: dict) -> str:
    """Stable hash for a scraped job. Prefer normalized apply_url, fall back
    to (company, title). Always returns <= 72 chars so VARCHAR(200) is safe."""
    apply_url = _norm_url(job.get("apply_url") or job.get("job_url") or "")
    if apply_url:
        h = hashlib.sha256(apply_url.encode()).hexdigest()[:48]
        return f"url::{h}"
    company = _norm(job.get("company_name") or job.get("company") or "")
    title   = _norm_title(job.get("title") or "")
    raw = f"{company}::{title}"
    h = hashlib.sha256(raw.encode()).hexdigest()[:48]
    return f"ct::{h}"


def recipient_fingerprint(
    *,
    email: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    name: Optional[str] = None,
    company: Optional[str] = None,
) -> str:
    """Stable fingerprint for a person. Email > LinkedIn > name+company."""
    e = _norm(email)
    if e and "@" in e:
        return f"email::{e}"
    li = _norm_url(linkedin_url or "")
    if li:
        return f"li::{li}"
    n = _NON_ALNUM_RE.sub("", _norm(name)) if name else ""
    c = _NON_ALNUM_RE.sub("", _norm(company)) if company else ""
    if n and c:
        return f"nc::{n}::{c}"
    return f"unk::{hashlib.sha1((n + c).encode()).hexdigest()[:12]}"


# ─────────────────────────────────────────────────────────────────────
# Job-level dedup
# ─────────────────────────────────────────────────────────────────────

def is_job_already_processed(job_id: int) -> bool:
    """A job is considered 'already processed' once it has a resume generated
    (ready or failed_repair) OR has reached any non-pending apply state."""
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT resume_status, apply_status
                  FROM jb_scraped_jobs
                 WHERE id = %s
                """,
                (job_id,),
            )
            row = cur.fetchone()
            if not row:
                return False
            resume_status, apply_status = row
            if resume_status and resume_status not in ("pending", "failed"):
                return True
            if apply_status and apply_status not in ("pending", "queued"):
                return True
            return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def attach_job_fingerprint(job_id: int, fingerprint: str) -> None:
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE jb_scraped_jobs SET dedup_fingerprint = %s WHERE id = %s",
                    (fingerprint, job_id),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def find_existing_job_by_fingerprint(fp: str) -> Optional[int]:
    """Return the id of the FIRST job matching this fingerprint, or None."""
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id FROM jb_scraped_jobs
                 WHERE dedup_fingerprint = %s
                 ORDER BY id ASC LIMIT 1
                """,
                (fp,),
            )
            row = cur.fetchone()
            return row[0] if row else None
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────
# Recipient-level dedup
# ─────────────────────────────────────────────────────────────────────

def is_recipient_already_contacted(
    *,
    email: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    name: Optional[str] = None,
    company: Optional[str] = None,
    channel: Optional[str] = None,
) -> bool:
    """True if we have a row in jb_recipient_index matching this person.

    If `channel` is given, only counts as contacted if that channel is in the
    `channels` array (so an unsent linkedin DM doesn't block a fresh email)."""
    fp = recipient_fingerprint(
        email=email, linkedin_url=linkedin_url, name=name, company=company,
    )
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT channels FROM jb_recipient_index WHERE fingerprint = %s",
                (fp,),
            )
            row = cur.fetchone()
            if not row:
                return False
            if not channel:
                return True
            channels = row[0] or []
            return channel in channels
    finally:
        try:
            conn.close()
        except Exception:
            pass


def record_recipient_contact(
    *,
    channel: str,                    # 'email' | 'linkedin'
    email: Optional[str] = None,
    linkedin_url: Optional[str] = None,
    name: Optional[str] = None,
    company: Optional[str] = None,
    notes: Optional[str] = None,
) -> str:
    """Upsert into jb_recipient_index. Returns the fingerprint used."""
    fp = recipient_fingerprint(
        email=email, linkedin_url=linkedin_url, name=name, company=company,
    )
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jb_recipient_index (
                        fingerprint, email, linkedin_url, person_name, company_name,
                        channels, contact_count, notes
                    ) VALUES (%s, %s, %s, %s, %s, ARRAY[%s]::TEXT[], 1, %s)
                    ON CONFLICT (fingerprint) DO UPDATE
                       SET last_contacted_at = NOW(),
                           contact_count     = jb_recipient_index.contact_count + 1,
                           channels          = (
                               SELECT ARRAY(SELECT DISTINCT unnest(
                                   jb_recipient_index.channels || EXCLUDED.channels
                               ))
                           ),
                           email             = COALESCE(jb_recipient_index.email,        EXCLUDED.email),
                           linkedin_url      = COALESCE(jb_recipient_index.linkedin_url, EXCLUDED.linkedin_url),
                           person_name       = COALESCE(jb_recipient_index.person_name,  EXCLUDED.person_name),
                           company_name      = COALESCE(jb_recipient_index.company_name, EXCLUDED.company_name),
                           notes             = COALESCE(EXCLUDED.notes, jb_recipient_index.notes)
                    """,
                    (fp, email, linkedin_url, name, company, channel, notes),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return fp


def deduplicate_scraped_jobs() -> int:
    """Scan all scraped jobs, compute fingerprints, and mark duplicates as
    hidden. Returns the number of duplicates marked.

    The 'canonical' job is the lowest-id row for each fingerprint; others
    are hidden so the service skips them."""
    marked = 0
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                # First pass — compute & write fingerprints for any rows missing them.
                cur.execute(
                    """SELECT id, title, company_name, apply_url, job_url
                         FROM jb_scraped_jobs
                        WHERE dedup_fingerprint IS NULL"""
                )
                rows = cur.fetchall()
                for r in rows:
                    fp = job_fingerprint({
                        "title":        r[1],
                        "company_name": r[2],
                        "apply_url":    r[3],
                        "job_url":      r[4],
                    })
                    cur.execute(
                        "UPDATE jb_scraped_jobs SET dedup_fingerprint = %s WHERE id = %s",
                        (fp, r[0]),
                    )

                # Second pass — flag duplicates as hidden.
                cur.execute(
                    """
                    WITH ranked AS (
                        SELECT id,
                               dedup_fingerprint,
                               ROW_NUMBER() OVER (
                                 PARTITION BY dedup_fingerprint
                                 ORDER BY id ASC
                               ) AS rn
                          FROM jb_scraped_jobs
                         WHERE dedup_fingerprint IS NOT NULL
                    )
                    UPDATE jb_scraped_jobs j
                       SET hidden = TRUE
                      FROM ranked r
                     WHERE j.id = r.id
                       AND r.rn > 1
                       AND COALESCE(j.hidden, FALSE) = FALSE
                    """
                )
                marked = cur.rowcount or 0
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return marked
