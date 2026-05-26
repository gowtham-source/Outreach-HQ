"""Pipeline orchestrator — runs data source scrapers and saves results.

Phase flow:
    1a  LinkedIn Jobs scraping
    1b  Wellfound Jobs scraping
    1c  Job Priority Scoring  → gates Phases 2-5 (only S/A/B jobs proceed)
    2   LinkedIn People Search   (targeted at companies from scored jobs)
    3   LinkedIn Company Enrichment   (only companies from S/A/B jobs)
    4   Resume Generation        (Gemini + Typst, per qualifying job)
    5   Auto-Apply via browser-use (Gemini-driven form fill + submit)
    6   Founder Outreach         (research company → find founder email → pitch → send)

Usage:
    python -m src.pipeline                 # Full pipeline (phases 1-3)
    python -m src.pipeline --jobs          # Jobs scraping + scoring only
    python -m src.pipeline --score         # Score jobs already in DB
    python -m src.pipeline --people        # People search only (uses DB scored jobs)
    python -m src.pipeline --companies     # Company enrichment only
    python -m src.pipeline --full          # Explicit phases 1-3
    python -m src.pipeline --apply         # Full flow including resume + auto-apply (phases 1-5)
    python -m src.pipeline --outreach      # Outreach only: research + pitch + email founders (S/A tier)
    python -m src.pipeline --test          # E2E smoke test: scrape 2 jobs, score, resume, apply (no submit)
"""

import asyncio
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

from .knowledgebase import get_all_knowledge, ensure_dir
from .data_sources.linkedin_jobs import scrape_linkedin_jobs
from .data_sources.linkedin_people import search_linkedin_people
from .data_sources.wellfound_jobs import scrape_wellfound_jobs
from .data_sources.linkedin_companies import scrape_linkedin_companies
from .job_scorer import score_jobs, filter_for_next_stage, print_score_summary, ScoredJob
from .outreach import run_outreach
from . import db

