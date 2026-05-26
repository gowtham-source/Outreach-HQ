"""Quick DB inspection."""
from src import db

print("\n=== ALL JOBS (any tier) ===")
rows = db.get_scored_jobs(min_tier="C")
print(f"Total: {len(rows)}\n")
for r in rows[:10]:
    print(f"  id={r.get('id')} | tier={r.get('priority_tier')} | score={r.get('composite_score')} | apply_url={'yes' if r.get('apply_url') else 'no'}")
    print(f"     {(r.get('title') or '?')[:80]} @ {r.get('company_name') or '?'}")

print("\n=== Raw jb_scraped_jobs count ===")
conn = db.get_connection()
try:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM jb_scraped_jobs;")
        print(f"jb_scraped_jobs rows: {cur.fetchone()[0]}")
        cur.execute("SELECT COUNT(*) FROM jb_scraped_jobs WHERE composite_score IS NOT NULL;")
        print(f"scored rows: {cur.fetchone()[0]}")
        cur.execute("SELECT id, title, company_name, priority_tier, composite_score, COALESCE(apply_url, job_url) FROM jb_scraped_jobs ORDER BY composite_score DESC NULLS LAST LIMIT 5;")
        print("\nTop 5 rows in jb_scraped_jobs:")
        for row in cur.fetchall():
            print(f"  {row}")
finally:
    conn.close()
