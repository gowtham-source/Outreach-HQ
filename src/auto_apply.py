"""
Auto-Apply Integration Module
===============================

Integrates web application agent with the job database.
Automatically applies to high-scoring jobs from jb_scraped_jobs.

Usage:
    uv run python -m src.auto_apply --tier S --limit 5 --dry-run
    uv run python -m src.auto_apply --job-id 123 --auto-submit
    uv run python -m src.auto_apply --company "Mistral AI" --headless
"""

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime

import asyncio

from . import db
from .web_application_agent import apply_to_job_url, DEFAULT_PRIMARY_MODEL
from .resume_agent import generate_resume_for_job

logger = logging.getLogger(__name__)


def get_jobs_to_apply(
    tier: Optional[str] = None,
    limit: int = 10,
    company: Optional[str] = None,
    job_id: Optional[int] = None,
    min_score: Optional[float] = None
) -> List[Dict]:
    """
    Fetch jobs from database that are ready for application.
    
    Filters:
    - Must have apply_url or job_url
    - Status should be 'new' or 'scored'
    - Priority tier (S, A, B) unless specific job_id
    """
    conn = db.get_connection()
    jobs = []
    
    try:
        with conn.cursor() as cur:
            if job_id:
                # Get specific job
                cur.execute("""
                    SELECT id, title, company_name, location, job_url, apply_url, 
                           description, seniority_level, employment_type, 
                           composite_score, priority_tier, raw_data
                    FROM jb_scraped_jobs 
                    WHERE id = %s
                """, (job_id,))
            else:
                # Get jobs by tier/score
                query = """
                    SELECT id, title, company_name, location, job_url, apply_url,
                           description, seniority_level, employment_type,
                           composite_score, priority_tier, raw_data
                    FROM jb_scraped_jobs 
                    WHERE (apply_url IS NOT NULL OR job_url IS NOT NULL)
                      AND status IN ('new', 'scored', 'resume_generated')
                      AND (applied_at IS NULL OR applied_at < NOW() - INTERVAL '30 days')
                """
                params = []
                
                if tier:
                    query += " AND priority_tier = %s"
                    params.append(tier)
                elif min_score:
                    query += " AND composite_score >= %s"
                    params.append(min_score)
                
                if company:
                    query += " AND company_name ILIKE %s"
                    params.append(f"%{company}%")
                
                query += " ORDER BY composite_score DESC NULLS LAST LIMIT %s"
                params.append(limit)
                
                cur.execute(query, params)
            
            rows = cur.fetchall()
            
            for row in rows:
                job = {
                    'id': row[0],
                    'title': row[1],
                    'company': row[2],
                    'location': row[3],
                    'job_url': row[4],
                    'apply_url': row[5],
                    'description': row[6] or '',
                    'seniority': row[7] or 'mid',
                    'employment_type': row[8] or 'full-time',
                    'score': row[9] or 0,
                    'tier': row[10] or 'C',
                    'raw_data': row[11] or {}
                }
                jobs.append(job)
    
    finally:
        conn.close()
    
    return jobs


