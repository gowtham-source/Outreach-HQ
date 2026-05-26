-- Migration 003: Add priority scoring columns to jb_scraped_jobs

ALTER TABLE jb_scraped_jobs
    ADD COLUMN IF NOT EXISTS score_role        INT,
    ADD COLUMN IF NOT EXISTS score_country     INT,
    ADD COLUMN IF NOT EXISTS score_salary      INT,
    ADD COLUMN IF NOT EXISTS score_company     INT,
    ADD COLUMN IF NOT EXISTS score_experience  INT,
    ADD COLUMN IF NOT EXISTS composite_score   INT,
    ADD COLUMN IF NOT EXISTS priority_tier     TEXT,  -- S | A | B | C | Skip
    ADD COLUMN IF NOT EXISTS force_override    TEXT,  -- S | Skip | NULL
    ADD COLUMN IF NOT EXISTS scored_at         TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_tier  ON jb_scraped_jobs (priority_tier);
CREATE INDEX IF NOT EXISTS idx_jb_scraped_jobs_score ON jb_scraped_jobs (composite_score DESC NULLS LAST);
