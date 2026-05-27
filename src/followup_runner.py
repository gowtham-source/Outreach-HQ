"""Follow-up Runner — sends Day-5 follow-ups and ghosts Day-12 silence.

Sequence per outreach email:
  Day 0   → first message (handled by outreach.py)
  Day 5   → one follow-up (this script, --send-followups)
  Day 12  → if still no reply → mark ghosted (this script, --mark-ghosted)

Never a third message. Two is the limit before it becomes noise.

CLI:
  --send-followups       run the Day-5 step
  --mark-ghosted         run the Day-12 step
  --both                 both (default)
  --dry-run              show what would be sent / marked, don't actually do it
  --followup-days N      override the 5-day cutoff (default: 5)
  --ghost-days N         override the 12-day cutoff (default: 12)
"""

import argparse
import logging
import sys
import time
import random
from datetime import datetime, timezone, timedelta
from typing import Optional

from . import db
from .outreach import _send_email, MSGID_DOMAIN

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
# Follow-up message — short, deferential, offers an easier path
# ─────────────────────────────────────────────────────────────────────

FOLLOWUP_TEMPLATE_BY_PERSONA = {
    "founder": (
        "Hi {first_name} — just bumping this up in case it got buried. "
        "Happy to share the MoR-LLM repo or a quick portfolio if that's easier than a call."
    ),
    "cto": (
        "Hi {first_name} — just bumping this up in case it got buried. "
        "Happy to send the MoR-LLM repo or a 1-page system design write-up if a call's hard to schedule."
    ),
    "hr": (
        "Hi {first_name} — just following up in case this got buried. "
        "Happy to send a 1-page portfolio with the role-relevant projects if that's easier."
    ),
    "other": (
        "Hi {first_name} — just bumping this up in case it got buried. "
        "Happy to share the MoR-LLM repo or a quick portfolio if that's easier than a call."
    ),
}


def _build_followup_body(persona: str, first_name: str, sign_off: str) -> str:
    template = FOLLOWUP_TEMPLATE_BY_PERSONA.get(persona, FOLLOWUP_TEMPLATE_BY_PERSONA["other"])
    text = template.format(first_name=first_name or "there")
    return f"{text}\n\n— {sign_off}"


def _resolve_sender_signoff() -> str:
    import os
    name = os.getenv("GMAIL_FROM_NAME", "Gowtham M")
    return f"{name}\nlinkedin.com/in/gowtham-ai"


# ─────────────────────────────────────────────────────────────────────
# Queries
# ─────────────────────────────────────────────────────────────────────

def _find_followup_candidates(cutoff_days: int) -> list[dict]:
    """Emails sent ≥cutoff_days ago, no reply, followup_count=0, status='sent'."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, job_id, company_name, recipient_name, recipient_email,
                          recipient_persona, email_subject, gmail_message_id, sent_at
                   FROM jb_outreach_emails
                   WHERE channel = 'email'
                     AND status = 'sent'
                     AND reply_received = FALSE
                     AND followup_count = 0
                     AND outreach_status = 'sent'
                     AND (reply_classification IS NULL
                          OR reply_classification NOT IN
                             ('rejection', 'interview', 'positive', 'auto_reply'))
                     AND sent_at <= NOW() - (%s || ' days')::INTERVAL
                   ORDER BY sent_at ASC""",
                (str(cutoff_days),),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _find_ghost_candidates(cutoff_days: int) -> list[dict]:
    """Emails where the follow-up was sent ≥(cutoff_days - followup_window) ago,
    still no reply, followup_count ≥ 1. Marks them as ghosted.
    """
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT id, company_name, recipient_name, recipient_email, sent_at
                   FROM jb_outreach_emails
                   WHERE channel = 'email'
                     AND status = 'sent'
                     AND reply_received = FALSE
                     AND followup_count >= 1
                     AND outreach_status = 'followed_up'
                     AND sent_at <= NOW() - (%s || ' days')::INTERVAL
                   ORDER BY sent_at ASC""",
                (str(cutoff_days),),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()


def _mark_followed_up(outreach_id: int):
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE jb_outreach_emails
                       SET followup_count   = followup_count + 1,
                           last_followup_at = NOW(),
                           outreach_status  = 'followed_up'
                       WHERE id = %s""",
                    (outreach_id,),
                )
    finally:
        conn.close()


