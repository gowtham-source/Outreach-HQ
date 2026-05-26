-- Outreach emails sent to company decision-makers
CREATE TABLE IF NOT EXISTS jb_outreach_emails (
    id              SERIAL PRIMARY KEY,
    job_id          INTEGER REFERENCES jb_scraped_jobs(id) ON DELETE SET NULL,
    company_name    TEXT,
    company_linkedin_url TEXT,
    recipient_name  TEXT NOT NULL,
    recipient_title TEXT,
    recipient_linkedin_url TEXT,
    recipient_email TEXT NOT NULL,
    email_subject   TEXT NOT NULL,
    email_body      TEXT NOT NULL,
    pitch_summary   TEXT,              -- short summary of the value-prop pitched
    status          TEXT NOT NULL DEFAULT 'sent',  -- sent | failed | bounced
    error_message   TEXT,
    sent_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Index for dedup: don't email the same person for the same company twice
CREATE UNIQUE INDEX IF NOT EXISTS idx_outreach_dedup
    ON jb_outreach_emails (recipient_email, company_linkedin_url);

-- Cache for company research to avoid re-running Apify
-- (separate from jb_scraped_companies which stores raw LinkedIn data;
--  this stores the Gemini-analysed product/background summary)
CREATE TABLE IF NOT EXISTS jb_company_research_cache (
    id              SERIAL PRIMARY KEY,
    company_linkedin_url TEXT UNIQUE NOT NULL,
    company_name    TEXT,
    website         TEXT,
    product_summary TEXT,              -- Gemini-generated analysis
    tech_stack      TEXT,              -- inferred tech stack
    pain_points     TEXT,              -- identified areas for improvement
    raw_company_data JSONB,           -- scraped company data snapshot
    researched_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
