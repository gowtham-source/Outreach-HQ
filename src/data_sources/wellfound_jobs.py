"""Wellfound (AngelList) Jobs Scraper using Apify actor clearpath/wellfound-api-ppe.

Actor: clearpath/wellfound-api-ppe
Pricing: $3.49 per 1k jobs.

Input fields used:
  urls          – list of Wellfound role/location URLs to scrape
  pageLimit     – max pages per URL (0 = unlimited)
  onlyRemoteJobs – filter remote only
  sortBy        – "LAST_POSTED" (default) | "RELEVANCE"

Wellfound URL patterns:
  Role search:    https://wellfound.com/role/r/ai-engineer
  Location+role:  https://wellfound.com/role/l/machine-learning-engineer/germany
  Location:       https://wellfound.com/location/germany
"""

import json
import os
from datetime import datetime
from pathlib import Path

from apify_client import ApifyClient

from ..knowledgebase import get_job_search_config, ensure_dir
from .. import db

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "jobs"

# Wellfound role slugs for our target roles
_ROLE_SLUGS = [
    "ai-engineer",
    "machine-learning-engineer",
    "generative-ai",
    "artificial-intelligence-engineer",
    "nlp-engineer",
]

# Wellfound location slugs for our target locations (only ones with good Wellfound presence)
_LOCATION_SLUGS = {
    "Germany": "germany",
    "UK": "united-kingdom",
    "UAE": "united-arab-emirates",
    "Singapore": "singapore",
    "Netherlands": "netherlands",
    "Switzerland": "switzerland",
    "Sweden": "sweden",
    "Ireland": "ireland",
    "US": "united-states",
}


def scrape_wellfound_jobs(options: dict | None = None) -> list[dict]:
    """Scrape Wellfound job listings for AI/ML roles at target locations.

    Builds role×location URL combinations from config and scrapes them.
    """
    options = options or {}

    token = os.getenv("APIFY_TOKEN")
    if not token or token == "your_apify_token_here":
        raise ValueError(
            "Set APIFY_TOKEN in .env. Get yours at https://console.apify.com/settings/integrations"
        )

    config = get_job_search_config()
    client = ApifyClient(token)

    locations = options.get("locations", config["target_locations"])
    page_limit = options.get("page_limit", 3)
    only_remote = options.get("only_remote", False)
    custom_urls = options.get("urls")

    ensure_dir(DATA_DIR)

    # Build URLs: role/location combinations for locations that have a slug
    if custom_urls:
        urls_to_scrape = [{"url": u, "location": "custom", "priority": 1} for u in custom_urls]
    else:
        urls_to_scrape = []
        for location in locations:
            country = location["country"]
            loc_slug = _LOCATION_SLUGS.get(country)
            if not loc_slug:
                continue
            for role_slug in _ROLE_SLUGS:
                urls_to_scrape.append({
                    "url": f"https://wellfound.com/role/l/{role_slug}/{loc_slug}",
                    "location": country,
                    "priority": location["priority"],
                    "role_slug": role_slug,
                })

    if not urls_to_scrape:
        print("⚠️  No Wellfound URLs to scrape (no matching location slugs)")
        return []

    print(f"🔍 Scraping Wellfound: {len(urls_to_scrape)} role×location URLs...")

    run_input = {
        "urls": [u["url"] for u in urls_to_scrape],
        "pageLimit": page_limit,
        "onlyRemoteJobs": only_remote,
        "sortBy": "LAST_POSTED",
    }

    all_results: list[dict] = []

    try:
        run = client.actor("clearpath/wellfound-api-ppe").call(run_input=run_input)
        dataset_id = (
            run.get("defaultDatasetId") if isinstance(run, dict)
            else getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId", None)
        )
        items = list(client.dataset(dataset_id).iterate_items())

        # Build a URL→metadata lookup for enrichment
        url_meta = {u["url"]: u for u in urls_to_scrape}

        for item in items:
            entry = dict(item)
            source_url = entry.get("source_url") or entry.get("url", "")
            meta = url_meta.get(source_url, {})
            entry["_source"] = "wellfound"
            entry["_search_location"] = meta.get("location", "")
            entry["_location_priority"] = meta.get("priority", 2)
            entry["_role_priority"] = 1
            entry["_search_keyword"] = (
                entry.get("primary_role_title")
                or meta.get("role_slug", "").replace("-", " ").title()
            )
            entry["_scraped_at"] = datetime.now().isoformat()
            all_results.append(entry)

        print(f"  ✅ {len(all_results)} Wellfound jobs found")
    except Exception as e:
        print(f"  ❌ Wellfound scraping failed: {e}")

    # Save locally
    timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    output_file = DATA_DIR / f"wellfound_jobs_{timestamp}.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    latest_file = DATA_DIR / "wellfound_jobs_latest.json"
    with open(latest_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    print(f"\n📊 Wellfound jobs total: {len(all_results)}")
    print(f"💾 Saved to: {output_file}")

    # Persist to DB
    try:
        inserted = db.upsert_jobs(all_results)
        print(f"🗄️  DB upsert: {inserted} new Wellfound jobs saved (duplicates skipped)")
    except Exception as e:
        print(f"⚠️  DB upsert failed (local file still saved): {e}")

    return all_results
