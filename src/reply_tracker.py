"""Reply Tracker — polls Gmail for replies to outreach emails AND job applications.

Two-layer matching:

  Layer A — Outreach reply (highest priority)
    - In-Reply-To  →  jb_outreach_emails.gmail_message_id (exact)
    - References   →  any prior outreach message-id in the chain

  Layer B — Application reply (ATS notifications / recruiter mail)
    - From-domain matches the company of a recent job application
      (look-back window: --application-days, default 60)
    - Subject heuristics ("application", "interview", "thank you for applying",
      role title) tighten the match
    - Stored in jb_application_replies, denormalised back to
      jb_application_attempts.latest_reply_classification

Every matched reply is classified by Gemini into one of:
  rejection | interview | positive | neutral | auto_reply | out_of_office | unknown

This drives:
  - Auto-stop on follow-ups (rejection / auto_reply detected → skip)
  - Dashboard surfacing of interview invites
  - Per-application outcome analytics

CLI:
  --once                       single scan, then exit
  --watch                      loop forever (--interval-seconds, default 14400)
  --window-days N              Gmail look-back for messages (default 30)
  --application-days N         look-back for applications to match against (default 60)
  --skip-classify              just match — don't burn LLM tokens
  --rescan-classified          re-run classification on already-matched replies
"""

import argparse
import base64
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import db

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

CREDENTIALS_PATH = Path(os.getenv(
    "GMAIL_OAUTH_CREDENTIALS",
    str(Path(__file__).resolve().parent.parent / ".secrets" / "credentials.json"),
))
TOKEN_PATH = Path(os.getenv(
    "GMAIL_OAUTH_TOKEN",
    str(Path(__file__).resolve().parent.parent / ".secrets" / "token.json"),
))

# Domains we never treat as "real" replies (auto-mailers / list servers)
AUTO_DOMAIN_HINTS = (
    "no-reply", "noreply", "donotreply", "mailer-daemon", "postmaster",
    "notifications@", "notification@", "bounce", "mailer@",
)

CLASS_LABELS = (
    "rejection", "interview", "positive", "neutral",
    "auto_reply", "out_of_office", "unknown",
)


# ─────────────────────────────────────────────────────────────────────
# Gmail API client
# ─────────────────────────────────────────────────────────────────────

