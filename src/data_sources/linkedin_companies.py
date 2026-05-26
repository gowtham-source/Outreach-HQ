"""LinkedIn Company Scraper using Apify actor scrapebase/linkedin-company-scraper-actor.

Actor: scrapebase/linkedin-company-scraper-actor
Pricing: $3.99 per 1k results.

Input fields used:
  urls – list of LinkedIn company page URLs (slug format)
        e.g. https://www.linkedin.com/company/google/

Enriches company data for jobs already scraped and stored in jb_scraped_jobs.
Extracts: name, description, industry, size, founded, headquarters, website,
          logo, specialties, employees (preview), posts (recent).
"""

import json
import os
from datetime import datetime
from pathlib import Path

from apify_client import ApifyClient

from ..knowledgebase import ensure_dir
from .. import db

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "companies"


def scrape_linkedin_companies(
    company_urls: list[str] | None = None,
    options: dict | None = None,
) -> list[dict]:
    """Scrape LinkedIn company pages for a list of company URLs.

    If company_urls is None, pulls distinct company_linkedin_url values from
    jb_scraped_jobs that don't yet have a row in jb_scraped_companies.
    """
    options = options or {}

    token = os.getenv("APIFY_TOKEN")
    if not token or token == "your_apify_token_here":
        raise ValueError(
            "Set APIFY_TOKEN in .env. Get yours at https://console.apify.com/settings/integrations"
        )

    client = ApifyClient(token)
    ensure_dir(DATA_DIR)

    # Resolve URLs to scrape
    if not company_urls:
        company_urls = _get_unenriched_company_urls()

    if not company_urls:
        print("ℹ️  No new company URLs to enrich.")
        return []

    # Batch into chunks of 100 to avoid oversized runs
    batch_size = options.get("batch_size", 100)
    all_results: list[dict] = []

    for batch_start in range(0, len(company_urls), batch_size):
        batch = company_urls[batch_start: batch_start + batch_size]
        print(f"🏢 Scraping {len(batch)} company pages (batch {batch_start // batch_size + 1})...")

        run_input = {"urls": batch}

        try:
            run = client.actor("scrapebase/linkedin-company-scraper-actor").call(run_input=run_input)
            dataset_id = (
                run.get("defaultDatasetId") if isinstance(run, dict)
                else getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId", None)
            )
            items = list(client.dataset(dataset_id).iterate_items())

            enriched = []
            for item in items:
                entry = dict(item)
                entry["_scraped_at"] = datetime.now().isoformat()
                enriched.append(entry)

            all_results.extend(enriched)
            print(f"  ✅ {len(enriched)} companies scraped")
        except Exception as e:
            print(f"  ❌ Company scraping failed: {e}")

    if not all_results:
        return []

    # Save locally
    timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    output_file = DATA_DIR / f"companies_{timestamp}.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    latest_file = DATA_DIR / "companies_latest.json"
    with open(latest_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    print(f"\n🏢 Companies total: {len(all_results)}")
    print(f"💾 Saved to: {output_file}")

    # Persist to DB
    try:
        inserted = db.upsert_companies(all_results)
        print(f"🗄️  DB upsert: {inserted} new companies saved (duplicates skipped)")
    except Exception as e:
        print(f"⚠️  DB upsert failed (local file still saved): {e}")

    return all_results


def _get_unenriched_company_urls() -> list[str]:
    """Query DB for company LinkedIn URLs from jobs that aren't yet enriched."""
    try:
        conn = db.get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT DISTINCT j.company_linkedin_url
                    FROM jb_scraped_jobs j
                    LEFT JOIN jb_scraped_companies c
                        ON j.company_linkedin_url = c.linkedin_url
                    WHERE j.company_linkedin_url IS NOT NULL
                      AND c.id IS NULL
                    LIMIT 500
                """)
                rows = cur.fetchall()
                return [r[0] for r in rows if r[0]]
        finally:
            conn.close()
    except Exception as e:
        print(f"⚠️  Could not fetch unenriched company URLs from DB: {e}")
        return []
