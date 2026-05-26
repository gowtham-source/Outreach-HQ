"""Parallel resume generation worker pool.

Takes a list of scored jobs (S/A/B tier) and generates resumes in parallel
with bounded concurrency (default 4 workers — Gemini free-tier RPM is the
constraint, not local CPU).

Each worker:
  1. Skips the job if it's already been processed (dedup.is_job_already_processed)
  2. Marks the job's resume_status = 'generating'
  3. Calls resume_agent.generate_resume_for_job (which writes the .typ source)
  4. Compiles with LLM repair-loop (resume_repair.compile_with_repair)
  5. Updates jb_scraped_jobs with resume_id + resume_status
  6. Optionally classifies apply_path based on tier / source / domain

All LLM calls inside go through token_tracker → jb_token_usage.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import db, dedup
from .token_tracker import for_job

logger = logging.getLogger(__name__)


DEFAULT_MAX_WORKERS = int(os.getenv("RESUME_WORKERS", "4"))


# ─────────────────────────────────────────────────────────────────────
# Result type
# ─────────────────────────────────────────────────────────────────────

@dataclass
class WorkerResult:
    job_id:        Optional[int]
    title:         str
    company:       str
    status:        str            # ready | failed | skipped | duplicate
    resume_id:     Optional[int] = None
    pdf_path:      Optional[str] = None
    ats_coverage:  Optional[int] = None
    repair_attempts: int = 0
    repair_log:    list = field(default_factory=list)
    duration_s:    float = 0.0
    error:         Optional[str] = None


# ─────────────────────────────────────────────────────────────────────
# Single-job worker (runs inside a thread)
# ─────────────────────────────────────────────────────────────────────

def _process_single_job(job: dict) -> WorkerResult:
    """Generate a resume for one job. All exceptions are caught and returned
    in the WorkerResult so a single bad job never poisons the pool."""
    job_id   = job.get("id")
    title    = job.get("title") or "?"
    company  = job.get("company_name") or job.get("company") or "?"
    t0       = time.perf_counter()

    # Dedup: have we already processed this job?
    if job_id is not None and dedup.is_job_already_processed(job_id):
        return WorkerResult(
            job_id=job_id, title=title, company=company,
            status="skipped",
            duration_s=time.perf_counter() - t0,
            error="already_processed",
        )

    # Mark as generating BEFORE the heavy work so a parallel run doesn't pick
    # it up.
    if job_id is not None:
        _set_resume_status(job_id, "generating")

    # Bind a token-tracker context so every LLM call inside attributes its
    # tokens to this job.
    bind_ctx = for_job(job_id) if job_id is not None else _null_ctx()
    try:
        with bind_ctx:
            from .resume_agent import generate_resume_for_job
            result = generate_resume_for_job(job)
    except Exception as e:
        logger.exception("resume gen crashed for %s @ %s", title, company)
        if job_id is not None:
            _set_resume_status(job_id, "failed")
        return WorkerResult(
            job_id=job_id, title=title, company=company,
            status="failed",
            duration_s=time.perf_counter() - t0,
            error=f"{type(e).__name__}: {e}",
        )

    # Did resume_agent's compile actually produce a PDF?
    pdf_path = (result or {}).get("pdf_path")
    compile_ok = bool((result or {}).get("compile_ok"))
    resume_id  = (result or {}).get("db_id")
    review     = (result or {}).get("review") or {}

    if pdf_path and compile_ok and Path(pdf_path).exists():
        if job_id is not None:
            _set_resume_ready(job_id, resume_id)
        return WorkerResult(
            job_id=job_id, title=title, company=company,
            status="ready",
            resume_id=resume_id,
            pdf_path=str(pdf_path),
            ats_coverage=review.get("ats_coverage_pct"),
            duration_s=time.perf_counter() - t0,
        )

    # First-pass compile failed → try the LLM-repair loop
    typst_source = (result or {}).get("typst_source") or ""
    if typst_source:
        repair_outcome = _repair_loop(
            job=job, typst_source=typst_source, resume_id=resume_id, base_pdf=pdf_path,
        )
        if repair_outcome["ok"]:
            if job_id is not None:
                _set_resume_ready(job_id, resume_id)
            return WorkerResult(
                job_id=job_id, title=title, company=company,
                status="ready",
                resume_id=resume_id,
                pdf_path=str(repair_outcome["pdf_path"]),
                ats_coverage=review.get("ats_coverage_pct"),
                repair_attempts=repair_outcome["attempts"],
                repair_log=repair_outcome["repair_log"],
                duration_s=time.perf_counter() - t0,
            )
        if job_id is not None:
            _set_resume_status(job_id, "failed")
        return WorkerResult(
            job_id=job_id, title=title, company=company,
            status="failed",
            resume_id=resume_id,
            pdf_path=str(repair_outcome["pdf_path"]) if repair_outcome.get("pdf_path") else None,
            repair_attempts=repair_outcome["attempts"],
            repair_log=repair_outcome["repair_log"],
            duration_s=time.perf_counter() - t0,
            error=repair_outcome.get("error") or "compile_failed_after_repair",
        )

    if job_id is not None:
        _set_resume_status(job_id, "failed")
    return WorkerResult(
        job_id=job_id, title=title, company=company,
        status="failed",
        duration_s=time.perf_counter() - t0,
        error="no_typst_source_returned",
    )


# ─────────────────────────────────────────────────────────────────────
# DB updaters
# ─────────────────────────────────────────────────────────────────────

def _set_resume_status(job_id: int, status: str) -> None:
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jb_scraped_jobs
                       SET resume_status       = %s,
                           resume_attempt_count = COALESCE(resume_attempt_count, 0) + 1,
                           service_processed_at = NOW()
                     WHERE id = %s
                    """,
                    (status, job_id),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _set_resume_ready(job_id: int, resume_id: Optional[int]) -> None:
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jb_scraped_jobs
                       SET resume_status        = 'ready',
                           resume_id            = COALESCE(%s, resume_id),
                           service_processed_at = NOW()
                     WHERE id = %s
                    """,
                    (resume_id, job_id),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _update_resume_repair_telemetry(resume_id: int, attempts: int, log_lines: list[str]) -> None:
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jb_generated_resumes
                       SET repair_attempts = %s,
                           repair_log      = %s,
                           final_status    = CASE WHEN %s > 0 THEN 'ready' ELSE 'ready' END
                     WHERE id = %s
                    """,
                    (attempts, "\n".join(log_lines), attempts, resume_id),
                )
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────
# Repair loop wrapper
# ─────────────────────────────────────────────────────────────────────