def _build_gmail_service():
    """Build authenticated Gmail API client. Triggers OAuth flow on first run."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None

    if TOKEN_PATH.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            logger.info("Refreshing Gmail OAuth token...")
            creds.refresh(Request())
        else:
            if not CREDENTIALS_PATH.exists():
                raise FileNotFoundError(
                    f"Gmail OAuth credentials not found at {CREDENTIALS_PATH}.\n"
                    "Setup:\n"
                    "  1. https://console.cloud.google.com/ → create project\n"
                    "  2. Enable Gmail API → Credentials → OAuth client ID (Desktop)\n"
                    "  3. Download JSON → save to that path (or set GMAIL_OAUTH_CREDENTIALS env var)\n"
                    "  4. Run this script — a browser window will open for one-time consent"
                )
            logger.info("Starting OAuth flow — your browser will open...")
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_PATH), SCOPES)
            creds = flow.run_local_server(port=0)

        TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
        logger.info(f"Token saved to {TOKEN_PATH}")

    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# ─────────────────────────────────────────────────────────────────────
# DB helpers
# ─────────────────────────────────────────────────────────────────────

def _load_outstanding_outreach() -> dict[str, dict]:
    """All email outreach rows still awaiting a reply (keyed by gmail_message_id)."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, job_id, company_name, recipient_name, recipient_email,
                          gmail_message_id, gmail_thread_id, sent_at, outreach_status
                   FROM jb_outreach_emails
                   WHERE channel = 'email'
                     AND gmail_message_id IS NOT NULL
                     AND reply_received = FALSE
                     AND outreach_status IN ('sent', 'followed_up')"""
            )
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()
    return {row["gmail_message_id"]: row for row in rows if row.get("gmail_message_id")}


def _load_recent_applications(window_days: int) -> list[dict]:
    """Job applications submitted in the last N days — used for ATS reply matching."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT a.id            AS application_id,
                          a.job_id,
                          a.company_name,
                          a.job_title,
                          a.started_at,
                          a.latest_reply_classification,
                          j.company_linkedin_url
                   FROM jb_application_attempts a
                   LEFT JOIN jb_scraped_jobs j ON j.id = a.job_id
                   WHERE a.started_at >= NOW() - (%s || ' days')::INTERVAL
                     AND a.status IN ('submitted', 'review_ready')
                   ORDER BY a.started_at DESC""",
                (str(window_days),),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _already_recorded_application_reply(gmail_message_id: str) -> bool:
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM jb_application_replies WHERE gmail_message_id = %s",
                (gmail_message_id,),
            )
            return cur.fetchone() is not None
    finally:
        conn.close()


def _mark_outreach_reply(
    outreach_id: int,
    thread_id: str,
    reply_from: str,
    subject: str,
    snippet: str,
    body: str,
    received_at: datetime,
    classification: Optional[str],
    classifier_reason: Optional[str],
):
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE jb_outreach_emails
                       SET reply_received        = TRUE,
                           reply_received_at     = %s,
                           reply_snippet         = %s,
                           reply_from            = %s,
                           reply_subject         = %s,
                           reply_full_body       = %s,
                           reply_classification  = %s,
                           reply_classifier_reason = %s,
                           reply_classified_at   = CASE WHEN %s IS NOT NULL
                                                        THEN NOW() ELSE NULL END,
                           gmail_thread_id       = COALESCE(gmail_thread_id, %s),
                           outreach_status       = 'replied'
                       WHERE id = %s""",
                    (received_at, snippet[:500], reply_from[:200],
                     (subject or "")[:300], (body or "")[:8000],
                     classification, (classifier_reason or "")[:500],
                     classification, thread_id, outreach_id),
                )
    finally:
        conn.close()


def _record_application_reply(
    application_id: Optional[int],
    job_id: Optional[int],
    outreach_id: Optional[int],
    company_name: str,
    job_title: Optional[str],
    gmail_message_id: str,
    gmail_thread_id: str,
    from_addr: str,
    subject: str,
    snippet: str,
    body: str,
    received_at: datetime,
    classification: Optional[str],
    classifier_reason: Optional[str],
    match_method: str,
    match_confidence: float,
):
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO jb_application_replies
                           (application_id, job_id, outreach_id,
                            company_name, job_title,
                            gmail_message_id, gmail_thread_id,
                            from_addr, subject, snippet, body, received_at,
                            classification, classifier_reason, classified_at,
                            match_method, match_confidence)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                               CASE WHEN %s IS NOT NULL THEN NOW() ELSE NULL END,
                               %s,%s)
                       ON CONFLICT (gmail_message_id) DO UPDATE SET
                           classification    = COALESCE(EXCLUDED.classification,
                                                        jb_application_replies.classification),
                           classifier_reason = COALESCE(EXCLUDED.classifier_reason,
                                                        jb_application_replies.classifier_reason),
                           classified_at     = CASE WHEN EXCLUDED.classification IS NOT NULL
                                                    THEN NOW()
                                                    ELSE jb_application_replies.classified_at
                                                END""",
                    (application_id, job_id, outreach_id,
                     company_name[:200] if company_name else None,
                     (job_title or "")[:200] if job_title else None,
                     gmail_message_id, gmail_thread_id,
                     (from_addr or "")[:200], (subject or "")[:300],
                     (snippet or "")[:500], (body or "")[:8000],
                     received_at, classification, (classifier_reason or "")[:500],
                     classification, match_method, match_confidence),
                )
                # Roll up to the application
                if application_id and classification:
                    cur.execute(
                        """UPDATE jb_application_attempts
                           SET latest_reply_classification = %s,
                               latest_reply_at             = %s,
                               reply_count                 = reply_count + 1
                           WHERE id = %s""",
                        (classification, received_at, application_id),
                    )
    finally:
        conn.close()


def _log_run(
    started_at: datetime,
    completed_at: Optional[datetime],
    threads_scanned: int,
    replies_matched: int,
    new_replies: int,
    errors: list,
) -> int:
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO jb_reply_tracker_runs
                           (started_at, completed_at, threads_scanned,
                            replies_matched, new_replies, errors)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       RETURNING id""",
                    (started_at, completed_at, threads_scanned,
                     replies_matched, new_replies, json.dumps(errors)),
                )
                return cur.fetchone()[0]
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────
# Gmail parsing
# ─────────────────────────────────────────────────────────────────────