load_dotenv()

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def run_pipeline(
    mode: str = "full",
    *,
    max_jobs_per_query: int | None = None,
    apply_limit: int | None = None,
    apply_auto_submit: bool = False,
    apply_headless: bool = False,
    min_apply_tier: str = "B",
) -> dict:
    """Run the data source pipeline.

    Args:
        mode: Pipeline mode — full / jobs / score / people / companies / apply / test
        max_jobs_per_query: Cap on jobs per scraper query (test mode → 2)
        apply_limit: Max jobs to actually apply to (None = all qualifying)
        apply_auto_submit: Whether the apply agent should click Submit (False = stop at review)
        apply_headless: Run browser headless during apply (default visible for debugging)
        min_apply_tier: Lowest priority tier eligible for apply phase (default 'B')
    """
    print("🚀 Project-Job Pipeline Starting...\n")
    print(f"   Mode: {mode}")
    if max_jobs_per_query is not None:
        print(f"   Job cap per query: {max_jobs_per_query}")
    if mode in ("apply", "test"):
        print(f"   Apply phase: auto_submit={apply_auto_submit}, "
              f"headless={apply_headless}, min_tier={min_apply_tier}, "
              f"limit={apply_limit or 'all'}")
    print()

    # Ensure DB tables exist
    print("🗄️  Running DB migrations...")
    try:
        db.run_migrations()
        print("✅ DB ready\n")
    except Exception as e:
        print(f"⚠️  DB migration failed (pipeline will still run, DB save may fail): {e}\n")

    knowledge = get_all_knowledge()
    config = knowledge["job_search_config"]
    print(f"📋 Loaded knowledgebase for: {knowledge['profile']['personal']['full_name']}")
    print(f"🎯 Target roles: {', '.join(r['title'] for r in config['target_roles'])}")
    print(f"🌍 Target locations: {', '.join(l['country'] for l in config['target_locations'])}\n")

    results = {
        "started_at": datetime.now().isoformat(),
        "mode": mode,
        "linkedin_jobs": None,
        "wellfound_jobs": None,
        "scored_jobs": None,
        "people": None,
        "companies": None,
        "resumes": None,
        "applications": None,
        "outreach": None,
    }

    # Modes that include scrape + score
    scrape_modes = ("full", "jobs", "apply", "test")
    score_modes  = ("full", "jobs", "score", "apply", "test")

    scraper_options = {}
    if max_jobs_per_query is not None:
        scraper_options["max_items"] = max_jobs_per_query

    # Test mode: restrict to one location so the smoke test stays cheap+fast
    if mode == "test":
        try:
            test_loc = next((l for l in config["target_locations"] if l["country"].lower() == "austria"), None) \
                       or config["target_locations"][0]
            scraper_options["locations"] = [test_loc]
            print(f"   [test] Restricted scrape to single location: {test_loc['country']}\n")
        except Exception:
            pass

    # Phase 1a: LinkedIn Jobs
    if mode in scrape_modes:
        print("═" * 40)
        print("📊 PHASE 1a: LinkedIn Jobs Scraping")
        print("═" * 40 + "\n")
        try:
            results["linkedin_jobs"] = scrape_linkedin_jobs(options=scraper_options)
        except Exception as e:
            print(f"❌ LinkedIn jobs scraping failed: {e}")
            results["linkedin_jobs"] = {"error": str(e)}

    # Phase 1b: Wellfound Jobs (skip in test mode to keep it fast & avoid double cost)
    if mode in scrape_modes and mode != "test":
        print("\n" + "═" * 40)
        print("🚀 PHASE 1b: Wellfound Jobs Scraping")
        print("═" * 40 + "\n")
        try:
            results["wellfound_jobs"] = scrape_wellfound_jobs()
        except Exception as e:
            print(f"❌ Wellfound jobs scraping failed: {e}")
            results["wellfound_jobs"] = {"error": str(e)}

    # Phase 1c: Job Priority Scoring
    # Runs whenever jobs were scraped OR --score flag used
    # Gates: only S/A/B jobs proceed to people + company + apply phases
    qualifying_jobs: list[ScoredJob] = []
    if mode in score_modes:
        print("\n" + "═" * 40)
        print("🎯 PHASE 1c: Job Priority Scoring")
        print("═" * 40 + "\n")
        try:
            # Collect all raw jobs from this run (or fall back to DB if score-only mode)
            raw_jobs: list[dict] = []
            if isinstance(results.get("linkedin_jobs"), list):
                raw_jobs.extend(results["linkedin_jobs"])
            if isinstance(results.get("wellfound_jobs"), list):
                raw_jobs.extend(results["wellfound_jobs"])

            if not raw_jobs and mode == "score":
                # Score-only mode: fetch unscored jobs from DB
                print("  ℹ️  Fetching unscored jobs from DB...")
                raw_jobs = db.get_scored_jobs(min_tier="C")  # re-score existing

            if raw_jobs:
                all_scored = score_jobs(raw_jobs)
                print_score_summary(all_scored)
                qualifying_jobs = filter_for_next_stage(all_scored, min_tier=min_apply_tier)

                # Persist scores to DB
                try:
                    updated = db.save_scores(all_scored)
                    print(f"🗄️  Scores saved to DB ({updated} jobs updated)")
                except Exception as e:
                    print(f"⚠️  Failed to save scores to DB: {e}")

                results["scored_jobs"] = {
                    "total": len(all_scored),
                    "qualifying": len(qualifying_jobs),
                    "tiers": {
                        t: sum(1 for sj in all_scored if sj.tier == t)
                        for t in ("S", "A", "B", "C", "Skip")
                    },
                }
            else:
                print("  ℹ️  No jobs to score.")
        except Exception as e:
            print(f"❌ Scoring failed: {e}")
            results["scored_jobs"] = {"error": str(e)}

    # If people/companies running standalone, load qualifying jobs from DB
    if mode in ("people", "companies") and not qualifying_jobs:
        print("  ℹ️  Loading qualifying jobs from DB (tier >= B)...")
        try:
            qualifying_rows = db.get_scored_jobs(min_tier="B")
            print(f"  ✅ {len(qualifying_rows)} qualifying jobs loaded from DB")
        except Exception as e:
            qualifying_rows = []
            print(f"⚠️  Could not load qualifying jobs from DB: {e}")
    else:
        qualifying_rows = [sj.job for sj in qualifying_jobs]

    # Gate check: if no qualifying jobs after scoring, skip downstream phases
    if mode in ("full",) and not qualifying_jobs:
        print("\n⚠️  No S/A/B-tier jobs found — skipping people search and company enrichment.")

    # Phase 2: LinkedIn People Search (only if qualifying jobs exist)
    if mode in ("full", "people"):
        run_people = qualifying_jobs or qualifying_rows if mode == "people" else qualifying_jobs
        if run_people or mode == "people":
            print("\n" + "═" * 40)
            print("👥 PHASE 2: LinkedIn People Search")
            print(f"   (gated: {len(qualifying_rows)} qualifying jobs)")
            print("═" * 40 + "\n")
            try:
                results["people"] = search_linkedin_people()
            except Exception as e:
                print(f"❌ People search failed: {e}")
                results["people"] = {"error": str(e)}
        else:
            print("\n⏭️  PHASE 2 skipped — no qualifying jobs to target people search against.")

    # Phase 3: Company Enrichment (only qualifying job companies)
    if mode in ("full", "companies"):
        company_urls = [
            r.get("company_linkedin_url")
            for r in qualifying_rows
            if r.get("company_linkedin_url")
        ]
        # Deduplicate
        company_urls = list(dict.fromkeys(company_urls))

        if company_urls or mode == "companies":
            print("\n" + "═" * 40)
            print("🏢 PHASE 3: LinkedIn Company Enrichment")
            print(f"   (gated: {len(company_urls)} unique companies from qualifying jobs)")
            print("═" * 40 + "\n")
            try:
                results["companies"] = scrape_linkedin_companies(
                    company_urls=company_urls if company_urls else None
                )
            except Exception as e:
                print(f"❌ Company enrichment failed: {e}")
                results["companies"] = {"error": str(e)}
        else:
            print("\n⏭️  PHASE 3 skipped — no qualifying company URLs.")

    # ─────────────────────────────────────────────────────────────────────
    # Phase 4 + 5: Resume Generation + Auto-Apply
    # Only runs for --apply / --test modes
    # ─────────────────────────────────────────────────────────────────────
    if mode in ("apply", "test"):
        # Build the list of jobs to process. Prefer the ScoredJob objects
        # (they carry the .job payload), else fall back to qualifying_rows.
        apply_targets: list[dict] = []
        if qualifying_jobs:
            # Sort by score descending so S/A go first
            for sj in sorted(qualifying_jobs, key=lambda x: x.composite, reverse=True):
                apply_targets.append({"scored": sj, "row": sj.job})
        else:
            print("\n⚠️  No qualifying jobs from this run; falling back to DB.")
            try:
                rows = db.get_scored_jobs(min_tier=min_apply_tier)
                for r in rows:
                    apply_targets.append({"scored": None, "row": r})
            except Exception as e:
                print(f"⚠️  Could not load qualifying jobs from DB: {e}")

        # Apply cap
        if apply_limit is not None:
            apply_targets = apply_targets[:apply_limit]
        elif mode == "test":
            apply_targets = apply_targets[:2]   # safety cap for test mode

        print("\n" + "═" * 40)
        print(f"📝 PHASE 4: Resume Generation ({len(apply_targets)} jobs)")
        print("═" * 40 + "\n")

        from .resume_agent import generate_resume_for_job
        from .web_application_agent import apply_to_job_url

        resumes_out: list[dict] = []
        for i, target in enumerate(apply_targets, 1):
            row = target["row"]
            scored = target["scored"]
            label = f"[{i}/{len(apply_targets)}] {row.get('title','?')} @ {row.get('company_name') or row.get('company','?')}"
            print(f"\n→ {label}")
            try:
                rg = generate_resume_for_job(row)
                resumes_out.append({
                    "job_id": row.get("id"),
                    "title": row.get("title"),
                    "company": row.get("company_name") or row.get("company"),
                    "tier": scored.tier if scored else row.get("priority_tier"),
                    "score": scored.composite if scored else row.get("composite_score"),
                    "resume_id": rg.get("db_id"),
                    "pdf_path": rg.get("pdf_path"),
                    "ats_coverage": (rg.get("review") or {}).get("ats_coverage_pct"),
                    "compile_ok": rg.get("compile_ok"),
                    "ok": bool(rg.get("pdf_path")),
                })
            except Exception as e:
                print(f"   ❌ Resume gen failed: {e}")
                if mode == "test":
                    traceback.print_exc()
                resumes_out.append({
                    "job_id": row.get("id"),
                    "title": row.get("title"),
                    "error": str(e),
                    "ok": False,
                })
        results["resumes"] = resumes_out

        # Phase 5: Auto-Apply via browser-use
        print("\n" + "═" * 40)
        print(f"🤖 PHASE 5: Auto-Apply ({len(apply_targets)} jobs)")
        print(f"   auto_submit={apply_auto_submit}  headless={apply_headless}")
        print("═" * 40 + "\n")

        applications_out: list[dict] = []
        for i, (target, resume_info) in enumerate(zip(apply_targets, resumes_out), 1):
            row = target["row"]
            label = f"[{i}/{len(apply_targets)}] {row.get('title','?')} @ {row.get('company_name') or row.get('company','?')}"
            apply_url = row.get("apply_url") or row.get("job_url")
            resume_pdf = (resume_info or {}).get("pdf_path") or ""

            if not apply_url:
                print(f"\n→ {label}\n   ⏭️  No apply_url — skipped")
                applications_out.append({"job_id": row.get("id"), "skipped": "no_apply_url"})
                continue

            if not resume_pdf or not Path(resume_pdf).exists():
                print(f"\n→ {label}\n   ⏭️  Resume PDF missing on disk — skipped ({resume_pdf or 'no path'})")
                applications_out.append({"job_id": row.get("id"), "skipped": "no_resume"})
                continue

            print(f"\n→ {label}\n   URL: {apply_url}\n   Resume: {Path(resume_pdf).name}")

            try:
                app_result = asyncio.run(apply_to_job_url(
                    job_url=apply_url,
                    job_title=row.get("title", ""),
                    company=row.get("company_name") or row.get("company", ""),
                    location=row.get("location", "") or "",
                    description=row.get("description", "") or "",
                    seniority=row.get("seniority_level") or row.get("seniority") or "senior",
                    employment_type=row.get("employment_type") or "full-time",
                    resume_pdf_path=resume_pdf,
                    auto_submit=apply_auto_submit,
                    use_real_profile=True,
                    headless=apply_headless,
                ))
                applications_out.append({
                    "job_id": row.get("id"),
                    "title": row.get("title"),
                    "company": row.get("company_name") or row.get("company"),
                    "url": apply_url,
                    "success": app_result.get("success"),
                    "salary_offered": app_result.get("salary_offered"),
                    "final_result": (app_result.get("final_result") or "")[:500],
                    "errors": app_result.get("errors", []),
                })
                if app_result.get("success") and apply_auto_submit:
                    try:
                        from .auto_apply import mark_job_applied
                        mark_job_applied(row.get("id"), app_result, resume_info.get("resume_id"))
                    except Exception:
                        pass
            except Exception as e:
                print(f"   ❌ Apply failed: {e}")
                if mode == "test":
                    traceback.print_exc()
                applications_out.append({
                    "job_id": row.get("id"),
                    "error": str(e),
                })

        results["applications"] = applications_out

    # Phase 6: Founder Outreach
    if mode in ("outreach",):
        print("\n" + "═" * 40)
        print("📧 PHASE 6: Founder Outreach")
        print("═" * 40 + "\n")
        try:
            outreach_jobs = qualifying_rows if qualifying_rows else db.get_scored_jobs(min_tier="A")
            if outreach_jobs:
                outreach_results = run_outreach(
                    outreach_jobs,
                    dry_run=not apply_auto_submit,  # reuse auto_submit flag for safety
                    max_emails=apply_limit or 5,
                )
                results["outreach"] = outreach_results
            else:
                print("  ℹ️  No S/A-tier jobs found for outreach.")
        except Exception as e:
            print(f"❌ Outreach failed: {e}")
            traceback.print_exc()
            results["outreach"] = {"error": str(e)}

    completed_at = datetime.now()
    results["completed_at"] = completed_at.isoformat()

    def _count(key): return len(results[key]) if results.get(key) and not isinstance(results[key], dict) else 0
    li_jobs_count   = _count("linkedin_jobs")
    wf_jobs_count   = _count("wellfound_jobs")
    jobs_count      = li_jobs_count + wf_jobs_count
    people_count    = _count("people")
    company_count   = _count("companies")
    scored_summary  = results.get("scored_jobs") or {}

    errors = []
    for phase in ("linkedin_jobs", "wellfound_jobs", "scored_jobs", "people", "companies", "outreach"):
        if isinstance(results.get(phase), dict) and "error" in results[phase]:
            errors.append({"phase": phase, "error": results[phase]["error"]})

    # Log run to DB
    try:
        run_id = db.log_pipeline_run(
            mode=mode,
            started_at=datetime.fromisoformat(results["started_at"]),
            completed_at=completed_at,
            jobs_scraped=jobs_count,
            people_found=people_count,
            errors=errors or None,
            summary={"mode": mode, "linkedin_jobs": li_jobs_count, "wellfound_jobs": wf_jobs_count, "scored": scored_summary, "people": people_count, "companies": company_count},
        )
        print(f"🗄️  Pipeline run logged to DB (run_id={run_id})")
    except Exception as e:
        print(f"⚠️  Failed to log pipeline run to DB: {e}")

    # Save pipeline run summary locally
    ensure_dir(DATA_DIR)
    timestamp = completed_at.strftime("%Y-%m-%dT%H-%M-%S")
    summary_file = DATA_DIR / f"pipeline_run_{timestamp}.json"
    with open(summary_file, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False, default=str)

    print("\n" + "═" * 40)
    print("✅ Pipeline Complete")
    print("═" * 40)
    print(f"💾 Summary saved to: {summary_file}")
    if li_jobs_count:
        print(f"📊 LinkedIn jobs scraped : {li_jobs_count}")
    if wf_jobs_count:
        print(f"🚀 Wellfound jobs scraped: {wf_jobs_count}")
    if scored_summary.get("total"):
        print(f"🎯 Scored: {scored_summary['total']} total | {scored_summary.get('qualifying', 0)} qualifying (>= B-tier)")
        tiers = scored_summary.get("tiers", {})
        print(f"   S={tiers.get('S',0)} A={tiers.get('A',0)} B={tiers.get('B',0)} C={tiers.get('C',0)} Skip={tiers.get('Skip',0)}")
    if people_count:
        print(f"👥 People found       : {people_count}")
    if company_count:
        print(f"🏢 Companies enriched : {company_count}")

    resumes_out = results.get("resumes") or []
    apps_out    = results.get("applications") or []
    if resumes_out:
        ok = sum(1 for r in resumes_out if r.get("ok"))
        print(f"📝 Resumes generated  : {ok}/{len(resumes_out)}")
    if apps_out:
        ok = sum(1 for a in apps_out if a.get("success"))
        skipped = sum(1 for a in apps_out if a.get("skipped"))
        print(f"🤖 Applications       : {ok} ok / {skipped} skipped / {len(apps_out)} total")

    outreach_out = results.get("outreach") or []
    if isinstance(outreach_out, list) and outreach_out:
        sent = sum(1 for o in outreach_out if o.get("status") == "sent")
        dry = sum(1 for o in outreach_out if o.get("status") == "dry_run")
        skipped = sum(1 for o in outreach_out if o.get("status") == "skipped")
        print(f"📧 Outreach emails    : {sent} sent / {dry} dry-run / {skipped} skipped / {len(outreach_out)} total")

    return results


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Project-Job pipeline orchestrator")
    g = parser.add_mutually_exclusive_group()
    g.add_argument("--full",      action="store_const", dest="mode", const="full")
    g.add_argument("--jobs",      action="store_const", dest="mode", const="jobs")
    g.add_argument("--score",     action="store_const", dest="mode", const="score")
    g.add_argument("--people",    action="store_const", dest="mode", const="people")
    g.add_argument("--companies", action="store_const", dest="mode", const="companies")
    g.add_argument("--apply",     action="store_const", dest="mode", const="apply",
                   help="Scrape → score → resume → auto-apply (phases 1-5)")
    g.add_argument("--outreach",  action="store_const", dest="mode", const="outreach",
                   help="Outreach: research S/A-tier companies → pitch founders → email")
    g.add_argument("--test",      action="store_const", dest="mode", const="test",
                   help="E2E smoke test: scrape 2 jobs → score → resume → apply (no submit)")

    parser.add_argument("--max-jobs", type=int, default=None,
                        help="Cap jobs per scraper query (test mode defaults to 2)")
    parser.add_argument("--apply-limit", type=int, default=None,
                        help="Max jobs to actually apply to (default: all qualifying)")
    parser.add_argument("--auto-submit", action="store_true",
                        help="Have the apply agent click Submit (default: stop at review)")
    parser.add_argument("--headless", action="store_true",
                        help="Run browser headless during apply phase")
    parser.add_argument("--min-tier", default="B", choices=["S", "A", "B", "C"],
                        help="Lowest tier eligible for apply phase (default B)")

    parsed = parser.parse_args()
    mode = parsed.mode or "full"

    # Test mode overrides for safety / speed
    max_jobs = parsed.max_jobs
    if mode == "test" and max_jobs is None:
        max_jobs = 2

    run_pipeline(
        mode,
        max_jobs_per_query=max_jobs,
        apply_limit=parsed.apply_limit,
        apply_auto_submit=parsed.auto_submit,
        apply_headless=parsed.headless,
        min_apply_tier=parsed.min_tier,
    )