# Project-Job dashboard

Next.js 14 (App Router) · TypeScript · Tailwind · Supabase JS · Chart.js · Tabler Icons.

**Architecture:** the dashboard is its own self-contained Next app. It reads
directly from Postgres via `@supabase/supabase-js` — there's no custom
backend API in the middle. The Python service writes; the dashboard reads.

The single exception is `app/api/resumes/[id]/route.ts`, which serves the
locally-generated resume PDFs to the browser. That's a Next API route
that reads the file off disk (or `pdf_bytes` as fallback) and pipes it back
as `application/pdf`.

## Setup

```bash
cd dashboard
cp .env.local.example .env.local
# Edit .env.local — put your Supabase URL + anon key in there.

# (Linux/Mac)  npm install
# (Windows)    npm install --legacy-peer-deps   # if peerDeps complain
npm install

npm run dev
# → http://localhost:3000
```

## Supabase RLS

If RLS is on for the `jb_*` tables, grant `anon` SELECT on:

- `jb_scraped_jobs`, `jb_generated_resumes`, `jb_outreach_emails`,
  `jb_linkedin_notes`, `jb_token_usage`
- `v_jb_dashboard_stats`, `v_jb_token_costs_daily`

And UPDATE on the columns the dashboard mutates:

- `jb_scraped_jobs.apply_status`, `applied_at_manual`, `user_notes`, `pinned`
- `jb_linkedin_notes.note_status`

Template:

```sql
ALTER TABLE jb_scraped_jobs ENABLE ROW LEVEL SECURITY;
CREATE POLICY "anon_select" ON jb_scraped_jobs FOR SELECT TO anon USING (true);
CREATE POLICY "anon_update_user_cols" ON jb_scraped_jobs FOR UPDATE TO anon
  USING (true) WITH CHECK (true);

ALTER TABLE jb_generated_resumes ENABLE ROW LEVEL SECURITY;
CREATE POLICY "anon_select" ON jb_generated_resumes FOR SELECT TO anon USING (true);

ALTER TABLE jb_outreach_emails ENABLE ROW LEVEL SECURITY;
CREATE POLICY "anon_select" ON jb_outreach_emails FOR SELECT TO anon USING (true);

ALTER TABLE jb_linkedin_notes ENABLE ROW LEVEL SECURITY;
CREATE POLICY "anon_select" ON jb_linkedin_notes FOR SELECT TO anon USING (true);
CREATE POLICY "anon_update_note_status" ON jb_linkedin_notes FOR UPDATE TO anon
  USING (true) WITH CHECK (true);

ALTER TABLE jb_token_usage ENABLE ROW LEVEL SECURITY;
CREATE POLICY "anon_select" ON jb_token_usage FOR SELECT TO anon USING (true);
```

For personal-use localhost (no internet exposure), it's also fine to leave
RLS off entirely.

## Pages

| Route             | What                                                           |
|-------------------|----------------------------------------------------------------|
| `/`               | Overview · KPI strip, activity line, tier donut, country bars, channel mix, funnel, recent + follow-ups |
| `/applications`   | The work surface · filterable table → click any row → dialog with JD, resume preview, status dropdown that writes back |
| `/outreach`       | Sent emails · subject, persona, reply tracking, body in dialog |
| `/linkedin`       | LinkedIn note drafts · big "Copy + open profile" CTA that auto-marks sent |
| `/costs`          | Per-call token + cost analytics — by task, by model, recent calls table |

## Docker (later)

The Next app is a single process that talks to Supabase over HTTPS, so it
containerises trivially:

```dockerfile
FROM node:22-alpine
WORKDIR /app
COPY package.json package-lock.json* ./
RUN npm ci
COPY . .
RUN npm run build
EXPOSE 3000
CMD ["npm", "run", "start"]
```

The Python service runs as a separate container — they don't need to
talk to each other; they both talk to Supabase.

## Design language

Warm editorial cream — `#FAF8F4` canvas, `#3D2E1E` ink, sand/tan accents,
muted semantic colours (green, blue, red). 0.5px hairlines everywhere
instead of 1px borders. No glassmorphism, no dark mode, no gradients on
text. Mirrors the look you screenshotted from the outreach analytics mock.