def mark_job_applied(job_id: int, application_result: Dict, resume_id: Optional[int] = None):
    """Mark a job as applied / needs_manual in the database.

    Routes by application_result['status']:
      submitted     → status='applied', applied_at=NOW(), needs_manual_apply=FALSE
      review_ready  → status='applied' (form filled, awaiting user submit)
      needs_manual  → status='needs_manual', needs_manual_apply=TRUE
      failed        → status='apply_failed'
    """
    status = (application_result.get('status') or '').lower()
    needs_manual = bool(application_result.get('needs_manual'))

    if status == 'submitted':
        new_status, applied = 'applied', True
    elif status == 'review_ready':
        new_status, applied = 'applied', True
    elif status == 'needs_manual' or needs_manual:
        new_status, applied = 'needs_manual', False
    else:
        new_status, applied = 'apply_failed', False

    note_lines = [
        f"\n[{datetime.now().isoformat()}] status={status} success={application_result.get('success', False)}",
        f"  resume_id={resume_id} model={application_result.get('llm_model', '')}",
    ]
    if application_result.get('failure_stage'):
        note_lines.append(f"  failure_stage={application_result['failure_stage']}")
    if application_result.get('unseen_data_type'):
        note_lines.append(f"  unseen_data={application_result['unseen_data_type']}")
    if application_result.get('failure_reason'):
        note_lines.append(f"  reason={application_result['failure_reason']}")
    note_text = "".join(line + "\n" for line in note_lines)

    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE jb_scraped_jobs
                SET status              = %s,
                    applied_at          = CASE WHEN %s THEN NOW() ELSE applied_at END,
                    needs_manual_apply  = %s,
                    notes               = COALESCE(notes, '') || %s
                WHERE id = %s
                """,
                (new_status, applied, needs_manual, note_text, job_id),
            )
        conn.commit()
        logger.info(f"Marked job {job_id} as {new_status} (needs_manual={needs_manual})")
    except Exception as e:
        logger.error(f"Error marking job {job_id}: {e}")
    finally:
        conn.close()


def log_application_attempt(
    job: Dict,
    application_result: Dict,
    resume_id: Optional[int] = None,
) -> Optional[int]:
    """Insert a row into jb_application_attempts with full failure forensics.

    Returns the new attempt id, or None on insert failure.
    """
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jb_application_attempts (
                        job_id, linkedin_job_id, job_title, company_name, job_url,
                        resume_id, resume_path,
                        status, success,
                        failure_stage, failure_reason, failed_field,
                        unseen_data_type, was_required, needs_manual,
                        steps_taken, max_steps,
                        completed_at, duration_seconds,
                        llm_provider, llm_model, auto_submit,
                        salary_offered,
                        final_result, agent_history, errors, last_url,
                        screenshot_dir, screenshots_taken,
                        solver_used, solver_invocations, solver_model
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s,
                        %s, %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, %s,
                        NOW(), %s,
                        %s, %s, %s,
                        %s,
                        %s, %s, %s, %s,
                        %s, %s,
                        %s, %s, %s
                    )
                    RETURNING id
                    """,
                    (
                        job.get('id'),
                        job.get('linkedin_job_id'),
                        job.get('title'),
                        job.get('company'),
                        application_result.get('job_url') or job.get('job_url') or job.get('apply_url'),
                        resume_id,
                        application_result.get('resume_used'),
                        application_result.get('status', 'failed'),
                        bool(application_result.get('success')),
                        application_result.get('failure_stage'),
                        application_result.get('failure_reason'),
                        application_result.get('failed_field'),
                        application_result.get('unseen_data_type'),
                        application_result.get('was_required'),
                        bool(application_result.get('needs_manual')),
                        application_result.get('steps_taken'),
                        application_result.get('max_steps'),
                        application_result.get('duration_seconds'),
                        application_result.get('llm_provider'),
                        application_result.get('llm_model'),
                        application_result.get('auto_submit'),
                        application_result.get('salary_offered'),
                        (application_result.get('final_result') or '')[:8000],
                        json.dumps(application_result.get('agent_history') or []),
                        json.dumps(application_result.get('errors') or []),
                        application_result.get('last_url'),
                        application_result.get('screenshot_dir'),
                        application_result.get('screenshots_taken'),
                        bool(application_result.get('solver_used')),
                        application_result.get('solver_invocations'),
                        application_result.get('solver_model'),
                    ),
                )
                attempt_id = cur.fetchone()[0]
                logger.info(f"Logged application attempt #{attempt_id} for job {job.get('id')}")
                return attempt_id
    except Exception as e:
        logger.error(f"Failed to log application attempt: {e}", exc_info=True)
        return None
    finally:
        conn.close()