def _extract_headers(msg: dict) -> dict[str, str]:
    headers = (msg.get("payload") or {}).get("headers") or []
    return {h["name"].lower(): h["value"] for h in headers if "name" in h and "value" in h}


def _parse_internal_date(internal_date_ms: str) -> datetime:
    try:
        ts = int(internal_date_ms) / 1000
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    except (ValueError, TypeError):
        return datetime.now(timezone.utc)


def _walk_parts(part: dict):
    yield part
    for sub in (part.get("parts") or []):
        yield from _walk_parts(sub)


def _extract_body(msg: dict) -> str:
    """Best-effort plain-text body extraction from a Gmail full-format message."""
    payload = msg.get("payload") or {}
    best_text = ""
    best_html = ""
    for part in _walk_parts(payload):
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if not data:
            continue
        try:
            decoded = base64.urlsafe_b64decode(data + "===").decode("utf-8", errors="replace")
        except Exception:
            continue
        if mime == "text/plain" and not best_text:
            best_text = decoded
        elif mime == "text/html" and not best_html:
            best_html = decoded
    text = best_text or best_html
    if not text:
        return msg.get("snippet", "") or ""
    # Strip simple HTML tags if we fell back to HTML
    if "<" in text and ">" in text and not best_text:
        text = re.sub(r"<style[^>]*>.*?</style>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text)
    # Cap to a reasonable size so we don't blow LLM context
    return text.strip()[:8000]


def _extract_from_email(from_header: str) -> str:
    """`Alice <a@b.com>` -> `a@b.com`."""
    if not from_header:
        return ""
    m = re.search(r"<([^>]+)>", from_header)
    addr = (m.group(1) if m else from_header).strip()
    return addr.lower()


def _domain_of(email_addr: str) -> str:
    if not email_addr or "@" not in email_addr:
        return ""
    return email_addr.rsplit("@", 1)[-1].lower().strip()


def _is_auto_mailer(from_header: str) -> bool:
    low = (from_header or "").lower()
    return any(h in low for h in AUTO_DOMAIN_HINTS)


# ─────────────────────────────────────────────────────────────────────
# Application matching heuristics
# ─────────────────────────────────────────────────────────────────────

# Words that must NOT match a company — generic ATS / mail providers
GENERIC_TOKENS = {
    "gmail", "yahoo", "outlook", "hotmail", "icloud", "proton", "protonmail",
    "live", "aol", "mail", "msn", "googlemail", "fastmail", "zoho",
    # ATS systems (we still want to match these via subject + company in body)
    "greenhouse", "lever", "workday", "myworkday", "ashby", "ashbyhq",
    "smartrecruiters", "jobvite", "workable", "icims", "successfactors",
    "taleo", "bamboohr", "rippling", "hire", "joinhire", "linkedin",
}


def _company_tokens(company: str) -> list[str]:
    """Tokenise a company name into matchable lowercase chunks."""
    if not company:
        return []
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", company.lower())
    cleaned = re.sub(r"\b(the|inc|ltd|llc|gmbh|ag|sa|co|corp|corporation|group|labs|ai|technologies|tech)\b",
                     " ", cleaned)
    parts = [p for p in cleaned.split() if len(p) >= 3]
    return parts


def _match_application_by_from_or_subject(
    from_email: str,
    subject: str,
    body: str,
    applications: list[dict],
) -> Optional[tuple[dict, str, float]]:
    """Return (application_row, method, confidence) or None.

    Strategy (high → low confidence):
      1. From-domain SLD matches a company token  (0.9)
      2. Subject contains company token + role keyword  (0.7)
      3. Body contains company token + 'application' near top  (0.55)
    """
    if not applications:
        return None

    from_domain = _domain_of(from_email)
    sld = from_domain.split(".")[0] if from_domain else ""

    subj_low = (subject or "").lower()
    body_head = (body or "")[:1500].lower()

    best: Optional[tuple[dict, str, float]] = None

    for app in applications:
        tokens = _company_tokens(app.get("company_name", "") or "")
        if not tokens:
            continue
        primary = tokens[0]

        # 1. Domain match (skip generic mail providers)
        if sld and primary and sld == primary and sld not in GENERIC_TOKENS:
            return (app, "from_domain", 0.9)
        if from_domain and primary in from_domain and primary not in GENERIC_TOKENS and len(primary) >= 4:
            best = (app, "from_domain", 0.8)
            continue

        # 2. Subject keyword + company
        if primary in subj_low and any(
            kw in subj_low for kw in
            ("application", "interview", "your role", "your interest", "thank you", "next step",
             "schedule", "screening", "regret", "unfortunately", "moving forward")
        ):
            if not best or best[2] < 0.7:
                best = (app, "subject_company", 0.7)
            continue

        # 3. Body mentions company + role
        if primary in body_head and "application" in body_head:
            if not best or best[2] < 0.55:
                best = (app, "subject_company", 0.55)

    return best


# ─────────────────────────────────────────────────────────────────────
# Classification (Gemini)
# ─────────────────────────────────────────────────────────────────────

_CLASSIFY_PROMPT = """You classify a single email reply received in response to a
job application OR a cold outreach.

Pick EXACTLY ONE label:
  - rejection      : explicit "we won't be moving forward", "decided not to proceed",
                     "other candidates", "unfortunately", "regret to inform"
  - interview      : invite to interview / phone screen / chat / coding test / meet
  - positive       : positive engagement that isn't yet an interview (e.g. "interesting,
                     send me your portfolio", "let's keep in touch", "we'll be in touch")
  - neutral        : confirmation receipt only, no decision either way
  - auto_reply     : automated acknowledgement ("we received your application")
  - out_of_office  : OOO autoresponder
  - unknown        : truly cannot tell

Reply with JSON ONLY, exactly:
{{"classification": "<label>", "reason": "<one short clause, ≤140 chars>"}}

EMAIL —
Subject: {subject}
From:    {from_addr}
Body:
{body}
"""


def _classify_reply(subject: str, from_addr: str, body: str) -> dict:
    """Return {'classification': <label>, 'reason': <str>}. Heuristic fallback if LLM disabled."""
    # Cheap heuristics first (so we can avoid LLM for obvious auto-mailers / OOO)
    sub_low = (subject or "").lower()
    body_low = (body or "").lower()
    snippet = body_low[:1500]

    if _is_auto_mailer(from_addr) and any(
        k in snippet for k in ("we received", "thank you for applying", "thanks for applying", "your application")
    ):
        return {"classification": "auto_reply",
                "reason": "auto-mailer + receipt phrasing"}

    if any(k in sub_low for k in ("out of office", "ooo", "automatic reply", "auto-reply")) or \
       "i am currently out of the office" in snippet:
        return {"classification": "out_of_office", "reason": "OOO subject/body"}

    # Try Gemini
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        # Best-effort heuristic
        return _heuristic_classify(subject, body)

    try:
        import google.genai as genai
        client = genai.Client(api_key=api_key)
        prompt = _CLASSIFY_PROMPT.format(
            subject=(subject or "")[:300],
            from_addr=(from_addr or "")[:200],
            body=(body or "")[:4000],
        )
        # Use cheap model — classification is short-output
        model_name = os.getenv("REPLY_TRACKER_MODEL", "gemini-2.5-flash-lite")
        from .token_tracker import track_call
        resp = track_call(
            task="reply_tracker.classify", model=model_name,
            request_summary=prompt[:160],
            call=lambda: client.models.generate_content(model=model_name, contents=prompt),
        )
        text = (resp.text or "").strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        out = json.loads(text)
        label = (out.get("classification") or "unknown").lower().strip()
        if label not in CLASS_LABELS:
            label = "unknown"
        return {"classification": label,
                "reason": (out.get("reason") or "")[:300]}
    except Exception as e:
        logger.warning(f"Gemini classify failed → heuristic fallback: {e}")
        return _heuristic_classify(subject, body)


def _heuristic_classify(subject: str, body: str) -> dict:
    text = f"{subject}\n{body}".lower()
    if any(k in text for k in (
        "we regret", "unfortunately", "not moving forward", "decided not to proceed",
        "other candidates", "won't be moving forward", "we will not be",
        "after careful consideration", "not be progressing",
    )):
        return {"classification": "rejection", "reason": "rejection keyword"}
    if any(k in text for k in (
        "schedule an interview", "schedule a call", "phone screen", "phone screening",
        "next step", "next steps", "would love to chat", "invite you to interview",
        "set up a time", "book a slot", "calendly",
    )):
        return {"classification": "interview", "reason": "interview keyword"}
    if any(k in text for k in (
        "thanks for applying", "thank you for applying", "we received your application",
        "your application has been received", "application received",
    )):
        return {"classification": "auto_reply", "reason": "receipt keyword"}
    return {"classification": "unknown", "reason": "no keyword hit"}


# ─────────────────────────────────────────────────────────────────────
# Main scan
# ─────────────────────────────────────────────────────────────────────

def _scan_once(
    service,
    window_days: int = 30,
    application_days: int = 60,
    classify: bool = True,
) -> dict:
    started_at = datetime.now(timezone.utc)
    errors: list[str] = []

    outstanding = _load_outstanding_outreach()
    applications = _load_recent_applications(application_days)

    logger.info(
        f"Tracking {len(outstanding)} outreach + {len(applications)} applications"
    )

    if not outstanding and not applications:
        logger.info("Nothing to track. Skipping Gmail scan.")
        run_id = _log_run(started_at, datetime.now(timezone.utc), 0, 0, 0, errors)
        return {"new_replies": 0, "scanned": 0, "matched": 0, "run_id": run_id,
                "by_class": {}, "errors": errors}

    query = f"in:inbox newer_than:{window_days}d"
    threads_scanned = 0
    replies_matched = 0
    new_replies = 0
    by_class: dict[str, int] = {}

    try:
        page_token = None
        message_ids: list[str] = []
        while True:
            req = service.users().messages().list(
                userId="me", q=query, maxResults=500, pageToken=page_token,
            ).execute()
            for m in req.get("messages", []) or []:
                message_ids.append(m["id"])
            page_token = req.get("nextPageToken")
            if not page_token:
                break

        logger.info(f"Found {len(message_ids)} inbox messages in {window_days}-day window")

        for msg_id in message_ids:
            threads_scanned += 1
            try:
                msg = service.users().messages().get(
                    userId="me", id=msg_id, format="full",
                ).execute()
            except Exception as e:
                errors.append(f"fetch {msg_id}: {e}")
                continue

            headers = _extract_headers(msg)
            in_reply_to = headers.get("in-reply-to", "").strip()
            references = headers.get("references", "").strip()
            from_header = headers.get("from", "")
            from_email = _extract_from_email(from_header)
            subject = headers.get("subject", "")
            thread_id = msg.get("threadId", "")
            received = _parse_internal_date(msg.get("internalDate", "0"))
            snippet = msg.get("snippet", "")
            body = _extract_body(msg)

            # ─── Layer A: outreach reply via Message-Id threading ───
            matched_outreach = None
            if in_reply_to and in_reply_to in outstanding:
                matched_outreach = outstanding[in_reply_to]
            elif references:
                for ref in references.split():
                    ref = ref.strip()
                    if ref in outstanding:
                        matched_outreach = outstanding[ref]
                        break

            if matched_outreach:
                replies_matched += 1
                cls = (_classify_reply(subject, from_header, body)
                       if classify else {"classification": None, "reason": None})
                try:
                    _mark_outreach_reply(
                        outreach_id=matched_outreach["id"],
                        thread_id=thread_id,
                        reply_from=from_header,
                        subject=subject,
                        snippet=snippet,
                        body=body,
                        received_at=received,
                        classification=cls["classification"],
                        classifier_reason=cls["reason"],
                    )
                    # Also record in application_replies if we can tie to a job_id
                    if matched_outreach.get("job_id"):
                        _record_application_reply(
                            application_id=None,
                            job_id=matched_outreach["job_id"],
                            outreach_id=matched_outreach["id"],
                            company_name=matched_outreach.get("company_name", "") or "",
                            job_title=None,
                            gmail_message_id=msg_id,
                            gmail_thread_id=thread_id,
                            from_addr=from_header,
                            subject=subject,
                            snippet=snippet,
                            body=body,
                            received_at=received,
                            classification=cls["classification"],
                            classifier_reason=cls["reason"],
                            match_method="in_reply_to" if in_reply_to in outstanding else "references",
                            match_confidence=1.0,
                        )
                    new_replies += 1
                    label = cls["classification"] or "unclassified"
                    by_class[label] = by_class.get(label, 0) + 1
                    logger.info(
                        f"  📬 OUTREACH reply [{label}] "
                        f"from {from_email} → outreach #{matched_outreach['id']} "
                        f"({matched_outreach['company_name']} / {matched_outreach['recipient_name']})"
                    )
                    outstanding.pop(matched_outreach.get("gmail_message_id"), None)
                except Exception as e:
                    errors.append(f"outreach update id={matched_outreach['id']}: {e}")
                continue

            # ─── Layer B: application reply (ATS / recruiter) ───
            if _already_recorded_application_reply(msg_id):
                continue

            match = _match_application_by_from_or_subject(
                from_email=from_email,
                subject=subject,
                body=body,
                applications=applications,
            )
            if not match:
                continue
            app, method, confidence = match
            replies_matched += 1

            cls = (_classify_reply(subject, from_header, body)
                   if classify else {"classification": None, "reason": None})
            try:
                _record_application_reply(
                    application_id=app.get("application_id"),
                    job_id=app.get("job_id"),
                    outreach_id=None,
                    company_name=app.get("company_name", "") or "",
                    job_title=app.get("job_title"),
                    gmail_message_id=msg_id,
                    gmail_thread_id=thread_id,
                    from_addr=from_header,
                    subject=subject,
                    snippet=snippet,
                    body=body,
                    received_at=received,
                    classification=cls["classification"],
                    classifier_reason=cls["reason"],
                    match_method=method,
                    match_confidence=confidence,
                )
                new_replies += 1
                label = cls["classification"] or "unclassified"
                by_class[label] = by_class.get(label, 0) + 1
                logger.info(
                    f"  📨 APPLICATION reply [{label}] via {method} ({confidence:.0%}) "
                    f"from {from_email} → app #{app.get('application_id')} "
                    f"({app.get('company_name')} / {app.get('job_title')})"
                )
            except Exception as e:
                errors.append(f"application reply id={app.get('application_id')}: {e}")

    except Exception as e:
        errors.append(f"scan: {e}")
        logger.exception("Scan failed")

    completed_at = datetime.now(timezone.utc)
    run_id = _log_run(
        started_at, completed_at, threads_scanned, replies_matched, new_replies, errors,
    )

    logger.info(
        f"Scan complete: {threads_scanned} scanned | {replies_matched} matched | "
        f"{new_replies} new replies | by_class={by_class} | errors={len(errors)} | run_id={run_id}"
    )
    return {
        "new_replies": new_replies,
        "scanned": threads_scanned,
        "matched": replies_matched,
        "by_class": by_class,
        "run_id": run_id,
        "errors": errors,
    }


# ─────────────────────────────────────────────────────────────────────
# Rescan helper — re-classify already-stored replies without LLM-touching Gmail
# ─────────────────────────────────────────────────────────────────────

def rescan_classifications() -> dict:
    """Walk stored outreach + application replies, fill in any missing classifications.
    Useful after enabling classification on a previously unclassified history.
    """
    updated = 0
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, reply_subject, reply_from, reply_full_body
                   FROM jb_outreach_emails
                   WHERE reply_received = TRUE
                     AND reply_classification IS NULL
                     AND reply_full_body IS NOT NULL"""
            )
            outreach_rows = cur.fetchall()
            cur.execute(
                """SELECT id, subject, from_addr, body
                   FROM jb_application_replies
                   WHERE classification IS NULL AND body IS NOT NULL"""
            )
            app_rows = cur.fetchall()
    finally:
        conn.close()

    logger.info(f"Rescanning: {len(outreach_rows)} outreach + {len(app_rows)} application replies")
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                for r in outreach_rows:
                    rid, subj, frm, body = r
                    cls = _classify_reply(subj or "", frm or "", body or "")
                    cur.execute(
                        """UPDATE jb_outreach_emails
                           SET reply_classification     = %s,
                               reply_classifier_reason  = %s,
                               reply_classified_at      = NOW()
                           WHERE id = %s""",
                        (cls["classification"], (cls["reason"] or "")[:500], rid),
                    )
                    updated += 1

                for r in app_rows:
                    rid, subj, frm, body = r
                    cls = _classify_reply(subj or "", frm or "", body or "")
                    cur.execute(
                        """UPDATE jb_application_replies
                           SET classification    = %s,
                               classifier_reason = %s,
                               classified_at     = NOW()
                           WHERE id = %s""",
                        (cls["classification"], (cls["reason"] or "")[:500], rid),
                    )
                    updated += 1
    finally:
        conn.close()
    logger.info(f"Rescan complete: {updated} rows updated")
    return {"updated": updated}


# ─────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────

def main():
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Gmail reply tracker for outreach + applications")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Scan once and exit")
    mode.add_argument("--watch", action="store_true", help="Loop forever, scanning at interval")
    mode.add_argument("--rescan-classified", action="store_true",
                      help="Re-classify already-matched replies (no Gmail call)")

    parser.add_argument("--interval-seconds", type=int, default=14400,
                        help="Seconds between scans in --watch mode (default: 14400 = 4 hours)")
    parser.add_argument("--window-days", type=int, default=30,
                        help="Only scan Gmail messages newer than N days (default: 30)")
    parser.add_argument("--application-days", type=int, default=60,
                        help="Only match against applications submitted in the last N days (default: 60)")
    parser.add_argument("--skip-classify", action="store_true",
                        help="Match replies but skip Gemini classification (saves tokens)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    print("🔧 Running migrations...")
    db.run_migrations()

    if args.rescan_classified:
        stats = rescan_classifications()
        print(json.dumps(stats, indent=2, default=str))
        sys.exit(0)

    print("🔑 Authenticating with Gmail API...")
    service = _build_gmail_service()
    print("  ✅ Authenticated")

    classify = not args.skip_classify

    if args.once:
        stats = _scan_once(
            service,
            window_days=args.window_days,
            application_days=args.application_days,
            classify=classify,
        )
        print(json.dumps(stats, indent=2, default=str))
        sys.exit(0 if not stats.get("errors") else 1)

    print(f"⏰ Watch mode — scanning every {args.interval_seconds}s "
          f"({args.interval_seconds/3600:.1f}h)")
    while True:
        try:
            _scan_once(
                service,
                window_days=args.window_days,
                application_days=args.application_days,
                classify=classify,
            )
        except Exception:
            logger.exception("Scan iteration failed; will retry next cycle")
        print(f"💤 Sleeping {args.interval_seconds}s until next scan...")
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
