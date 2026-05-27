-- Migration 012: Reply classification + application-reply matching
--
-- Extends reply tracker so that incoming mail is:
--   1. Classified (rejection | interview | positive | neutral | auto_reply | out_of_office)
--   2. Matched to BOTH outreach emails AND job applications submitted via auto-apply
--
-- After this migration, the reply tracker can:
--   - Auto-stop follow-ups when a rejection is detected
--   - Surface interview invites in the dashboard
--   - Tie ATS notifications (no-reply@greenhouse.io, etc.) back to the original application

-- ─────────────────────────────────────────────────────────────────────
-- Extend jb_outreach_emails with classification fields
-- ─────────────────────────────────────────────────────────────────────
ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS reply_classification    TEXT;
    -- one of: rejection | interview | positive | neutral | auto_reply | out_of_office | unknown

ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS reply_classified_at     TIMESTAMPTZ;

ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS reply_full_body         TEXT;

ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS reply_subject           TEXT;

ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS reply_classifier_reason TEXT;

CREATE INDEX IF NOT EXISTS idx_outreach_reply_class
    ON jb_outreach_emails (reply_classification)
    WHERE reply_classification IS NOT NULL;

-- ─────────────────────────────────────────────────────────────────────
-- New table: jb_application_replies
-- Captures inbound mail tied to a job application (ATS notifications,
-- recruiter replies, etc.) when we cannot match via Message-Id threading.
-- ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_application_replies (
    id                  SERIAL PRIMARY KEY,

    -- Source linkage (one of these will be populated; both may be)
    application_id      INT REFERENCES jb_application_attempts(id) ON DELETE SET NULL,
    job_id              INT REFERENCES jb_scraped_jobs(id)         ON DELETE SET NULL,
    outreach_id         INT REFERENCES jb_outreach_emails(id)      ON DELETE SET NULL,

    -- Resolved company / role context (denormalised for fast dashboard reads)
    company_name        TEXT,
    job_title           TEXT,

    -- Gmail message
    gmail_message_id    TEXT NOT NULL,
    gmail_thread_id     TEXT,
    from_addr           TEXT,
    subject             TEXT,
    snippet             TEXT,
    body                TEXT,
    received_at         TIMESTAMPTZ NOT NULL,

    -- Classification
    classification      TEXT,            -- rejection|interview|positive|neutral|auto_reply|out_of_office|unknown
    classifier_reason   TEXT,
    classified_at       TIMESTAMPTZ,

    -- How we matched it back to the application
    match_method        TEXT,            -- 'in_reply_to' | 'references' | 'from_domain' | 'subject_company' | 'manual'
    match_confidence    REAL,            -- 0..1 heuristic confidence

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_app_replies_msg
    ON jb_application_replies (gmail_message_id);

CREATE INDEX IF NOT EXISTS idx_app_replies_app
    ON jb_application_replies (application_id);

CREATE INDEX IF NOT EXISTS idx_app_replies_job
    ON jb_application_replies (job_id);

CREATE INDEX IF NOT EXISTS idx_app_replies_class
    ON jb_application_replies (classification, received_at DESC);

DROP TRIGGER IF EXISTS jb_application_replies_updated_at ON jb_application_replies;
CREATE TRIGGER jb_application_replies_updated_at
    BEFORE UPDATE ON jb_application_replies
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();

-- ─────────────────────────────────────────────────────────────────────
-- Extend jb_application_attempts with the rolled-up reply state
-- (latest classification, so a single SELECT shows app-level progress)
-- ─────────────────────────────────────────────────────────────────────
ALTER TABLE jb_application_attempts
    ADD COLUMN IF NOT EXISTS latest_reply_classification TEXT;

ALTER TABLE jb_application_attempts
    ADD COLUMN IF NOT EXISTS latest_reply_at             TIMESTAMPTZ;

ALTER TABLE jb_application_attempts
    ADD COLUMN IF NOT EXISTS reply_count                 INT NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_app_attempts_latest_class
    ON jb_application_attempts (latest_reply_classification)
    WHERE latest_reply_classification IS NOT NULL;
