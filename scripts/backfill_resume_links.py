"""One-shot backfill: link existing jb_generated_resumes rows to jb_scraped_jobs.

For every resume in jb_generated_resumes that has a linkedin_job_id (or job_url)
matching a scraped job, this script sets:
  jb_scraped_jobs.resume_id     = jb_generated_resumes.id
  jb_scraped_jobs.resume_status = 'ready'

Matching priority:
  1. jb_generated_resumes.linkedin_job_id → jb_scraped_jobs.linkedin_job_id
  2. jb_generated_resumes.job_url         → jb_scraped_jobs.job_url  (fallback)

Only updates rows where resume_id IS NULL (won't overwrite already-linked jobs).
For jobs with multiple resumes the most-recently-inserted one wins (MAX id).

Run once:
  uv run python scripts/backfill_resume_links.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from src import db  # noqa: E402


BACKFILL_SQL = """
WITH best_resume AS (
    -- For each scraped job, pick the highest (most recent) resume id
    -- matched first by linkedin_job_id, then by job_url.
    SELECT DISTINCT ON (j.id)
           j.id           AS job_id,
           r.id           AS resume_id,
           r.pdf_bytes IS NOT NULL AS has_pdf
      FROM jb_scraped_jobs     j
      JOIN jb_generated_resumes r
        ON (
               r.linkedin_job_id IS NOT NULL
           AND r.linkedin_job_id::text = REPLACE(j.linkedin_job_id::text, 'li:', '')
        )
        OR (
               r.linkedin_job_id IS NULL
           AND r.job_url IS NOT NULL
           AND r.job_url = j.job_url
        )
     WHERE j.resume_id IS NULL          -- only unlinked jobs
     ORDER BY j.id, r.id DESC           -- prefer newest resume
)
UPDATE jb_scraped_jobs js
   SET resume_id     = br.resume_id,
       resume_status = CASE WHEN br.has_pdf THEN 'ready' ELSE 'generated' END,
       service_processed_at = COALESCE(service_processed_at, NOW())
  FROM best_resume br
 WHERE js.id = br.job_id
RETURNING js.id, js.title, br.resume_id, js.resume_status;
"""


def main():
    conn = db.get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(BACKFILL_SQL)
                rows = cur.fetchall()
    finally:
        conn.close()

    if not rows:
        print("✅ Nothing to backfill — all jobs already linked (or no matching resumes).")
        return

    print(f"✅ Backfilled {len(rows)} job(s):\n")
    for job_id, title, resume_id, status in rows:
        print(f"  job {job_id:>5} | resume {resume_id:>5} | {status:<10} | {title}")


if __name__ == "__main__":
    main()
