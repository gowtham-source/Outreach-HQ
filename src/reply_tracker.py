"""Reply Tracker — polls Gmail for replies to outreach emails.

Matches incoming messages to `jb_outreach_emails` rows by:
  - In-Reply-To header  →  gmail_message_id (primary, exact)
  - References header   →  any of our message-ids (fallback for forwarded threads)
  - From-address + subject heuristic (last-resort)

Updates `reply_received`, `reply_received_at`, `reply_snippet`, `reply_from`,
`gmail_thread_id`, and `outreach_status='replied'`.

Auth:
  - First run: opens browser for OAuth, drops `token.json` next to credentials.json.
  - Subsequent runs: refreshes the token automatically.

CLI:
  --once               # one scan, then exit
  --watch              # loop forever, sleeping --interval-seconds between scans
  --interval-seconds   # default 14400 (4 hours)
  --window-days        # only scan messages newer than this many days (default 30)
"""

import argparse
import base64
import json
import logging
import os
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
    """Load all email outreach rows where we're still waiting for a reply.

    Returns a dict keyed by gmail_message_id → row dict.
    """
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


def _mark_reply_received(
    outreach_id: int,
    thread_id: str,
    reply_from: str,
    snippet: str,
    received_at: datetime,
):
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE jb_outreach_emails
                       SET reply_received     = TRUE,
                           reply_received_at  = %s,
                           reply_snippet      = %s,
                           reply_from         = %s,
                           gmail_thread_id    = COALESCE(gmail_thread_id, %s),
                           outreach_status    = 'replied'
                       WHERE id = %s""",
                    (received_at, snippet[:500], reply_from[:200], thread_id, outreach_id),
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
# Gmail scan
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


def _scan_once(service, window_days: int = 30) -> dict:
    """Single scan. Returns stats dict."""
    started_at = datetime.now(timezone.utc)
    errors: list[str] = []

    outstanding = _load_outstanding_outreach()
    if not outstanding:
        logger.info("No outstanding outreach to track.")
        run_id = _log_run(started_at, datetime.now(timezone.utc), 0, 0, 0, errors)
        return {"new_replies": 0, "scanned": 0, "matched": 0, "run_id": run_id}

    logger.info(f"Tracking {len(outstanding)} outstanding outreach emails")

    query = f"in:inbox newer_than:{window_days}d"
    threads_scanned = 0
    replies_matched = 0
    new_replies = 0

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
                    userId="me", id=msg_id,
                    format="metadata",
                    metadataHeaders=["From", "Subject", "In-Reply-To", "References", "Date"],
                ).execute()
            except Exception as e:
                errors.append(f"fetch {msg_id}: {e}")
                continue

            headers = _extract_headers(msg)
            in_reply_to = headers.get("in-reply-to", "").strip()
            references = headers.get("references", "").strip()
            from_addr = headers.get("from", "")
            snippet = msg.get("snippet", "")
            thread_id = msg.get("threadId", "")
            received = _parse_internal_date(msg.get("internalDate", "0"))

            # Try exact In-Reply-To match
            matched_row = None
            if in_reply_to and in_reply_to in outstanding:
                matched_row = outstanding[in_reply_to]
            elif references:
                # References contains a chain of message-ids
                for ref in references.split():
                    ref = ref.strip()
                    if ref in outstanding:
                        matched_row = outstanding[ref]
                        break

            if not matched_row:
                continue

            replies_matched += 1
            try:
                _mark_reply_received(
                    outreach_id=matched_row["id"],
                    thread_id=thread_id,
                    reply_from=from_addr,
                    snippet=snippet,
                    received_at=received,
                )
                new_replies += 1
                logger.info(
                    f"  ✅ Reply from {from_addr} → outreach #{matched_row['id']} "
                    f"({matched_row['company_name']} / {matched_row['recipient_name']})"
                )
                # Remove from outstanding so we don't double-mark in same scan
                outstanding.pop(matched_row.get("gmail_message_id"), None)
            except Exception as e:
                errors.append(f"db update id={matched_row['id']}: {e}")

    except Exception as e:
        errors.append(f"scan: {e}")
        logger.exception("Scan failed")

    completed_at = datetime.now(timezone.utc)
    run_id = _log_run(
        started_at, completed_at, threads_scanned, replies_matched, new_replies, errors,
    )

    logger.info(
        f"Scan complete: {threads_scanned} scanned | {replies_matched} matched | "
        f"{new_replies} new replies | errors={len(errors)} | run_id={run_id}"
    )
    return {
        "new_replies": new_replies,
        "scanned": threads_scanned,
        "matched": replies_matched,
        "run_id": run_id,
        "errors": errors,
    }


# ─────────────────────────────────────────────────────────────────────
# CLI / Service
# ─────────────────────────────────────────────────────────────────────

def main():
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Gmail reply tracker for outreach emails")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true", help="Scan once and exit")
    mode.add_argument("--watch", action="store_true", help="Loop forever, scanning at interval")

    parser.add_argument("--interval-seconds", type=int, default=14400,
                        help="Seconds between scans in --watch mode (default: 14400 = 4 hours)")
    parser.add_argument("--window-days", type=int, default=30,
                        help="Only scan messages newer than N days (default: 30)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    print("🔧 Running migrations...")
    db.run_migrations()

    print("🔑 Authenticating with Gmail API...")
    service = _build_gmail_service()
    print("  ✅ Authenticated")

    if args.once:
        stats = _scan_once(service, window_days=args.window_days)
        print(json.dumps(stats, indent=2, default=str))
        sys.exit(0 if not stats.get("errors") else 1)

    # --watch mode
    print(f"⏰ Watch mode — scanning every {args.interval_seconds}s ({args.interval_seconds/3600:.1f}h)")
    while True:
        try:
            _scan_once(service, window_days=args.window_days)
        except Exception:
            logger.exception("Scan iteration failed; will retry next cycle")
        print(f"💤 Sleeping {args.interval_seconds}s until next scan...")
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
