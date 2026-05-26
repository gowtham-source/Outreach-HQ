-- Migration 008: Application Attempt Analytics
-- Stores one row per browser-agent run with deep failure forensics so we can
-- see WHERE and WHY auto-apply got stuck on each job.

CREATE TABLE IF NOT EXISTS jb_application_attempts (
    id                  SERIAL PRIMARY KEY,

    -- Link to source job
    job_id              INT REFERENCES jb_scraped_jobs(id) ON DELETE SET NULL,
    linkedin_job_id     TEXT,
    job_title           TEXT,
    company_name        TEXT,
    job_url             TEXT,

    -- Resume used for this attempt
    resume_id           INT REFERENCES jb_generated_resumes(id) ON DELETE SET NULL,
    resume_path         TEXT,

    -- Outcome (mutually exclusive)
    --   submitted     → application sent
    --   review_ready  → form filled, stopped at review (auto_submit=false)
    --   needs_manual  → agent hit unseen REQUIRED data it can't fill
    --   failed        → navigation / login / timeout / unhandled exception
    status              TEXT NOT NULL,
    success             BOOLEAN NOT NULL DEFAULT FALSE,

    -- Failure forensics (filled when status IN ('needs_manual', 'failed'))
    failure_stage       TEXT,
    -- e.g. navigate | login | form_fill | upload | demographics |
    --      eeo | submit | timeout | unknown_field | captcha | unhandled
    failure_reason      TEXT,
    failed_field        TEXT,                 -- which form field caused the stop
    unseen_data_type    TEXT,
    -- e.g. profile_photo | identity_doc | video_intro | portfolio_pdf |
    --      custom_assessment | security_check | reference_contact |
    --      salary_slip | essay_long_form | captcha
    was_required        BOOLEAN,
    needs_manual        BOOLEAN NOT NULL DEFAULT FALSE,

    -- Optional fields skipped (so we can audit if the skip was right)
    optional_fields_skipped JSONB,

    -- Execution metadata
    steps_taken         INT,
    max_steps           INT,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ,
    duration_seconds    INT,

    -- LLM provider
    llm_provider        TEXT,                 -- 'anthropic' | 'google'
    llm_model           TEXT,                 -- 'claude-haiku-4-5-20251001'
    auto_submit         BOOLEAN,

    -- Negotiation context
    salary_offered      TEXT,

    -- Raw artifacts for debugging
    final_result        TEXT,                 -- the agent's done-text
    agent_history       JSONB,                -- truncated step log (urls + actions)
    errors              JSONB,
    last_url            TEXT,                 -- URL when the agent stopped

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_app_attempts_job
    ON jb_application_attempts (job_id);
CREATE INDEX IF NOT EXISTS idx_app_attempts_status
    ON jb_application_attempts (status, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_app_attempts_needs_manual
    ON jb_application_attempts (needs_manual) WHERE needs_manual = TRUE;
CREATE INDEX IF NOT EXISTS idx_app_attempts_failure_stage
    ON jb_application_attempts (failure_stage) WHERE failure_stage IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_app_attempts_unseen
    ON jb_application_attempts (unseen_data_type) WHERE unseen_data_type IS NOT NULL;

DROP TRIGGER IF EXISTS jb_application_attempts_updated_at ON jb_application_attempts;
CREATE TRIGGER jb_application_attempts_updated_at
    BEFORE UPDATE ON jb_application_attempts
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();

-- Add the 'needs_manual' status to jb_scraped_jobs lifecycle so a quick query
-- can list "applications that need a human" without joining the new table.
ALTER TABLE jb_scraped_jobs ADD COLUMN IF NOT EXISTS needs_manual_apply BOOLEAN DEFAULT FALSE;
CREATE INDEX IF NOT EXISTS idx_jb_jobs_needs_manual
    ON jb_scraped_jobs (needs_manual_apply) WHERE needs_manual_apply = TRUE;
