-- Migration 007: extend company research cache with grounded fields used by
-- the new short-form pitch generator (domain, specific_observation, growth_stage,
-- key_differentiator). Older rows will simply have these as NULL until the next
-- research run refreshes them.

ALTER TABLE jb_company_research_cache ADD COLUMN IF NOT EXISTS domain                TEXT;
ALTER TABLE jb_company_research_cache ADD COLUMN IF NOT EXISTS specific_observation  TEXT;
ALTER TABLE jb_company_research_cache ADD COLUMN IF NOT EXISTS growth_stage          TEXT;
ALTER TABLE jb_company_research_cache ADD COLUMN IF NOT EXISTS key_differentiator    TEXT;
