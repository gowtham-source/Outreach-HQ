-- Job Search Pipeline Tables
-- Prefixed with jb_ to avoid conflicts with existing Hiringday tables

-- ─────────────────────────────────────────
-- Scraped job listings from LinkedIn
-- ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_scraped_jobs (
    id                  SERIAL PRIMARY KEY,

    -- Dedup key: LinkedIn job ID from Apify output
    linkedin_job_id     TEXT UNIQUE,

    -- Core job fields
    title               TEXT,
    company_name        TEXT,
    company_linkedin_url TEXT,
    company_logo        TEXT,
    location            TEXT,
    job_url             TEXT,
    apply_url           TEXT,
    description         TEXT,
    description_html    TEXT,

    -- Metadata from LinkedIn
    employment_type     TEXT,          -- Full-time, Part-time, Contract
    seniority_level     TEXT,          -- Mid-Senior level, etc.
    job_function        TEXT,
    industries          TEXT,
    salary              TEXT,
    posted_at           TIMESTAMPTZ,
    applicant_count     INT,

    -- Pipeline metadata
    search_keyword      TEXT,
    search_location     TEXT,
    location_priority   INT,
    role_priority       INT,
    scraped_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Workflow state
    status              TEXT NOT NULL DEFAULT 'new',
    -- new | reviewed | applied | contacted | rejected | irrelevant
    notes               TEXT,
    applied_at          TIMESTAMPTZ,

    -- Full raw payload from Apify (for forward compatibility)
    raw_data            JSONB,

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_status         ON jb_scraped_jobs (status);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_search_location ON jb_scraped_jobs (search_location);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_company        ON jb_scraped_jobs (company_name);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_scraped_at     ON jb_scraped_jobs (scraped_at DESC);


-- ─────────────────────────────────────────
-- Scraped people (founders, recruiters, etc.)
-- ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_scraped_people (
    id                  SERIAL PRIMARY KEY,

    -- Dedup key: LinkedIn profile URL
    linkedin_url        TEXT UNIQUE,
    public_identifier   TEXT,

    -- Core person fields
    first_name          TEXT,
    last_name           TEXT,
    full_name           TEXT,
    headline            TEXT,
    location            TEXT,
    profile_photo       TEXT,

    -- Role context
    current_company     TEXT,
    current_position    TEXT,

    -- Contact/reach
    email               TEXT,
    open_to_connect     BOOLEAN,

    -- Pipeline metadata
    search_title        TEXT,          -- The title we searched for (founder, CTO, etc.)
    search_location     TEXT,
    location_priority   INT,
    scraped_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Workflow state
    status              TEXT NOT NULL DEFAULT 'new',
    -- new | messaged | replied | connected | not_relevant
    notes               TEXT,
    messaged_at         TIMESTAMPTZ,

    -- Full raw payload from Apify
    raw_data            JSONB,

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jb_scraped_people_status         ON jb_scraped_people (status);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_people_search_title   ON jb_scraped_people (search_title);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_people_search_location ON jb_scraped_people (search_location);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_people_scraped_at     ON jb_scraped_people (scraped_at DESC);


-- ─────────────────────────────────────────
-- Pipeline run log
-- ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_pipeline_runs (
    id              SERIAL PRIMARY KEY,
    mode            TEXT NOT NULL,          -- full | jobs | people
    started_at      TIMESTAMPTZ NOT NULL,
    completed_at    TIMESTAMPTZ,
    jobs_scraped    INT DEFAULT 0,
    people_found    INT DEFAULT 0,
    errors          JSONB,
    summary         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);


-- ─────────────────────────────────────────
-- Auto-update updated_at trigger
-- ─────────────────────────────────────────
CREATE OR REPLACE FUNCTION jb_set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS jb_scraped_jobs_updated_at ON jb_scraped_jobs;
CREATE TRIGGER jb_scraped_jobs_updated_at
    BEFORE UPDATE ON jb_scraped_jobs
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();

DROP TRIGGER IF EXISTS jb_scraped_people_updated_at ON jb_scraped_people;
CREATE TRIGGER jb_scraped_people_updated_at
    BEFORE UPDATE ON jb_scraped_people
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();
