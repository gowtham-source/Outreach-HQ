"""Project-Job service entrypoint.

What this does — every time you run `python -m src.service`:
  1. Logs a row in jb_service_runs (status='running').
  2. Scrapes LinkedIn + Wellfound for new jobs.
  3. Scores every job, persists scores to jb_scraped_jobs.
  4. Deduplicates the scraped corpus (no two rows for the same job).
  5. Routes qualifying jobs (default: tier >= B) into the parallel resume
     worker (default 4 threads). Compile errors run an LLM repair loop.
  6. Marks each scored job's `apply_path`:
       - tier S/A           → outreach_only (direct gmail pitch)
       - tier B/C w/ apply  → manual           (user clicks Apply in dashboard)
  7. For outreach_only jobs, runs Gmail outreach — but ONLY against
     recipients we've never contacted before (dedup against
     jb_recipient_index).
  8. Finalises the service-run row with a summary.

All LLM calls flow through `token_tracker` so per-task cost is tracked.

Usage:
  python -m src.service                 # full run (scrape → score → resume → outreach)
  python -m src.service --skip-scrape   # use DB state only
  python -m src.service --skip-outreach
  python -m src.service --resume-only   # just (re)generate resumes for jobs
  python -m src.service --workers 4
  python -m src.service --min-tier B    # apply gate
  python -m src.service --dry-run-outreach
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

# Make sure DB / repo root are importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import db, dedup
from src.token_tracker import (
    start_service_run, finish_service_run, service_run, totals,
)
from src.resume_worker import generate_resumes_parallel
from src.knowledgebase import get_all_knowledge

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
# CLI parsing
# ─────────────────────────────────────────────────────────────────────

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Project-Job service runner")
    p.add_argument("--skip-scrape",    action="store_true",
                   help="Skip the scraping phase; use jobs already in DB")
    p.add_argument("--skip-resume",    action="store_true",
                   help="Skip resume generation")
    p.add_argument("--skip-outreach",  action="store_true",
                   help="Skip the Gmail outreach phase")
    p.add_argument("--resume-only",    action="store_true",
                   help="Shortcut for --skip-scrape --skip-outreach")
    p.add_argument("--outreach-only",  action="store_true",
                   help="Shortcut for --skip-scrape --skip-resume")
    p.add_argument("--workers",  type=int, default=int(os.getenv("RESUME_WORKERS", "4")),
                   help="Max concurrent resume workers (1-8, default 4)")
    p.add_argument("--min-tier", default="B", choices=["S", "A", "B", "C"],
                   help="Lowest tier eligible for resume generation (default B)")
    p.add_argument("--outreach-tier", default="A", choices=["S", "A", "B"],
                   help="Lowest tier eligible for outreach (default A)")
    p.add_argument("--max-outreach", type=int, default=5,
                   help="Cap on outreach emails per run (default 5)")
    p.add_argument("--dry-run-outreach", action="store_true",
                   help="Generate + log outreach emails but do not send")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = p.parse_args()

    if args.resume_only:
        args.skip_scrape   = True
        args.skip_outreach = True
    if args.outreach_only:
        args.skip_scrape   = True
        args.skip_resume   = True
    return args


# ─────────────────────────────────────────────────────────────────────
# Phase implementations
# ─────────────────────────────────────────────────────────────────────

def _scrape_phase(scraper_options: Optional[dict] = None) -> dict:
    """Run LinkedIn + Wellfound scrapers. Returns the merged stats."""
    from src.data_sources.linkedin_jobs import scrape_linkedin_jobs
    from src.data_sources.wellfound_jobs import scrape_wellfound_jobs

    out = {"linkedin_jobs": [], "wellfound_jobs": []}
    try:
        out["linkedin_jobs"] = scrape_linkedin_jobs(options=scraper_options or {}) or []
    except Exception as e:
        logger.error("LinkedIn scrape failed: %s", e)
        out["linkedin_jobs_error"] = str(e)
    try:
        out["wellfound_jobs"] = scrape_wellfound_jobs() or []
    except Exception as e:
        logger.error("Wellfound scrape failed: %s", e)
        out["wellfound_jobs_error"] = str(e)
    return out


def _score_phase(raw_jobs: list[dict]) -> dict:
    """Score new jobs + persist to DB."""
    from src.job_scorer import score_jobs, print_score_summary

    if not raw_jobs:
        return {"scored": 0}

    scored = score_jobs(raw_jobs)
    print_score_summary(scored)
    try:
        db.save_scores(scored)
    except Exception as e:
        logger.warning("save_scores failed: %s", e)

    tiers = {t: sum(1 for s in scored if s.tier == t) for t in ("S", "A", "B", "C", "Skip")}
    return {"scored": len(scored), "tiers": tiers}


def _classify_apply_path(job_row: dict) -> str:
    """Decide apply_path for a job:
       S/A         → outreach_only  (we'll cold-pitch the founder/HR)
       B           → manual         (user clicks Apply in dashboard)
       C / Skip    → manual         (low priority but still surfaced)
    """
    tier = (job_row.get("priority_tier") or "C").upper()
    if tier in ("S", "A"):
        return "outreach_only"
    return "manual"


def _set_apply_path(job_id: int, path: str) -> None:
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE jb_scraped_jobs SET apply_path = %s WHERE id = %s "
                    "AND (apply_path IS NULL OR apply_path = '')",
                    (path, job_id),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _qualifying_jobs_from_db(min_tier: str) -> list[dict]:
    """Pull qualifying jobs from DB that still need a resume."""
    order = {"S": 0, "A": 1, "B": 2, "C": 3, "Skip": 4}
    cutoff = order.get(min_tier.upper(), 2)
    accept = [t for t, n in order.items() if n <= cutoff]
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, linkedin_job_id, title, company_name, location,
                       job_url, apply_url, description, seniority_level,
                       employment_type, composite_score, priority_tier,
                       raw_data
                  FROM jb_scraped_jobs
                 WHERE COALESCE(hidden, FALSE) = FALSE
                   AND priority_tier = ANY(%s)
                   AND (resume_status IS NULL OR resume_status IN ('pending', 'failed'))
                   AND (apply_url IS NOT NULL OR job_url IS NOT NULL)
                 ORDER BY composite_score DESC NULLS LAST
                """,
                (accept,),
            )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _resume_phase(jobs: list[dict], workers: int) -> dict:
    """Fan out resume generation across `workers` threads."""
    if not jobs:
        return {"requested": 0, "ready": 0, "failed": 0, "skipped": 0}

    def _progress(done, total, r):
        icon = "✓" if r.status == "ready" else ("·" if r.status == "skipped" else "✗")
        logger.info(
            "[%d/%d] %s %s @ %s — %s%s",
            done, total, icon, r.title[:40], r.company[:25],
            r.status,
            f" (repaired×{r.repair_attempts})" if r.repair_attempts else "",
        )

    results = generate_resumes_parallel(jobs, max_workers=workers, progress_cb=_progress)

    return {
        "requested": len(jobs),
        "ready":   sum(1 for r in results if r.status == "ready"),
        "failed":  sum(1 for r in results if r.status == "failed"),
        "skipped": sum(1 for r in results if r.status == "skipped"),
        "repaired": sum(1 for r in results if r.repair_attempts > 0 and r.status == "ready"),
        "avg_duration_s": (
            sum(r.duration_s for r in results) / max(1, len(results))
        ),
        "details": [
            {
                "job_id":         r.job_id,
                "title":          r.title,
                "company":        r.company,
                "status":         r.status,
                "resume_id":      r.resume_id,
                "pdf_path":       r.pdf_path,
                "repair_attempts": r.repair_attempts,
                "duration_s":     round(r.duration_s, 2),
                "error":          r.error,
            }
            for r in results
        ],
    }


