-- Migration 006: Outreach follow-up tracking, persona, Gmail thread linkage,
-- and a new LinkedIn-note channel for when no email is found.

-- ─────────────────────────────────────────────────────────────────────
-- Extend jb_outreach_emails
-- ─────────────────────────────────────────────────────────────────────
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS channel              TEXT NOT NULL DEFAULT 'email';
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS recipient_persona    TEXT;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS personalization      TEXT;

-- Gmail tracking — message-id + thread-id used by reply_tracker.py
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS gmail_message_id     TEXT;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS gmail_thread_id      TEXT;

-- Outreach lifecycle (separate from `status` which is delivery success)
-- sent | followed_up | replied | ghosted | dry_run
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS outreach_status      TEXT NOT NULL DEFAULT 'sent';

ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS followup_count       INT  NOT NULL DEFAULT 0;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS last_followup_at     TIMESTAMPTZ;

ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS reply_received       BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS reply_received_at    TIMESTAMPTZ;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS reply_snippet        TEXT;
ALTER TABLE jb_outreach_emails ADD COLUMN IF NOT EXISTS reply_from           TEXT;

CREATE INDEX IF NOT EXISTS idx_outreach_message_id     ON jb_outreach_emails (gmail_message_id);
CREATE INDEX IF NOT EXISTS idx_outreach_thread_id      ON jb_outreach_emails (gmail_thread_id);
CREATE INDEX IF NOT EXISTS idx_outreach_lifecycle      ON jb_outreach_emails (outreach_status, sent_at);

-- ─────────────────────────────────────────────────────────────────────
-- New table: jb_linkedin_notes
-- For decision-makers whose email we couldn't reveal — system generates
-- a 300-char connection note and stores it for manual sending from a
-- daily digest.
-- ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_linkedin_notes (
    id                      SERIAL PRIMARY KEY,

    -- Source job context
    job_id                  INTEGER REFERENCES jb_scraped_jobs(id) ON DELETE SET NULL,
    company_name            TEXT,
    company_linkedin_url    TEXT,

    -- Recipient
    recipient_name          TEXT NOT NULL,
    recipient_title         TEXT,
    recipient_linkedin_url  TEXT NOT NULL,
    recipient_persona       TEXT,                 -- founder | cto | hr | other

    -- The generated message
    note_text               TEXT NOT NULL,        -- ≤300 chars (LinkedIn limit)
    personalization         TEXT,                 -- the per-contact opening line
    pitch_summary           TEXT,

    -- Lifecycle
    status                  TEXT NOT NULL DEFAULT 'pending',
    -- pending | sent | replied | ghosted | skipped
    generated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at                 TIMESTAMPTZ,
    replied_at              TIMESTAMPTZ,
    reply_snippet           TEXT,

    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_linkedin_notes_dedup
    ON jb_linkedin_notes (recipient_linkedin_url);

CREATE INDEX IF NOT EXISTS idx_linkedin_notes_status
    ON jb_linkedin_notes (status, generated_at DESC);

DROP TRIGGER IF EXISTS jb_linkedin_notes_updated_at ON jb_linkedin_notes;
CREATE TRIGGER jb_linkedin_notes_updated_at
    BEFORE UPDATE ON jb_linkedin_notes
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();

-- ─────────────────────────────────────────────────────────────────────
-- Reply tracker run log
-- ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS jb_reply_tracker_runs (
    id                  SERIAL PRIMARY KEY,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ,
    threads_scanned     INT DEFAULT 0,
    replies_matched     INT DEFAULT 0,
    new_replies         INT DEFAULT 0,
    errors              JSONB
);