def _mark_ghosted(outreach_id: int):
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE jb_outreach_emails
                       SET outreach_status = 'ghosted'
                       WHERE id = %s""",
                    (outreach_id,),
                )
    finally:
        conn.close()


# ─────────────────────────────────────────────────────────────────────
# Steps
# ─────────────────────────────────────────────────────────────────────

def send_followups(cutoff_days: int = 5, dry_run: bool = False) -> dict:
    candidates = _find_followup_candidates(cutoff_days)
    logger.info(f"Day-{cutoff_days} follow-up candidates: {len(candidates)}")

    sent = 0
    failed = 0
    sign_off = _resolve_sender_signoff()

    for row in candidates:
        first_name = (row["recipient_name"] or "").split()[0]
        persona = row.get("recipient_persona") or "other"
        subject = row["email_subject"]
        re_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        body = _build_followup_body(persona, first_name, sign_off)
        in_reply_to = row["gmail_message_id"]

        label = f"#{row['id']} {row['recipient_name']} @ {row['company_name']}"
        if dry_run:
            logger.info(f"  🏷️  DRY: would follow-up {label}")
            logger.info(f"     Subject: {re_subject}")
            logger.info(f"     Body: {body[:120]}...")
            continue

        logger.info(f"  📤 Following up: {label}")
        result = _send_email(
            to_email=row["recipient_email"],
            to_name=row["recipient_name"] or "",
            subject=re_subject,
            body=body,
            in_reply_to=in_reply_to,
            references=in_reply_to,
        )

        if result["status"] == "sent":
            _mark_followed_up(row["id"])
            sent += 1
            logger.info(f"     ✅ sent (Message-Id: {result['message_id']})")
        else:
            failed += 1
            logger.warning(f"     ❌ failed: {result.get('error')}")

        time.sleep(random.uniform(2.0, 4.0))

    return {"candidates": len(candidates), "sent": sent, "failed": failed, "dry_run": dry_run}


def mark_ghosted(cutoff_days: int = 12, dry_run: bool = False) -> dict:
    candidates = _find_ghost_candidates(cutoff_days)
    logger.info(f"Day-{cutoff_days} ghost candidates: {len(candidates)}")

    marked = 0
    for row in candidates:
        label = f"#{row['id']} {row['recipient_name']} @ {row['company_name']}"
        if dry_run:
            logger.info(f"  🏷️  DRY: would mark ghosted {label}")
            continue
        _mark_ghosted(row["id"])
        marked += 1
        logger.info(f"  👻 Marked ghosted: {label}")

    return {"candidates": len(candidates), "marked": marked, "dry_run": dry_run}


# ─────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────

def main():
    from dotenv import load_dotenv
    load_dotenv()

    parser = argparse.ArgumentParser(description="Outreach follow-up + ghosting runner")
    parser.add_argument("--send-followups", action="store_true", help="Run Day-5 follow-ups")
    parser.add_argument("--mark-ghosted", action="store_true", help="Mark Day-12 silence as ghosted")
    parser.add_argument("--both", action="store_true",
                        help="Run both steps (default if no other step flag given)")
    parser.add_argument("--followup-days", type=int, default=5,
                        help="Days after initial send before following up (default: 5)")
    parser.add_argument("--ghost-days", type=int, default=12,
                        help="Days after initial send before ghosting (default: 12)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
        datefmt="%H:%M:%S",
    )

    if not (args.send_followups or args.mark_ghosted or args.both):
        args.both = True

    print("🔧 Running migrations...")
    db.run_migrations()

    summary = {}
    if args.send_followups or args.both:
        summary["followups"] = send_followups(args.followup_days, dry_run=args.dry_run)
    if args.mark_ghosted or args.both:
        summary["ghosted"] = mark_ghosted(args.ghost_days, dry_run=args.dry_run)

    print("\n" + "═" * 48)
    print("Follow-up Runner Summary")
    print("═" * 48)
    for step, stats in summary.items():
        print(f"  {step}: {stats}")

    sys.exit(0)


if __name__ == "__main__":
    main()
