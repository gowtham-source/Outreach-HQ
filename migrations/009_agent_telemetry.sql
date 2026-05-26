-- Migration 009: Agent telemetry — screenshot path, screenshot count, and
-- solver-escalation tracking. Lets analytics queries answer:
--   - which attempts produced screenshots, and where on disk
--   - which attempts needed the solver, and how many times it had to recover
--
-- All new columns are additive and nullable so old rows remain valid.

ALTER TABLE jb_application_attempts ADD COLUMN IF NOT EXISTS screenshot_dir     TEXT;
ALTER TABLE jb_application_attempts ADD COLUMN IF NOT EXISTS screenshots_taken  INT  DEFAULT 0;
ALTER TABLE jb_application_attempts ADD COLUMN IF NOT EXISTS solver_used        BOOLEAN DEFAULT FALSE;
ALTER TABLE jb_application_attempts ADD COLUMN IF NOT EXISTS solver_invocations INT  DEFAULT 0;
ALTER TABLE jb_application_attempts ADD COLUMN IF NOT EXISTS solver_model       TEXT;

CREATE INDEX IF NOT EXISTS idx_app_attempts_solver_used
    ON jb_application_attempts (solver_used) WHERE solver_used = TRUE;
