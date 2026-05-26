-- Migration 004: Resume generation tracking table

CREATE TABLE IF NOT EXISTS jb_generated_resumes (
    id                  SERIAL PRIMARY KEY,

    -- Which job this resume was generated for
    job_id              INT REFERENCES jb_scraped_jobs(id) ON DELETE SET NULL,
    linkedin_job_id     TEXT,
    job_title           TEXT,
    company_name        TEXT,
    job_url             TEXT,
    priority_tier       TEXT,

    -- Generation metadata
    generated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    model_used          TEXT,                        -- gemini-1.5-pro etc

    -- Agent decisions
    selected_projects   JSONB,                       -- list of project names chosen
    skills_reordered    JSONB,                       -- skills array in JD-priority order
    ats_keywords        JSONB,                       -- keywords extracted from JD
    reviewer_notes      TEXT,                        -- visual review agent feedback
    reviewer_passed     BOOLEAN DEFAULT FALSE,

    -- Output files
    typst_source        TEXT,                        -- full .typ file content
    pdf_path            TEXT,                        -- local path to compiled PDF
    pdf_bytes           BYTEA,                       -- PDF binary (optional, for small files)

    -- Scores
    ats_score_estimate  INT,                         -- 0-100 estimated ATS friendliness

    -- Workflow state
    status              TEXT NOT NULL DEFAULT 'generated',
    -- generated | reviewed | applied | rejected
    notes               TEXT,

    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jb_resumes_job_id    ON jb_generated_resumes (job_id);
CREATE INDEX IF NOT EXISTS idx_jb_resumes_tier      ON jb_generated_resumes (priority_tier);
CREATE INDEX IF NOT EXISTS idx_jb_resumes_status    ON jb_generated_resumes (status);
CREATE INDEX IF NOT EXISTS idx_jb_resumes_generated ON jb_generated_resumes (generated_at DESC);

DROP TRIGGER IF EXISTS jb_generated_resumes_updated_at ON jb_generated_resumes;
CREATE TRIGGER jb_generated_resumes_updated_at
    BEFORE UPDATE ON jb_generated_resumes
    FOR EACH ROW EXECUTE FUNCTION jb_set_updated_at();
