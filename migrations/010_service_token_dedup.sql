-- ───────────────────────────────────────────────────────────────────────
-- Migration 010 — Service-mode plumbing
-- ───────────────────────────────────────────────────────────────────────
-- Adds:
--   • jb_token_usage         — per-call LLM token + cost tracking
--   • jb_service_runs        — service lifecycle log (start, end, summary)
--   • jb_recipient_index     — single source of truth for "have we ever
--                              contacted this person/company/job?"
--   • Several status / dedup columns on existing tables
-- ───────────────────────────────────────────────────────────────────────

-- ── Token usage (analytics + cost tracking) ────────────────────────────
CREATE TABLE IF NOT EXISTS jb_token_usage (
    id              BIGSERIAL PRIMARY KEY,
    occurred_at     TIMESTAMP NOT NULL DEFAULT NOW(),
    service_run_id  BIGINT,                                 -- FK to jb_service_runs (nullable)
    task            VARCHAR(64) NOT NULL,                   -- e.g. 'resume.write', 'outreach.research', 'browser.plan'
    sub_task        VARCHAR(120),                           -- arbitrary tag for grouping ('step_5_review', etc.)
    model           VARCHAR(120) NOT NULL,                  -- 'gemini-2.5-flash-lite', etc.
    provider        VARCHAR(40)  NOT NULL DEFAULT 'google',
    input_tokens    INTEGER NOT NULL DEFAULT 0,
    output_tokens   INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens INTEGER DEFAULT 0,                     -- "thinking" tokens (Gemini 2.5+)
    cached_tokens   INTEGER DEFAULT 0,
    cost_usd        NUMERIC(12, 6) NOT NULL DEFAULT 0,      -- precomputed at log time
    latency_ms      INTEGER,
    job_id          INTEGER,                                -- FK-ish to jb_scraped_jobs (nullable)
    resume_id       INTEGER,
    outreach_id     INTEGER,
    attempt_id      INTEGER,
    error           TEXT,                                   -- if the call failed
    request_summary TEXT,                                   -- 1-line summary, never the full prompt
    metadata        JSONB
);
CREATE INDEX IF NOT EXISTS idx_jb_token_usage_occurred  ON jb_token_usage (occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_jb_token_usage_task      ON jb_token_usage (task);
CREATE INDEX IF NOT EXISTS idx_jb_token_usage_model     ON jb_token_usage (model);
CREATE INDEX IF NOT EXISTS idx_jb_token_usage_job       ON jb_token_usage (job_id);


-- ── Service-run log ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_service_runs (
    id              BIGSERIAL PRIMARY KEY,
    started_at      TIMESTAMP NOT NULL DEFAULT NOW(),
    completed_at    TIMESTAMP,
    status          VARCHAR(32) NOT NULL DEFAULT 'running', -- running | succeeded | failed | crashed
    mode            VARCHAR(32) NOT NULL DEFAULT 'service', -- service | once | resume_only | outreach_only
    config          JSONB,
    summary         JSONB,                                  -- final stats: jobs_scraped, resumes_ok, etc.
    error           TEXT
);
CREATE INDEX IF NOT EXISTS idx_jb_service_runs_started  ON jb_service_runs (started_at DESC);


-- ── Recipient index — one row per "person we've ever contacted" ────────
-- Email is primary key when known; falls back to linkedin_url; falls back to
-- a normalized name+company combo.
CREATE TABLE IF NOT EXISTS jb_recipient_index (
    id                  BIGSERIAL PRIMARY KEY,
    fingerprint         VARCHAR(160) NOT NULL UNIQUE,       -- lowered email OR linkedin OR name|company
    email               VARCHAR(255),
    linkedin_url        VARCHAR(500),
    person_name         VARCHAR(255),
    company_name        VARCHAR(255),
    first_contacted_at  TIMESTAMP NOT NULL DEFAULT NOW(),
    last_contacted_at   TIMESTAMP NOT NULL DEFAULT NOW(),
    channels            TEXT[] DEFAULT ARRAY[]::TEXT[],     -- email, linkedin, ...
    contact_count       INTEGER NOT NULL DEFAULT 1,
    notes               TEXT
);
CREATE INDEX IF NOT EXISTS idx_jb_recipient_email     ON jb_recipient_index (email);
CREATE INDEX IF NOT EXISTS idx_jb_recipient_linkedin  ON jb_recipient_index (linkedin_url);


-- ── jb_scraped_jobs — service & manual-apply columns ───────────────────
ALTER TABLE jb_scraped_jobs
    ADD COLUMN IF NOT EXISTS service_processed_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS resume_status        VARCHAR(32) DEFAULT 'pending',
                                                        -- pending | generating | ready | failed | skipped
    ADD COLUMN IF NOT EXISTS resume_attempt_count INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS resume_id            INTEGER,           -- FK to jb_generated_resumes
    ADD COLUMN IF NOT EXISTS apply_path           VARCHAR(32),       -- auto | manual | outreach_only
    ADD COLUMN IF NOT EXISTS apply_status         VARCHAR(32) DEFAULT 'pending',
                                                        -- pending | queued | applied | rejected | ghosted | withdrawn
    ADD COLUMN IF NOT EXISTS applied_at_manual    TIMESTAMP,
    ADD COLUMN IF NOT EXISTS reply_status         VARCHAR(32),
                                                        -- replied | rejected | interview | offer | no_reply
    ADD COLUMN IF NOT EXISTS reply_at             TIMESTAMP,
    ADD COLUMN IF NOT EXISTS user_notes           TEXT,
    ADD COLUMN IF NOT EXISTS pinned               BOOLEAN DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS hidden               BOOLEAN DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS dedup_fingerprint    VARCHAR(200);

CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_resume_status ON jb_scraped_jobs (resume_status);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_apply_status  ON jb_scraped_jobs (apply_status);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_dedup         ON jb_scraped_jobs (dedup_fingerprint);


-- ── jb_outreach_emails — dedup fingerprint ─────────────────────────────
ALTER TABLE jb_outreach_emails
    ADD COLUMN IF NOT EXISTS recipient_fingerprint VARCHAR(160),
    ADD COLUMN IF NOT EXISTS service_run_id        BIGINT;

CREATE INDEX IF NOT EXISTS idx_jb_outreach_recipient_fp ON jb_outreach_emails (recipient_fingerprint);


-- ── jb_linkedin_notes — dedup fingerprint ──────────────────────────────
ALTER TABLE jb_linkedin_notes
    ADD COLUMN IF NOT EXISTS recipient_fingerprint VARCHAR(160),
    ADD COLUMN IF NOT EXISTS service_run_id        BIGINT;

CREATE INDEX IF NOT EXISTS idx_jb_linkedin_notes_recipient_fp ON jb_linkedin_notes (recipient_fingerprint);


-- ── jb_generated_resumes — repair telemetry ────────────────────────────
ALTER TABLE jb_generated_resumes
    ADD COLUMN IF NOT EXISTS repair_attempts INTEGER DEFAULT 0,
    ADD COLUMN IF NOT EXISTS repair_log      TEXT,                  -- newline-joined repair history
    ADD COLUMN IF NOT EXISTS final_status    VARCHAR(32) DEFAULT 'ready';
                                                        -- ready | failed_repair | needs_manual_edit


-- ── Analytics-friendly views ───────────────────────────────────────────

-- v_jb_dashboard_stats: row-of-counts for the overview dashboard
CREATE OR REPLACE VIEW v_jb_dashboard_stats AS
SELECT
    (SELECT COUNT(*) FROM jb_scraped_jobs)                                  AS jobs_total,
    (SELECT COUNT(*) FROM jb_scraped_jobs WHERE priority_tier IN ('S','A')) AS jobs_high_priority,
    (SELECT COUNT(*) FROM jb_scraped_jobs WHERE resume_status = 'ready')    AS resumes_ready,
    (SELECT COUNT(*) FROM jb_scraped_jobs WHERE resume_status = 'failed')   AS resumes_failed,
    (SELECT COUNT(*) FROM jb_scraped_jobs WHERE apply_status   = 'applied') AS applications_sent,
    (SELECT COUNT(*) FROM jb_scraped_jobs WHERE apply_status   = 'pending') AS applications_pending,
    (SELECT COUNT(*) FROM jb_outreach_emails)                               AS outreach_emails_total,
    (SELECT COUNT(*) FROM jb_outreach_emails WHERE reply_received)          AS outreach_replies,
    (SELECT COUNT(*) FROM jb_linkedin_notes)                                AS linkedin_notes_total,
    (SELECT COALESCE(SUM(cost_usd), 0)::NUMERIC(12,4) FROM jb_token_usage)  AS total_cost_usd,
    (SELECT COALESCE(SUM(input_tokens + output_tokens), 0) FROM jb_token_usage) AS total_tokens;

-- v_jb_token_costs_daily: time-series for cost chart
CREATE OR REPLACE VIEW v_jb_token_costs_daily AS
SELECT
    DATE_TRUNC('day', occurred_at) AS day,
    model,
    task,
    SUM(input_tokens)                    AS input_tokens,
    SUM(output_tokens)                   AS output_tokens,
    SUM(input_tokens + output_tokens)    AS total_tokens,
    SUM(cost_usd)::NUMERIC(12, 4)        AS cost_usd,
    COUNT(*)                             AS calls
FROM jb_token_usage
GROUP BY 1, 2, 3
ORDER BY 1 DESC;