def _outreach_phase(min_tier: str, max_emails: int, dry_run: bool) -> dict:
    """Run the existing outreach pipeline against high-tier jobs that have a
    resume ready, filtered by jb_recipient_index dedup."""
    from src.outreach import run_outreach

    order = {"S": 0, "A": 1, "B": 2}
    cutoff = order.get(min_tier.upper(), 1)
    accept = [t for t, n in order.items() if n <= cutoff]

    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, linkedin_job_id, title, company_name, location,
                       job_url, apply_url, description, priority_tier,
                       composite_score, company_linkedin_url, raw_data
                  FROM jb_scraped_jobs
                 WHERE COALESCE(hidden, FALSE) = FALSE
                   AND priority_tier = ANY(%s)
                   AND apply_path  = 'outreach_only'
                   AND resume_status = 'ready'
                 ORDER BY composite_score DESC NULLS LAST
                """,
                (accept,),
            )
            cols = [d[0] for d in cur.description]
            jobs = [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        try:
            conn.close()
        except Exception:
            pass

    if not jobs:
        return {"attempted": 0, "sent": 0, "skipped": 0, "duplicates": 0}

    # Hand off to existing run_outreach — but pre-filter by dedup so we never
    # ask the LLM to draft a pitch for someone we've already mailed.
    pre_filtered: list[dict] = []
    duplicates = 0
    for j in jobs:
        # We don't know the recipient until run_outreach researches the company,
        # so the granular dedup happens INSIDE the email/note sender. Here
        # we only filter the company itself — if we've already pitched the
        # company recently, skip.
        company = j.get("company_name") or j.get("company") or ""
        if dedup.is_recipient_already_contacted(company=company, name=None, channel="email"):
            duplicates += 1
            continue
        pre_filtered.append(j)

    pre_filtered = pre_filtered[:max_emails]
    if not pre_filtered:
        return {"attempted": 0, "sent": 0, "skipped": 0, "duplicates": duplicates}

    try:
        out = run_outreach(pre_filtered, dry_run=dry_run, max_emails=max_emails) or []
    except Exception as e:
        logger.exception("outreach phase crashed")
        return {"attempted": len(pre_filtered), "sent": 0, "error": str(e), "duplicates": duplicates}

    sent    = sum(1 for o in out if (o or {}).get("status") == "sent")
    dryrun  = sum(1 for o in out if (o or {}).get("status") == "dry_run")
    skipped = sum(1 for o in out if (o or {}).get("status") in ("skipped", "no_email"))

    return {
        "attempted": len(pre_filtered),
        "sent":      sent,
        "dry_run":   dryrun,
        "skipped":   skipped,
        "duplicates": duplicates,
        "details":   out,
    }


# ─────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────

def main() -> int:
    args = _parse_args()
    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s %(levelname)-7s %(name)s  %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("urllib3", "selenium", "PIL", "google", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    print("=" * 70)
    print("Project-Job SERVICE — started at", datetime.now().isoformat(timespec="seconds"))
    print("=" * 70)

    # Make sure tables exist (incl. migration 010)
    try:
        db.run_migrations()
    except Exception as e:
        print(f"!! DB migration warning: {e}")

    # Open service-run row + context
    run_id = start_service_run(mode="service", config={
        "skip_scrape":   args.skip_scrape,
        "skip_resume":   args.skip_resume,
        "skip_outreach": args.skip_outreach,
        "workers":       args.workers,
        "min_tier":      args.min_tier,
        "outreach_tier": args.outreach_tier,
        "dry_run_outreach": args.dry_run_outreach,
    })
    print(f"   service_run_id = {run_id}")
    print()

    summary: dict = {}
    error: Optional[str] = None
    status = "succeeded"

    with service_run(run_id) if run_id else _null_ctx():
        try:
            knowledge = get_all_knowledge()
            print(f"Loaded profile for: {knowledge['profile']['personal']['full_name']}")

            # ── 1. Scrape ────────────────────────────────────────
            if not args.skip_scrape:
                print("\n── PHASE 1 · Scrape ─────────────────────────────")
                scrape_out = _scrape_phase()
                summary["scrape"] = {
                    "linkedin": len(scrape_out.get("linkedin_jobs") or []),
                    "wellfound": len(scrape_out.get("wellfound_jobs") or []),
                }
                raw = (scrape_out.get("linkedin_jobs") or []) + \
                      (scrape_out.get("wellfound_jobs") or [])

                # ── 2. Score ─────────────────────────────────────
                if raw:
                    print("\n── PHASE 2 · Score ──────────────────────────────")
                    summary["score"] = _score_phase(raw)
            else:
                print("\n· Scrape phase skipped")

            # ── 3. Dedupe ───────────────────────────────────────
            print("\n── PHASE 3 · Deduplicate ───────────────────────")
            marked = dedup.deduplicate_scraped_jobs()
            print(f"   {marked} duplicate(s) hidden")
            summary["deduplicated"] = marked

            # ── 4. Classify apply_path ──────────────────────────
            print("\n── PHASE 4 · Classify apply_path ────────────────")
            classified = _classify_all_pending()
            summary["classified"] = classified
            print(f"   {classified['outreach_only']} → outreach_only, "
                  f"{classified['manual']} → manual")

            # ── 5. Resume generation (parallel) ─────────────────
            if not args.skip_resume:
                print("\n── PHASE 5 · Generate Resumes (parallel) ────────")
                jobs = _qualifying_jobs_from_db(args.min_tier)
                print(f"   {len(jobs)} job(s) need a resume (tier >= {args.min_tier})")
                summary["resumes"] = _resume_phase(jobs, workers=args.workers)
            else:
                print("\n· Resume phase skipped")

            # ── 6. Outreach (Gmail) ─────────────────────────────
            if not args.skip_outreach:
                print("\n── PHASE 6 · Outreach (Gmail) ────────────────────")
                summary["outreach"] = _outreach_phase(
                    min_tier=args.outreach_tier,
                    max_emails=args.max_outreach,
                    dry_run=args.dry_run_outreach,
                )
            else:
                print("\n· Outreach phase skipped")

        except KeyboardInterrupt:
            error  = "KeyboardInterrupt"
            status = "failed"
            print("\n!! Interrupted by user")
        except Exception as e:
            error  = f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1200:]}"
            status = "crashed"
            print(f"\n!! Service crashed: {e}")
            traceback.print_exc()

    # ── Token cost summary ───────────────────────────────────
    try:
        cost = totals(since_days=1)
        summary["cost_last_24h"] = cost
        print(
            f"\n💰 Tokens last 24h: in={cost['input_tokens']:,} "
            f"out={cost['output_tokens']:,} cost=${cost['cost_usd']:.4f} "
            f"calls={cost['calls']}"
        )
    except Exception as e:
        logger.warning("cost summary failed: %s", e)

    finish_service_run(run_id, status=status, summary=summary, error=error)

    print("\n" + "=" * 70)
    print("Service finished —", status)
    print("=" * 70)
    return 0 if status == "succeeded" else 1


# ─────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────

def _classify_all_pending() -> dict:
    """Set apply_path on any job that doesn't have one yet."""
    counts = {"outreach_only": 0, "manual": 0}
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """SELECT id, priority_tier
                         FROM jb_scraped_jobs
                        WHERE COALESCE(hidden, FALSE) = FALSE
                          AND (apply_path IS NULL OR apply_path = '')"""
                )
                rows = cur.fetchall()
                for r in rows:
                    path = _classify_apply_path({"priority_tier": r[1]})
                    cur.execute(
                        "UPDATE jb_scraped_jobs SET apply_path = %s WHERE id = %s",
                        (path, r[0]),
                    )
                    counts[path] += 1
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return counts


def _null_ctx():
    class _N:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return _N()


if __name__ == "__main__":
    sys.exit(main())
