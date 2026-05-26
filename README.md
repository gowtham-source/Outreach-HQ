# Project-Job

Automated job search pipeline — data sources, knowledgebase, and outreach automation for AI/ML engineering roles.

## Structure

```
project-job/
├── knowledgebase/              # Your personal data & search config
│   ├── profile.json            # Personal info, roles, education
│   ├── skills.json             # Granular skills breakdown
│   ├── experience.json         # Work experience details
│   ├── projects_and_research.json  # Projects & research papers
│   ├── meta.json               # Achievements, preferences, themes
│   └── job_search_config.json  # Target roles, locations, priorities
├── src/
│   ├── pipeline.py             # Main orchestrator (CLI entry point)
│   ├── knowledgebase.py        # Knowledgebase loader utilities
│   └── data_sources/
│       ├── linkedin_jobs.py    # Apify LinkedIn Jobs Scraper
│       └── linkedin_people.py  # Apify LinkedIn People Search
├── data/                       # Scraped data (gitignored)
│   ├── jobs/                   # Job listings
│   └── people/                 # People search results
├── requirements.txt
└── .env.example
```

## Setup

1. Create a virtual environment and install dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate   # Linux/Mac
   venv\Scripts\activate      # Windows
   pip install -r requirements.txt
   ```

2. Create `.env` from the example:
   ```bash
   cp .env.example .env
   # Edit .env and add your Apify API token
   ```
   Get your token at: https://console.apify.com/settings/integrations

## Usage

```bash
# Run full pipeline (jobs + people)
python -m src.pipeline

# Only scrape jobs
python -m src.pipeline --jobs

# Only search people
python -m src.pipeline --people

# Explicit full pipeline
python -m src.pipeline --full
```

## Data Sources

### LinkedIn Jobs Scraper
- **Actor:** `sqkHGNG0toRTR3ORV`
- **Docs:** https://console.apify.com/actors/sqkHGNG0toRTR3ORV/information/latest/readme
- Scrapes job listings for each role × location combination
- Results saved to `data/jobs/`

### LinkedIn People Search
- **Actor:** `M2FMdjRVeF1HPGFcc`
- **Docs:** https://console.apify.com/actors/M2FMdjRVeF1HPGFcc/information/latest/readme
- Searches for founders, CTOs, HR leaders, recruiters at target locations
- Results saved to `data/people/`

## Search Configuration

Edit `knowledgebase/job_search_config.json` to customize:
- **Target roles** — AI Engineer, Applied AI, ML Engineer, LLM Engineer, GenAI Engineer
- **Target locations** — Austria, Germany, UK, UAE, Singapore, Malaysia, Netherlands, Switzerland, Sweden, Ireland, Japan, US (lowest priority)
- **People search titles** — founder, co-founder, CTO, VP Engineering, HR, talent, recruiter

## Knowledgebase

The `knowledgebase/` directory contains structured JSON files with your profile data. These are used by the pipeline to:
- Generate targeted search queries
- Enrich scraped data with context
- Power future outreach personalization