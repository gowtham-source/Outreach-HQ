"""LinkedIn Jobs Scraper using Apify actor harvestapi/linkedin-job-search.

Actor: harvestapi/linkedin-job-search
Docs: https://console.apify.com/actors/zn01OAlzP853oqn4Z/input
Pricing: $1 per 1k jobs.

Input fields used:
  queries        – list of job title search strings (supports boolean)
  locations      – list of location strings (use "United Kingdom" not "UK")
  workplaceType  – Remote | Hybrid | On-site
  employmentType – Full-time | Part-time | Contract
  experienceLevel – Entry Level | Mid Level | Senior Level
  postedLimit    – Past 24 hours | Past Week | Past Month
  maxItems       – max jobs per query (0 = all available)
"""

import json
import os
from datetime import datetime
from pathlib import Path

from apify_client import ApifyClient

from ..knowledgebase import get_job_search_config, ensure_dir
from .. import db

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "jobs"

# Map our location names to LinkedIn-friendly strings
_LOCATION_MAP = {
    "UK": "United Kingdom",
    "UAE": "United Arab Emirates",
    "US": "United States",
}


def scrape_linkedin_jobs(options: dict | None = None) -> list[dict]:
    """Scrape LinkedIn job listings via harvestapi/linkedin-job-search.

    Runs one actor call per location with all role keywords batched together,
    which is cheaper and faster than one call per role×location.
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
    roles = options.get("roles", config["target_roles"])
    max_items = options.get("max_items", 50)
    # harvestapi enums (current schema):
    #   postedLimit:     "1h" | "24h" | "week" | "month"   (string)
    #   workplaceType:   ["remote" | "hybrid" | "office"]  (array)
    #   employmentType:  ["full-time" | "part-time" | "contract" | "internship" | "temporary"]
    #   experienceLevel: ["internship" | "entry" | "associate" | "mid-senior" | "director" | "executive"]
    posted_limit     = options.get("posted_limit",     "month")
    workplace_type   = options.get("workplace_type",   None)
    employment_type  = options.get("employment_type",  ["full-time"])
    experience_level = options.get("experience_level", ["mid-senior"])

    ensure_dir(DATA_DIR)

    all_results: list[dict] = []

    for location in locations:
        raw_location = location["country"]
        li_location = _LOCATION_MAP.get(raw_location, raw_location)

        # Collect first keyword from every role as the query list
        queries = [role["keywords"][0] for role in roles]
        print(f'🔍 Scraping LinkedIn jobs in {raw_location} ({len(queries)} role queries)...')

        # harvestapi/linkedin-job-search current schema:
        #   - jobTitles (renamed from "queries"), locations: arrays
        #   - postedLimit: scalar string
        #   - workplaceType / employmentType / experienceLevel: arrays of enum strings
        def _as_list(v):
            if v is None or v == "":
                return None
            return v if isinstance(v, list) else [v]

        run_input = {
            "jobTitles": queries,
            "locations": [li_location],
            "maxItems": max_items,
        }
        if posted_limit:
            run_input["postedLimit"] = posted_limit  # scalar string
        if _as_list(employment_type):
            run_input["employmentType"] = _as_list(employment_type)
        if _as_list(experience_level):
            run_input["experienceLevel"] = _as_list(experience_level)
        if _as_list(workplace_type):
            run_input["workplaceType"] = _as_list(workplace_type)

        try:
            run = client.actor("harvestapi/linkedin-job-search").call(run_input=run_input)
            dataset_id = (
                run.get("defaultDatasetId") if isinstance(run, dict)
                else getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId", None)
            )
            items = list(client.dataset(dataset_id).iterate_items())

            enriched = []
            for item in items:
                entry = dict(item)
                entry["_source"] = "linkedin"
                entry["_search_location"] = raw_location
                entry["_location_priority"] = location["priority"]
                entry["_role_priority"] = 1
                entry["_scraped_at"] = datetime.now().isoformat()
                # Attach the matched keyword from the item if available
                raw_query = entry.get("query") or {}
                entry["_search_keyword"] = (
                    raw_query.get("search") if isinstance(raw_query, dict) else raw_query
                ) or queries[0]
                enriched.append(entry)

            all_results.extend(enriched)
            print(f'  ✅ {len(enriched)} jobs found in {raw_location}')
        except Exception as e:
            print(f'  ❌ Error scraping jobs in {raw_location}: {e}')

    # Save locally
    timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    output_file = DATA_DIR / f"linkedin_jobs_{timestamp}.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    latest_file = DATA_DIR / "linkedin_jobs_latest.json"
    with open(latest_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    print(f"\n📊 LinkedIn jobs total: {len(all_results)}")
    print(f"💾 Saved to: {output_file}")

    # Persist to DB
    try:
        inserted = db.upsert_jobs(all_results)
        print(f"🗄️  DB upsert: {inserted} new jobs saved (duplicates skipped)")
    except Exception as e:
        print(f"⚠️  DB upsert failed (local file still saved): {e}")

    return all_results