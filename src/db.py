"""Database module — Supabase/PostgreSQL connection and upsert helpers for the job search pipeline."""

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg2
import psycopg2.extras

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def get_connection():
    """Return a psycopg2 connection using env vars.

    Prefers SUPABASE_DB_URL if set (must be a valid DSN string with URL-encoded
    special chars in the password). Falls back to individual SUPABASE_* vars
    which are passed as keyword args to avoid URL-encoding issues.
    """
    url = os.getenv("SUPABASE_DB_URL")
    if url:
        return psycopg2.connect(url)

    password = os.getenv("SUPABASE_PASSWORD")
    if not password:
        raise ValueError("Set SUPABASE_DB_URL or SUPABASE_PASSWORD in .env")

    return psycopg2.connect(
        host=os.getenv("SUPABASE_DB_HOST", "db.jjrvnjioggrpzamspvub.supabase.co"),
        port=int(os.getenv("SUPABASE_DB_PORT", "5432")),
        dbname=os.getenv("SUPABASE_DB_NAME", "postgres"),
        user=os.getenv("SUPABASE_DB_USER", "postgres"),
        password=password,
        sslmode="require",
        connect_timeout=15,
    )


def run_migrations():
    """Run all SQL migration files in order if not already applied."""
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                # Ensure migration tracking table exists
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS jb_migrations (
                        filename TEXT PRIMARY KEY,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                """)

                migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
                for filepath in migration_files:
                    filename = filepath.name
                    cur.execute(
                        "SELECT 1 FROM jb_migrations WHERE filename = %s",
                        (filename,),
                    )
                    if cur.fetchone():
                        print(f"  ⏭  Migration already applied: {filename}")
                        continue

                    print(f"  🔧 Applying migration: {filename}")
                    sql = filepath.read_text(encoding="utf-8")
                    cur.execute(sql)
                    cur.execute(
                        "INSERT INTO jb_migrations (filename) VALUES (%s)",
                        (filename,),
                    )
                    print(f"  ✅ Applied: {filename}")
    finally:
        conn.close()


# ─────────────────────────────────────────
# Jobs
# ─────────────────────────────────────────

def upsert_jobs(jobs: list[dict]) -> int:
    """Insert or update scraped job records. Returns count of new rows inserted.

    Handles both LinkedIn (harvestapi/linkedin-job-search) and Wellfound
    (clearpath/wellfound-api-ppe) output schemas via _normalize_job().
    """
    if not jobs:
        return 0

    conn = get_connection()
    inserted = 0
    try:
        with conn:
            with conn.cursor() as cur:
                for job in jobs:
                    normalized = _normalize_job(job)
                    if not normalized["dedup_key"]:
                        continue  # skip rows we can't dedup

                    cur.execute(
                        """
                        INSERT INTO jb_scraped_jobs (
                            linkedin_job_id, source, title, company_name,
                            company_linkedin_url, company_logo, location,
                            job_url, apply_url, description, description_html,
                            employment_type, seniority_level, job_function,
                            industries, salary, posted_at, applicant_count,
                            search_keyword, search_location, location_priority,
                            role_priority, scraped_at, raw_data
                        ) VALUES (
                            %(dedup_key)s, %(source)s, %(title)s, %(company_name)s,
                            %(company_linkedin_url)s, %(company_logo)s, %(location)s,
                            %(job_url)s, %(apply_url)s, %(description)s,
                            %(description_html)s, %(employment_type)s,
                            %(seniority_level)s, %(job_function)s, %(industries)s,
                            %(salary)s, %(posted_at)s, %(applicant_count)s,
                            %(search_keyword)s, %(search_location)s,
                            %(location_priority)s, %(role_priority)s,
                            %(scraped_at)s, %(raw_data)s
                        )
                        ON CONFLICT (linkedin_job_id) DO UPDATE SET
                            title               = EXCLUDED.title,
                            company_name        = EXCLUDED.company_name,
                            location            = EXCLUDED.location,
                            job_url             = EXCLUDED.job_url,
                            description         = EXCLUDED.description,
                            applicant_count     = EXCLUDED.applicant_count,
                            salary              = EXCLUDED.salary,
                            raw_data            = EXCLUDED.raw_data,
                            updated_at          = NOW()
                        """,
                        normalized,
                    )
                    if cur.rowcount > 0:
                        inserted += 1
    finally:
        conn.close()

    return inserted


def _normalize_job(job: dict) -> dict:
    """Normalize a raw job dict from any source into DB column values."""
    source = job.get("_source", "linkedin")

    # ── LinkedIn (harvestapi) ──────────────────────────────────────────
    if source == "linkedin":
        raw_id = job.get("id") or job.get("jobId") or job.get("linkedin_job_id")
        dedup_key = f"li:{raw_id}" if raw_id else None

        company = job.get("company") or {}
        company_name = (
            company.get("name") if isinstance(company, dict) else None
        ) or job.get("companyName")
        company_li_url = (
            company.get("linkedinUrl") if isinstance(company, dict) else None
        ) or job.get("companyLinkedinUrl")
        company_logo = (
            company.get("logo") if isinstance(company, dict) else None
        ) or job.get("companyLogo")

        loc = job.get("location") or {}
        location_str = (
            loc.get("linkedinText") if isinstance(loc, dict) else loc
        ) or ""

        salary_raw = job.get("salary") or {}
        salary_str = (
            salary_raw.get("text") if isinstance(salary_raw, dict) else str(salary_raw)
        ) if salary_raw else None

        apply_url = (
            (job.get("applyMethod") or {}).get("companyApplyUrl")
            or job.get("easyApplyUrl")
            or job.get("linkedinUrl")
        )
        job_functions = job.get("jobFunctions") or []
        job_function = ", ".join(job_functions) if job_functions else None

        return {
            "dedup_key":            dedup_key,
            "source":               "linkedin",
            "title":                job.get("title"),
            "company_name":         company_name,
            "company_linkedin_url": company_li_url,
            "company_logo":         company_logo,
            "location":             location_str,
            "job_url":              job.get("linkedinUrl"),
            "apply_url":            apply_url,
            "description":          job.get("descriptionText"),
            "description_html":     job.get("descriptionHtml"),
            "employment_type":      job.get("employmentType"),
            "seniority_level":      job.get("seniorityLevel"),
            "job_function":         job_function,
            "industries":           _join_list(job.get("industries")),
            "salary":               salary_str,
            "posted_at":            _parse_dt(job.get("postedDate") or job.get("postedAt")),
            "applicant_count":      _safe_int(job.get("applicants")),
            "search_keyword":       job.get("_search_keyword"),
            "search_location":      job.get("_search_location"),
            "location_priority":    job.get("_location_priority"),
            "role_priority":        job.get("_role_priority"),
            "scraped_at":           job.get("_scraped_at") or datetime.now().isoformat(),
            "raw_data":             json.dumps(job),
        }

    # ── Wellfound (clearpath) ──────────────────────────────────────────
    else:
        raw_id = job.get("id") or job.get("slug")
        dedup_key = f"wf:{raw_id}" if raw_id else None

        sal = job.get("base_salary") or {}
        salary_str = None
        if sal:
            mn = sal.get("min_value")
            mx = sal.get("max_value")
            cur_ = sal.get("currency", "")
            if mn or mx:
                salary_str = f"{mn or ''} - {mx or ''} {cur_}".strip()

        locations = job.get("location_names") or []
        location_str = ", ".join(locations) if locations else ""

        return {
            "dedup_key":            dedup_key,
            "source":               "wellfound",
            "title":                job.get("title"),
            "company_name":         job.get("company_name"),
            "company_linkedin_url": None,
            "company_logo":         job.get("company_logo_url"),
            "location":             location_str,
            "job_url":              job.get("url"),
            "apply_url":            job.get("url"),
            "description":          job.get("description"),
            "description_html":     job.get("description_html"),
            "employment_type":      job.get("job_type"),
            "seniority_level":      job.get("seniority_level"),
            "job_function":         job.get("primary_role_title"),
            "industries":           None,
            "salary":               salary_str,
            "posted_at":            _parse_dt(job.get("live_start_at_readable") or job.get("live_start_at")),
            "applicant_count":      None,
            "search_keyword":       job.get("_search_keyword"),
            "search_location":      job.get("_search_location"),
            "location_priority":    job.get("_location_priority"),
            "role_priority":        job.get("_role_priority"),
            "scraped_at":           job.get("_scraped_at") or datetime.now().isoformat(),
            "raw_data":             json.dumps(job),
        }


# ─────────────────────────────────────────
# People
# ─────────────────────────────────────────

def upsert_people(people: list[dict]) -> int:
    """Insert or update scraped people records. Returns count of new rows inserted."""
    if not people:
        return 0

    conn = get_connection()
    inserted = 0
    try:
        with conn:
            with conn.cursor() as cur:
                for person in people:
                    linkedin_url = (
                        person.get("linkedinUrl")
                        or person.get("profileUrl")
                        or person.get("linkedin_url")
                    )
                    first = person.get("firstName") or person.get("first_name", "")
                    last = person.get("lastName") or person.get("last_name", "")
                    full_name = (
                        person.get("fullName")
                        or person.get("name")
                        or f"{first} {last}".strip()
                    )

                    # Current position from experience list
                    current_company = None
                    current_position = None
                    exp = person.get("experience") or []
                    if exp:
                        current = next(
                            (e for e in exp if not e.get("endDate") or e.get("endDate", {}).get("text") == "Present"),
                            exp[0] if exp else None,
                        )
                        if current:
                            current_company = current.get("companyName")
                            current_position = current.get("position") or current.get("title")

                    cur.execute(
                        """
                        INSERT INTO jb_scraped_people (
                            linkedin_url, public_identifier, first_name, last_name,
                            full_name, headline, location, profile_photo,
                            current_company, current_position, email, open_to_connect,
                            search_title, search_location, location_priority,
                            scraped_at, raw_data
                        ) VALUES (
                            %(linkedin_url)s, %(public_identifier)s,
                            %(first_name)s, %(last_name)s, %(full_name)s,
                            %(headline)s, %(location)s, %(profile_photo)s,
                            %(current_company)s, %(current_position)s,
                            %(email)s, %(open_to_connect)s,
                            %(search_title)s, %(search_location)s,
                            %(location_priority)s, %(scraped_at)s, %(raw_data)s
                        )
                        ON CONFLICT (linkedin_url) DO UPDATE SET
                            headline            = EXCLUDED.headline,
                            current_company     = EXCLUDED.current_company,
                            current_position    = EXCLUDED.current_position,
                            profile_photo       = EXCLUDED.profile_photo,
                            raw_data            = EXCLUDED.raw_data,
                            updated_at          = NOW()
                        """,
                        {
                            "linkedin_url":       linkedin_url,
                            "public_identifier":  person.get("publicIdentifier"),
                            "first_name":         first or None,
                            "last_name":          last or None,
                            "full_name":          full_name or None,
                            "headline":           person.get("headline"),
                            "location":           _extract_location(person.get("location")),
                            "profile_photo":      person.get("photo") or person.get("profilePhoto"),
                            "current_company":    current_company,
                            "current_position":   current_position,
                            "email":              person.get("email"),
                            "open_to_connect":    person.get("openToWork") or person.get("open_to_connect"),
                            "search_title":       person.get("_search_title"),
                            "search_location":    person.get("_search_location"),
                            "location_priority":  person.get("_location_priority"),
                            "scraped_at":         person.get("_scraped_at") or datetime.now().isoformat(),
                            "raw_data":           json.dumps(person),
                        },
                    )
                    if cur.rowcount > 0:
                        inserted += 1
    finally:
        conn.close()

    return inserted


# ─────────────────────────────────────────
# Pipeline run log
# ─────────────────────────────────────────

def log_pipeline_run(
    mode: str,
    started_at: datetime,
    completed_at: datetime | None,
    jobs_scraped: int = 0,
    people_found: int = 0,
    errors: list | None = None,
    summary: dict | None = None,
) -> int:
    """Insert a pipeline run log entry. Returns the new run ID."""
    conn = get_connection()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jb_pipeline_runs
                        (mode, started_at, completed_at, jobs_scraped, people_found, errors, summary)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        mode,
                        started_at,
                        completed_at,
                        jobs_scraped,
                        people_found,
                        json.dumps(errors or []),
                        json.dumps(summary or {}),
                    ),
                )
                run_id = cur.fetchone()[0]
    finally:
        conn.close()
    return run_id


# ─────────────────────────────────────────
# Job Scoring
# ─────────────────────────────────────────

def save_scores(scored_jobs: list) -> int:
    """Persist scoring results for a list of ScoredJob objects.

    Updates score_role, score_country, score_salary, score_company,
    score_experience, composite_score, priority_tier, force_override,
    and scored_at on matching rows in jb_scraped_jobs (matched by linkedin_job_id).

    Returns count of rows updated.
    """
    if not scored_jobs:
        return 0

    conn = get_connection()
    updated = 0
    try:
        with conn:
            with conn.cursor() as cur:
                for sj in scored_jobs:
                    # ScoredJob carries the original job dict
                    job = sj.job
                    dedup_key = (
                        job.get("_dedup_key")
                        or job.get("linkedin_job_id")
                    )
                    if not dedup_key:
                        # Reconstruct dedup key the same way upsert_jobs does
                        raw_id = job.get("id") or job.get("jobId")
                        src = job.get("_source", "linkedin")
                        prefix = "wf" if src == "wellfound" else "li"
                        dedup_key = f"{prefix}:{raw_id}" if raw_id else None

                    if not dedup_key:
                        continue

                    db_dict = sj.to_db_dict()
                    cur.execute(
                        """
                        UPDATE jb_scraped_jobs SET
                            score_role       = %(score_role)s,
                            score_country    = %(score_country)s,
                            score_salary     = %(score_salary)s,
                            score_company    = %(score_company)s,
                            score_experience = %(score_experience)s,
                            composite_score  = %(composite_score)s,
                            priority_tier    = %(priority_tier)s,
                            force_override   = %(force_override)s,
                            scored_at        = NOW(),
                            updated_at       = NOW()
                        WHERE linkedin_job_id = %(dedup_key)s
                        """,
                        {**db_dict, "dedup_key": str(dedup_key)},
                    )
                    if cur.rowcount > 0:
                        updated += 1
    finally:
        conn.close()

    return updated


def get_scored_jobs(min_tier: str = "B") -> list[dict]:
    """Fetch jobs from DB that meet or exceed the given priority tier.

    Used to drive Phase 2 (people) and Phase 3 (companies) when running
    in incremental / tier-gated mode.

    Returns list of raw row dicts.
    """
    tier_order = ["S", "A", "B", "C", "Skip"]
    cutoff_idx = tier_order.index(min_tier)
    qualifying = tier_order[:cutoff_idx + 1]
    placeholders = ",".join(["%s"] * len(qualifying))

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, linkedin_job_id, title, company_name,
                       company_linkedin_url, location, job_url,
                       priority_tier, composite_score, source, description
                FROM jb_scraped_jobs
                WHERE priority_tier IN ({placeholders})
                ORDER BY composite_score DESC NULLS LAST
                """,
                qualifying,
            )
            cols = [desc[0] for desc in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()


# ─────────────────────────────────────────
# Companies
# ─────────────────────────────────────────

def upsert_companies(companies: list[dict]) -> int:
    """Insert or update scraped company records. Returns count of new rows inserted."""
    if not companies:
        return 0

    conn = get_connection()
    inserted = 0
    try:
        with conn:
            with conn.cursor() as cur:
                for company in companies:
                    linkedin_url = (
                        company.get("inputUrl")
                        or company.get("linkedinUrl")
                        or company.get("linkedin_url")
                    )
                    if not linkedin_url:
                        continue

                    # Normalize URL: strip trailing slash and tracking params
                    linkedin_url = linkedin_url.split("?")[0].rstrip("/")

                    loc = company.get("location") or {}
                    hq_parts = [
                        loc.get("city"), loc.get("state"), loc.get("country")
                    ] if isinstance(loc, dict) else []
                    headquarters = ", ".join(p for p in hq_parts if p) or company.get("headquarters")

                    cur.execute(
                        """
                        INSERT INTO jb_scraped_companies (
                            linkedin_url, universal_name, name, description, tagline,
                            industry, company_type, company_size, employee_count,
                            founded_year, headquarters, locations, website, logo_url,
                            follower_count, specialties, similar_pages,
                            employees_preview, recent_posts, scraped_at, raw_data
                        ) VALUES (
                            %(linkedin_url)s, %(universal_name)s, %(name)s,
                            %(description)s, %(tagline)s, %(industry)s,
                            %(company_type)s, %(company_size)s, %(employee_count)s,
                            %(founded_year)s, %(headquarters)s, %(locations)s,
                            %(website)s, %(logo_url)s, %(follower_count)s,
                            %(specialties)s, %(similar_pages)s,
                            %(employees_preview)s, %(recent_posts)s,
                            %(scraped_at)s, %(raw_data)s
                        )
                        ON CONFLICT (linkedin_url) DO UPDATE SET
                            name              = EXCLUDED.name,
                            description       = EXCLUDED.description,
                            employee_count    = EXCLUDED.employee_count,
                            follower_count    = EXCLUDED.follower_count,
                            website           = EXCLUDED.website,
                            logo_url          = EXCLUDED.logo_url,
                            recent_posts      = EXCLUDED.recent_posts,
                            raw_data          = EXCLUDED.raw_data,
                            updated_at        = NOW()
                        """,
                        {
                            "linkedin_url":      linkedin_url,
                            "universal_name":    company.get("universalName"),
                            "name":              company.get("name"),
                            "description":       company.get("description"),
                            "tagline":           company.get("slogan") or company.get("tagline"),
                            "industry":          company.get("industry"),
                            "company_type":      company.get("type"),
                            "company_size":      company.get("size"),
                            "employee_count":    _safe_int(company.get("employeeCount")),
                            "founded_year":      _safe_int(company.get("founded")),
                            "headquarters":      headquarters,
                            "locations":         json.dumps(company.get("locations") or []),
                            "website":           company.get("website"),
                            "logo_url":          company.get("logo"),
                            "follower_count":    _safe_int(company.get("followerCount")),
                            "specialties":       json.dumps(company.get("specialties") or []),
                            "similar_pages":     json.dumps(company.get("similarPages") or []),
                            "employees_preview": json.dumps(company.get("employees") or []),
                            "recent_posts":      json.dumps(company.get("posts") or []),
                            "scraped_at":        company.get("_scraped_at") or datetime.now().isoformat(),
                            "raw_data":          json.dumps(company),
                        },
                    )
                    if cur.rowcount > 0:
                        inserted += 1
    finally:
        conn.close()

    return inserted


# ─────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────

def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        from dateutil import parser as dtparser
        return dtparser.parse(str(value))
    except Exception:
        return None


def _safe_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        # Handle strings like "200+ applicants"
        digits = "".join(c for c in str(value) if c.isdigit())
        return int(digits) if digits else None
    except (ValueError, TypeError):
        return None


def _join_list(value: Any) -> str | None:
    """Convert a list to a comma-separated string, or pass through strings."""
    if not value:
        return None
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if v)
    return str(value)


def _extract_location(loc: Any) -> str | None:
    """Handles both string and nested location dict from Apify output."""
    if not loc:
        return None
    if isinstance(loc, str):
        return loc
    if isinstance(loc, dict):
        return (
            loc.get("linkedinText")
            or loc.get("text")
            or loc.get("city")
        )
    return str(loc)