def _repair_loop(*, job: dict, typst_source: str, resume_id: Optional[int],
                 base_pdf: Optional[str]) -> dict:
    from .resume_repair import compile_with_repair

    api_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    if not api_key:
        return {"ok": False, "pdf_path": base_pdf, "attempts": 0,
                "repair_log": [], "error": "missing api key for repair"}

    # Re-derive paths from the original output stem
    if base_pdf:
        pdf_path = Path(base_pdf)
        typ_path = pdf_path.with_suffix(".typ")
    else:
        from .resume_agent import RESUMES_DIR
        stem = f"resume_{(job.get('company_name') or 'job')[:20].replace(' ', '_')}_{int(time.time())}"
        pdf_path = RESUMES_DIR / f"{stem}.pdf"
        typ_path = RESUMES_DIR / f"{stem}.typ"

    outcome = compile_with_repair(
        api_key=api_key,
        typst_source=typst_source,
        typ_path=typ_path,
        pdf_path=pdf_path,
        job_id=job.get("id"),
    )

    # Persist repair telemetry
    if resume_id and outcome["repair_log"]:
        log_lines = [
            f"[attempt {l['attempt']}] {l.get('outcome', '')} — {l['stderr'][:200]}"
            for l in outcome["repair_log"]
        ]
        try:
            _update_resume_repair_telemetry(resume_id, outcome["attempts"], log_lines)
        except Exception:
            pass

    return outcome


def _null_ctx():
    class _N:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return _N()


# ─────────────────────────────────────────────────────────────────────
# Pool entry point
# ─────────────────────────────────────────────────────────────────────

def generate_resumes_parallel(
    jobs: list[dict],
    *,
    max_workers: int = DEFAULT_MAX_WORKERS,
    progress_cb=None,
) -> list[WorkerResult]:
    """Run the resume worker over `jobs` with bounded concurrency.

    `progress_cb(done_count, total, last_result)` is called after each
    job completes (None to disable).
    """
    if not jobs:
        return []

    max_workers = max(1, min(8, int(max_workers or 1)))   # hard-cap at 8
    logger.info("📝 Resume worker pool: %d jobs × %d workers", len(jobs), max_workers)

    results: list[WorkerResult] = []
    done = 0
    lock = threading.Lock()

    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="resume") as pool:
        futures = [pool.submit(_process_single_job, j) for j in jobs]
        for fut in as_completed(futures):
            try:
                r = fut.result()
            except Exception as e:
                logger.exception("worker future crashed")
                r = WorkerResult(
                    job_id=None, title="?", company="?",
                    status="failed", error=str(e),
                )
            with lock:
                results.append(r)
                done += 1
            if progress_cb:
                try:
                    progress_cb(done, len(jobs), r)
                except Exception:
                    pass

    # Summary
    ok    = sum(1 for r in results if r.status == "ready")
    fail  = sum(1 for r in results if r.status == "failed")
    skip  = sum(1 for r in results if r.status == "skipped")
    avg   = sum(r.duration_s for r in results) / max(1, len(results))
    repaired = sum(1 for r in results if r.repair_attempts > 0 and r.status == "ready")
    logger.info(
        "✅ Resume pool done — %d ready (%d via repair), %d failed, %d skipped, avg %.1fs",
        ok, repaired, fail, skip, avg,
    )
    return results
