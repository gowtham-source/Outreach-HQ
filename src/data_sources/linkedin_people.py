"""LinkedIn People Search using Apify actor harvestapi/linkedin-profile-search.

Actor: harvestapi/linkedin-profile-search
Docs: https://console.apify.com/actors/M2FMdjRVeF1HPGFcc/information/latest/readme
Pricing: Pay per result.

Input fields used:
  currentJobTitles  – list of job title strings to filter by
  locationName      – location string (city, country)
  startPage         – pagination start (1-based)
  takePages         – number of pages to scrape per run
  profileScraperMode – "Full" to get complete profile data incl. experience, skills

Searches for: founder, co-founder, CTO, VP Engineering, HR, talent, recruiter
at target locations (priority 1 & 2 only to control cost).
"""

import json
import os
from datetime import datetime
from pathlib import Path

from apify_client import ApifyClient

from ..knowledgebase import get_job_search_config, ensure_dir
from .. import db

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "people"

_LOCATION_MAP = {
    "UK": "United Kingdom",
    "UAE": "United Arab Emirates",
    "US": "United States",
}


def search_linkedin_people(options: dict | None = None) -> list[dict]:
    """Search LinkedIn for people matching target titles at target locations.

    Runs one actor call per location with all titles batched in currentJobTitles,
    using profileScraperMode=Full to get complete personal info + experience.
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
    titles = options.get("titles", config["people_search_titles"])
    take_pages = options.get("take_pages", 2)          # pages per location (10 results/page)
    profile_mode = options.get("profile_mode", "Full") # Full = complete profile incl. experience

    # Only search priority 1 & 2 locations to keep costs in check
    target_locations = [l for l in locations if l["priority"] <= 2]

    ensure_dir(DATA_DIR)

    all_results: list[dict] = []

    for location in target_locations:
        raw_location = location["country"]
        li_location = _LOCATION_MAP.get(raw_location, raw_location)

        print(f'🔍 Searching LinkedIn people in {raw_location} ({len(titles)} title filters)...')

        run_input = {
            "currentJobTitles": titles,
            "locationName": li_location,
            "startPage": 1,
            "takePages": take_pages,
            "profileScraperMode": profile_mode,
        }

        try:
            run = client.actor("harvestapi/linkedin-profile-search").call(run_input=run_input)
            dataset_id = (
                run.get("defaultDatasetId") if isinstance(run, dict)
                else getattr(run, "default_dataset_id", None) or getattr(run, "defaultDatasetId", None)
            )
            items = list(client.dataset(dataset_id).iterate_items())

            enriched = []
            for item in items:
                entry = dict(item)
                entry["_search_title"] = _infer_matched_title(item, titles)
                entry["_search_location"] = raw_location
                entry["_location_priority"] = location["priority"]
                entry["_scraped_at"] = datetime.now().isoformat()
                enriched.append(entry)

            all_results.extend(enriched)
            print(f'  ✅ {len(enriched)} people found in {raw_location}')
        except Exception as e:
            print(f'  ❌ Error searching people in {raw_location}: {e}')

    # Save locally
    timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
    output_file = DATA_DIR / f"people_{timestamp}.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    latest_file = DATA_DIR / "people_latest.json"
    with open(latest_file, "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    print(f"\n📊 LinkedIn people total: {len(all_results)}")
    print(f"💾 Saved to: {output_file}")

    # Persist to DB
    try:
        inserted = db.upsert_people(all_results)
        print(f"🗄️  DB upsert: {inserted} new people saved (duplicates skipped)")
    except Exception as e:
        print(f"⚠️  DB upsert failed (local file still saved): {e}")

    return all_results


def _infer_matched_title(item: dict, titles: list[str]) -> str:
    """Best-effort match of the person's headline/position to our searched titles."""
    headline = (item.get("headline") or "").lower()
    position = ""
    exp = item.get("experience") or []
    if exp:
        current = next(
            (e for e in exp if not e.get("endDate") or e.get("endDate", {}).get("text") == "Present"),
            exp[0] if exp else None,
        )
        if current:
            position = (current.get("position") or current.get("title") or "").lower()

    combined = f"{headline} {position}"
    for title in titles:
        if title.lower() in combined:
            return title
    return titles[0] if titles else ""