def apply_to_job(
    job: Dict,
    auto_submit: bool = False,
    headless: bool = False,
    generate_resume: bool = True,
    dry_run: bool = False
) -> Dict[str, Any]:
    """
    Apply to a single job with full automation.
    
    Workflow:
    1. Generate tailored resume (if not exists)
    2. Create JobDetails object
    3. Launch browser agent
    4. Fill and optionally submit application
    5. Save result to database
    """
    result = {
        'job_id': job['id'],
        'company': job['company'],
        'title': job['title'],
        'success': False,
        'resume_generated': False,
        'application_submitted': False,
        'errors': [],
        'timestamp': datetime.now().isoformat()
    }
    
    logger.info(f"\n{'='*60}")
    logger.info(f"Processing: {job['title']} at {job['company']}")
    logger.info(f"Tier: {job['tier']} | Score: {job['score']}")
    logger.info(f"{'='*60}")
    
    # Determine application URL
    apply_url = job.get('apply_url') or job.get('job_url')
    if not apply_url:
        result['errors'].append("No application URL available")
        return result
    
    # Step 1: Generate resume (if requested)
    resume_path = None
    if generate_resume:
        try:
            logger.info("Generating tailored resume...")
            resume_result = generate_resume_for_job(job)
            
            if resume_result.get('pdf_path'):
                resume_path = resume_result['pdf_path']
                result['resume_generated'] = True
                result['resume_id'] = resume_result.get('resume_id')
                logger.info(f"✅ Resume generated: {Path(resume_path).name}")
            else:
                logger.warning("Resume generation failed or incomplete")
                # Fall back to latest existing resume
                resumes_dir = Path(__file__).parent.parent / "resumes"
                pdf_files = sorted(resumes_dir.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
                if pdf_files:
                    resume_path = str(pdf_files[0])
                    logger.info(f"Using fallback resume: {pdf_files[0].name}")
        except Exception as e:
            logger.error(f"Resume generation error: {e}")
            result['errors'].append(f"Resume generation: {e}")
    
    if dry_run:
        logger.info("DRY RUN - Would apply with:")
        logger.info(f"  URL: {apply_url}")
        logger.info(f"  Resume: {resume_path or 'None'}")
        logger.info(f"  Auto-submit: {auto_submit}")
        result['success'] = True
        result['dry_run'] = True
        return result

    # Step 2: Launch the custom Gemini browser agent
    application_result: Dict[str, Any] = {}
    try:
        logger.info("Launching custom browser agent (Gemini 2.5 Flash Lite)...")
        application_result = asyncio.run(apply_to_job_url(
            job_url=apply_url,
            job_title=job['title'],
            company=job['company'],
            location=job['location'] or '',
            description=job['description'],
            seniority=job['seniority'],
            employment_type=job['employment_type'],
            resume_pdf_path=resume_path or '',
            auto_submit=auto_submit,
            use_real_profile=True,
            headless=headless,
        ))

        # Forward the structured fields to the per-job result
        result['success']               = bool(application_result.get('success'))
        result['status']                = application_result.get('status', 'failed')
        result['outcome_tag']           = application_result.get('outcome_tag', '')
        result['needs_manual']          = bool(application_result.get('needs_manual'))
        result['failure_stage']         = application_result.get('failure_stage')
        result['unseen_data_type']      = application_result.get('unseen_data_type')
        result['failure_reason']        = application_result.get('failure_reason')
        result['steps_taken']           = application_result.get('steps_taken')
        result['duration_seconds']      = application_result.get('duration_seconds')
        result['last_url']              = application_result.get('last_url')
        result['llm_model']             = application_result.get('llm_model')
        result['final_result']          = application_result.get('final_result', '')
        result['salary_offered']        = application_result.get('salary_offered')
        result['application_submitted'] = (
            auto_submit and result['status'] == 'submitted'
        )
        if application_result.get('errors'):
            result['errors'].extend(application_result['errors'])

        # Mark the source job appropriately (applied vs needs_manual vs failed)
        mark_job_applied(job['id'], application_result, result.get('resume_id'))

        # Outcome logging
        if result['status'] == 'submitted':
            logger.info("🎉 Application submitted!")
        elif result['status'] == 'review_ready':
            logger.info("✏️  Form filled — review page reached. User must verify and submit.")
        elif result['status'] == 'needs_manual':
            logger.warning(
                "🛑 NEEDS MANUAL — unseen_data=%s stage=%s reason=%s",
                result.get('unseen_data_type'),
                result.get('failure_stage'),
                result.get('failure_reason'),
            )
        else:
            logger.error(
                "❌ Apply failed — stage=%s reason=%s",
                result.get('failure_stage'),
                result.get('failure_reason'),
            )

    except Exception as e:
        logger.error(f"Application error: {e}", exc_info=True)
        result['errors'].append(str(e))
        result['status'] = 'failed'
        result['failure_stage'] = 'unhandled'
        result['failure_reason'] = str(e)
        application_result = application_result or {
            'status': 'failed',
            'success': False,
            'needs_manual': False,
            'failure_stage': 'unhandled',
            'failure_reason': str(e),
            'errors': [str(e)],
            'llm_provider': 'google',
            'llm_model': DEFAULT_PRIMARY_MODEL,
            'auto_submit': auto_submit,
            'resume_used': resume_path,
            'job_url': apply_url,
        }

    # Always log an attempt row — successes, failures, and stops all get analytics
    try:
        attempt_id = log_application_attempt(
            job, application_result, resume_id=result.get('resume_id'),
        )
        if attempt_id:
            result['attempt_id'] = attempt_id
    except Exception as e:
        logger.error(f"Failed to log attempt (non-fatal): {e}")

    return result


def batch_apply(
    tier: str = 'S',
    limit: int = 5,
    auto_submit: bool = False,
    headless: bool = True,
    delay_between: int = 30
):
    """
    Apply to multiple jobs in batch.
    
    Args:
        tier: Priority tier (S, A, B)
        limit: Maximum jobs to apply
        auto_submit: Whether to auto-submit (be careful!)
        headless: Run browser in headless mode
        delay_between: Seconds to wait between applications
    """
    logger.info(f"Batch apply: tier={tier}, limit={limit}, auto_submit={auto_submit}")
    
    jobs = get_jobs_to_apply(tier=tier, limit=limit)
    logger.info(f"Found {len(jobs)} jobs to apply")
    
    results = []
    for i, job in enumerate(jobs, 1):
        logger.info(f"\n[{i}/{len(jobs)}] Processing job {job['id']}...")
        
        result = apply_to_job(
            job=job,
            auto_submit=auto_submit,
            headless=headless,
            generate_resume=True,
            dry_run=False
        )
        results.append(result)
        
        # Delay between applications (unless last one)
        if i < len(jobs):
            logger.info(f"Waiting {delay_between}s before next application...")
            import time
            time.sleep(delay_between)
    
    # Print summary
    submitted    = sum(1 for r in results if r.get('status') == 'submitted')
    review_ready = sum(1 for r in results if r.get('status') == 'review_ready')
    needs_manual = sum(1 for r in results if r.get('status') == 'needs_manual')
    failed       = sum(1 for r in results if r.get('status') == 'failed')

    logger.info(f"\n{'='*60}")
    logger.info("BATCH APPLY SUMMARY")
    logger.info(f"{'='*60}")
    logger.info(f"Total jobs:     {len(jobs)}")
    logger.info(f"Submitted:      {submitted}")
    logger.info(f"Review-ready:   {review_ready}")
    logger.info(f"Needs manual:   {needs_manual}")
    logger.info(f"Failed:         {failed}")

    if needs_manual:
        logger.info("\n🛑 Jobs needing manual apply:")
        for r in results:
            if r.get('status') == 'needs_manual':
                logger.info(
                    f"   - #{r.get('job_id')} {r.get('title')} @ {r.get('company')}: "
                    f"{r.get('unseen_data_type')} ({r.get('failure_reason')})"
                )

    return results


def list_needs_manual(limit: int = 50) -> List[Dict]:
    """Print jobs flagged as needs_manual for human follow-up."""
    conn = db.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT j.id, j.title, j.company_name, j.job_url,
                       a.unseen_data_type, a.failure_stage, a.failure_reason,
                       a.last_url, a.started_at
                FROM jb_scraped_jobs j
                JOIN LATERAL (
                    SELECT * FROM jb_application_attempts
                    WHERE job_id = j.id
                    ORDER BY started_at DESC LIMIT 1
                ) a ON TRUE
                WHERE j.needs_manual_apply = TRUE
                ORDER BY a.started_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        conn.close()

    if not rows:
        print("No jobs marked needs_manual.")
        return rows

    print(f"\n{'='*78}\n  {len(rows)} job(s) need manual apply\n{'='*78}")
    for r in rows:
        print(f"\n  #{r['id']} {r['title']} @ {r['company_name']}")
        print(f"    why  : {r['unseen_data_type']} (stage: {r['failure_stage']})")
        print(f"    note : {r['failure_reason']}")
        print(f"    url  : {r['last_url'] or r['job_url']}")
        print(f"    when : {r['started_at']}")
    return rows


def main():
    parser = argparse.ArgumentParser(
        description="Auto-apply to jobs from the database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # Dry run - see what would be applied
    uv run python -m src.auto_apply --tier S --limit 5 --dry-run
    
    # Apply to specific job (manual review, no auto-submit)
    uv run python -m src.auto_apply --job-id 123
    
    # Apply to S-tier jobs with auto-submit (USE WITH CAUTION)
    uv run python -m src.auto_apply --tier S --auto-submit --headless
    
    # Apply to all jobs from a specific company
    uv run python -m src.auto_apply --company "OpenAI" --limit 3
        """
    )
    
    parser.add_argument("--tier", "-t", choices=['S', 'A', 'B', 'C'],
                        help="Filter by priority tier")
    parser.add_argument("--limit", "-l", type=int, default=5,
                        help="Maximum jobs to process (default: 5)")
    parser.add_argument("--job-id", "-j", type=int,
                        help="Apply to specific job ID")
    parser.add_argument("--company", "-c",
                        help="Filter by company name")
    parser.add_argument("--min-score", "-m", type=float,
                        help="Minimum composite score (0-100)")
    parser.add_argument("--auto-submit", "-s", action="store_true",
                        help="Auto-submit applications (default: manual review)")
    parser.add_argument("--headless", action="store_true",
                        help="Run browser in headless mode")
    parser.add_argument("--no-resume", action="store_true",
                        help="Skip resume generation (use existing)")
    parser.add_argument("--dry-run", "-d", action="store_true",
                        help="Preview without actually applying")
    parser.add_argument("--delay", type=int, default=30,
                        help="Seconds between applications (default: 30)")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Enable verbose logging")
    parser.add_argument("--list-manual", action="store_true",
                        help="List jobs flagged as needs_manual and exit")

    args = parser.parse_args()

    # Setup logging
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format='%(asctime)s | %(levelname)-8s | %(message)s',
        datefmt='%H:%M:%S'
    )

    # Ensure schema is current — picks up migration 008 (jb_application_attempts)
    logger.info("🔧 Running migrations...")
    db.run_migrations()

    # List-only mode (no apply)
    if args.list_manual:
        list_needs_manual(limit=args.limit)
        sys.exit(0)

    # Validate arguments
    if not any([args.tier, args.job_id, args.company, args.min_score]):
        logger.error("Must specify at least one filter: --tier, --job-id, --company, or --min-score")
        sys.exit(1)
    
    if args.auto_submit:
        logger.warning("="*60)
        logger.warning("AUTO-SUBMIT ENABLED")
        logger.warning("Applications will be automatically submitted!")
        logger.warning("Press Ctrl+C within 5 seconds to cancel...")
        logger.warning("="*60)
        import time
        time.sleep(5)
    
    if args.dry_run:
        logger.info("DRY RUN MODE - No applications will be submitted")
    
    # Execute
    if args.job_id:
        # Single job
        jobs = get_jobs_to_apply(job_id=args.job_id)
        if not jobs:
            logger.error(f"Job {args.job_id} not found")
            sys.exit(1)
        
        result = apply_to_job(
            job=jobs[0],
            auto_submit=args.auto_submit,
            headless=args.headless,
            generate_resume=not args.no_resume,
            dry_run=args.dry_run
        )
        
        print("\n" + "="*60)
        print("RESULT")
        print("="*60)
        print(json.dumps(result, indent=2, default=str))
        
        sys.exit(0 if result['success'] else 1)
    
    else:
        # Batch mode
        results = batch_apply(
            tier=args.tier,
            limit=args.limit,
            auto_submit=args.auto_submit,
            headless=args.headless,
            delay_between=args.delay
        )
        
        # Save results
        results_file = Path(__file__).parent.parent / "application_results.json"
        with open(results_file, 'w') as f:
            json.dump(results, f, indent=2, default=str)
        
        logger.info(f"Results saved to: {results_file}")
        
        # Exit code based on success
        successful = sum(1 for r in results if r['success'])
        sys.exit(0 if successful > 0 else 1)


if __name__ == "__main__":
    main()
