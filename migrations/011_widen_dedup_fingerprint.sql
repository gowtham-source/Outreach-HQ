-- Migration 011: widen dedup_fingerprint from VARCHAR(200) to TEXT
-- Old fingerprints stored full URLs which could exceed 200 chars.
-- New format hashes the URL/key to a fixed-length sha256 prefix (<= 72 chars).
-- We NULL out existing fingerprints so they get recomputed on the next service run.

ALTER TABLE jb_scraped_jobs
    ALTER COLUMN dedup_fingerprint TYPE TEXT;

-- Clear stale fingerprints so they get recomputed with the new hash format.
UPDATE jb_scraped_jobs SET dedup_fingerprint = NULL;
