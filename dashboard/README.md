# Project-Job dashboard

Pure static frontend (HTML + Tailwind CDN + Alpine.js + Chart.js + Supabase JS).
Reads directly from Postgres — no custom backend API. The Python service
writes to the DB; the dashboard reads.

## One-time setup

1. Edit `dashboard/config.js`:
   - Put your Supabase project URL and **anon key** there.
   - Get them at: https://supabase.com/dashboard/project/<your-project>/settings/api

2. Enable Row Level Security and grant read access to the anon role on
   the `jb_*` tables — at minimum:
   - `jb_scraped_jobs`
   - `jb_generated_resumes`
   - `jb_outreach_emails`
   - `jb_linkedin_notes`
   - `jb_token_usage`
   - `v_jb_dashboard_stats`
   - `v_jb_token_costs_daily`

   Quick policy template (run in Supabase SQL editor):

   ```sql
   ALTER TABLE jb_scraped_jobs ENABLE ROW LEVEL SECURITY;
   CREATE POLICY "read_all" ON jb_scraped_jobs FOR SELECT TO anon USING (true);

   -- The dashboard also updates these columns from the UI:
   --   apply_status, applied_at_manual, user_notes, pinned, reply_status
   CREATE POLICY "update_status" ON jb_scraped_jobs FOR UPDATE TO anon
     USING (true) WITH CHECK (true);

   -- Repeat for the other tables (read-only is fine for them):
   ALTER TABLE jb_generated_resumes ENABLE ROW LEVEL SECURITY;
   CREATE POLICY "read_all" ON jb_generated_resumes FOR SELECT TO anon USING (true);
   ALTER TABLE jb_outreach_emails ENABLE ROW LEVEL SECURITY;
   CREATE POLICY "read_all" ON jb_outreach_emails FOR SELECT TO anon USING (true);
   ALTER TABLE jb_linkedin_notes ENABLE ROW LEVEL SECURITY;
   CREATE POLICY "read_all" ON jb_linkedin_notes FOR SELECT TO anon USING (true);
   CREATE POLICY "update_status" ON jb_linkedin_notes FOR UPDATE TO anon
     USING (true) WITH CHECK (true);
   ALTER TABLE jb_token_usage ENABLE ROW LEVEL SECURITY;
   CREATE POLICY "read_all" ON jb_token_usage FOR SELECT TO anon USING (true);
   ```

   For a personal-use-only deployment behind a tunnel, you can also disable
   RLS entirely — but at that point, swap the anon key for a per-user secret
   and gate the dashboard behind basic auth at the tunnel layer.

## Run

```bash
# Start the static server (also resolves resume_id → on-disk PDFs)
uv run python -m dashboard.server

# Open http://localhost:8765/
```

The service (`uv run python -m src.service`) writes to the same Postgres.
Refresh the dashboard to see new runs.

## Pages

| URL                    | What it shows                                                  |
|------------------------|----------------------------------------------------------------|
| `/`                    | Overview · stat cards, funnel, tier mix, activity chart, costs |
| `/applications.html`   | Job applications table · click-to-open dialog · mark applied   |
| `/outreach.html`       | Sent emails · subject preview · reply tracking                 |
| `/linkedin.html`       | LinkedIn notes · copy-paste + open profile                     |
| `/costs.html`          | Token usage charts · cost per model/task/job · recent calls    |

## How status changes propagate

When you change apply_status to "Applied" from the dashboard:
1. The dropdown calls `supabase.from('jb_scraped_jobs').update(...)` directly.
2. `applied_at_manual = NOW()` is set so the Overview funnel updates.
3. Reply tracker (`src/reply_tracker.py`, runs every 4h via `--watch`) starts
   watching that company's email thread.
4. If a reply comes in, `reply_status` flips to `replied|rejected|interview|offer`
   and the row's status badge updates on next dashboard refresh.
