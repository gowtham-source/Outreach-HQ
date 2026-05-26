"""
Agentic Job Application Automation — Powered by a custom Gemini browser agent
==============================================================================

Replaces the previous `browser-use` integration with the in-house `src.agents`
package:
  - Selenium-Wire driver with CDP-injected stealth JS (browser_automation.StealthDriver)
  - Hybrid Set-of-Mark observation (annotated screenshot + indexed DOM)
  - Primary planner: Gemini 2.5 Flash Lite (function calling)
  - Solver escalation: Gemini 3.1 Flash Lite (when stuck — consecutive
    failures, loop detection, or malformed planner output)
  - Screenshot on every step and every error, saved to data/auto_apply/screenshots/
  - Structured terminate-conditions persisted to jb_application_attempts

Public API is unchanged — `auto_apply.py` continues to call
`apply_to_job_url(...)` with the same kwargs and reads the same result-dict
keys (success, status, outcome_tag, needs_manual, failure_stage,
unseen_data_type, failure_reason, steps_taken, duration_seconds, last_url,
llm_model, llm_provider, agent_history, errors, final_result, ...).

The candidate profile, salary calculator, and task-prompt builder are kept
in this module so the previous configuration (visa answers, demographics,
salary calc) continues to drive the new agent.

Usage (programmatic):
    import asyncio
    from src.web_application_agent import apply_to_job_url

    result = asyncio.run(apply_to_job_url(
        job_url="https://jobs.lever.co/company/...",
        job_title="Senior AI Engineer",
        company="ExampleCo",
        location="San Francisco, CA",
        resume_pdf_path="resumes/resume_X.pdf",
        auto_submit=False,
    ))

Usage (CLI):
    uv run python -m src.web_application_agent --url <URL> --resume <PDF>
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Re-export the model defaults from the agents package so callers can pick
# them up from a single place. auto_apply.py imports DEFAULT_PRIMARY_MODEL.
from .agents.planner import DEFAULT_PRIMARY_MODEL          # noqa: E402
from .agents.solver import DEFAULT_SOLVER_MODEL            # noqa: E402

# Back-compat alias — the older auto_apply.py imported DEFAULT_CLAUDE_MODEL.
# We keep the symbol so the import doesn't break during the transition.
DEFAULT_CLAUDE_MODEL = DEFAULT_PRIMARY_MODEL


# ──────────────────────────────────────────────────────────────────────────────
# CANDIDATE PROFILE — answers used to construct the task prompt
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class CandidateProfile:
    """Everything the agent needs to fill a generic job application form."""

    full_name: str = "Gowtham M"
    first_name: str = "Gowtham"
    last_name: str = "M"
    email: str = "kavithagowtham205@gmail.com"
    phone: str = "+91 93453 64668"
    linkedin: str = "https://linkedin.com/in/gowtham-ai"
    github: str = "https://github.com/gowtham-source"
    portfolio: str = "https://github.com/gowtham-source"
    city: str = "Chennai"
    state: str = "Tamil Nadu"
    country: str = "India"

    ethnicity: str = "Asian"
    gender: str = "Male"
    pronouns: str = "He/Him"
    veteran_status: str = "I am not a protected veteran"
    disability_status: str = (
        "No, I do not have a disability and have not had one in the past"
    )
    lgbtq: str = "Prefer not to say"

    requires_visa_sponsorship: bool = True
    authorized_to_work_us: bool = False
    authorized_to_work_eu: bool = False
    authorized_to_work_uk: bool = False
    authorized_to_work_india: bool = True

    current_title: str = "Senior AI Engineer"
    current_company: str = "LiBingo.io (via Hiringday.ai)"
    years_experience: int = 4
    notice_period: str = "Immediate"
    highest_education: str = "Bachelor's degree"
    university: str = "Prathyusha Engineering College"
    graduation_year: str = "2024"
    field_of_study: str = "Artificial Intelligence & Data Science"


# ──────────────────────────────────────────────────────────────────────────────
# JOB CONTEXT
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class JobContext:
    title: str = ""
    company: str = ""
    location: str = ""
    description: str = ""
    seniority: str = "senior"
    employment_type: str = "full-time"
    salary_min: Optional[int] = None
    salary_max: Optional[int] = None
    required_skills: list[str] = field(default_factory=list)

    def is_us(self) -> bool:
        loc = self.location.lower()
        return any(k in loc for k in [
            "usa", "united states", " us ", " us,", "u.s.", "remote us",
            "san francisco", "new york", "seattle", "austin", "boston",
            "chicago", "denver", "los angeles", "bay area",
        ])

    def is_eu_uk(self) -> bool:
        loc = self.location.lower()
        return any(k in loc for k in [
            "uk", "united kingdom", "london", "manchester", "edinburgh",
            "germany", "berlin", "munich", "france", "paris",
            "netherlands", "amsterdam", "ireland", "dublin", "spain",
            "barcelona", "madrid", "switzerland", "zurich", "sweden",
            "stockholm", "denmark", "copenhagen",
        ])


# ──────────────────────────────────────────────────────────────────────────────
# SALARY CALCULATOR
# ──────────────────────────────────────────────────────────────────────────────

class SalaryCalculator:
    _RATES = {
        "us":   {"min": 180_000, "med": 250_000, "max": 380_000, "currency": "USD"},
        "uk":   {"min":  75_000, "med": 100_000, "max": 150_000, "currency": "GBP"},
        "eu":   {"min":  80_000, "med": 110_000, "max": 170_000, "currency": "EUR"},
        "india":{"min":  25_00_000, "med": 45_00_000, "max": 80_00_000, "currency": "INR"},
        "remote":{"min": 130_000, "med": 180_000, "max": 280_000, "currency": "USD"},
    }

    _SENIORITY_MULT = {
        "intern": 0.35, "entry": 0.6, "junior": 0.7, "mid": 0.85,
        "senior": 1.0, "lead": 1.15, "staff": 1.3, "principal": 1.5,
    }

    _SKILL_PREMIUM = {
        "llm": 0.10, "genai": 0.10, "transformer": 0.07, "cuda": 0.10,
        "vllm": 0.10, "fsdp": 0.08, "agent": 0.07, "rag": 0.05,
        "multimodal": 0.08, "distributed training": 0.10, "kubernetes": 0.05,
    }

    @classmethod
    def compute(cls, job: JobContext, years_exp: int = 4) -> dict[str, Any]:
        loc = job.location.lower()
        if job.is_us():
            region = "us"
        elif job.is_eu_uk():
            region = "uk" if any(k in loc for k in ["uk", "london", "manchester", "edinburgh"]) else "eu"
        elif "india" in loc or any(c in loc for c in [
            "chennai", "bangalore", "bengaluru", "hyderabad", "mumbai", "pune", "delhi",
        ]):
            region = "india"
        elif "remote" in loc:
            region = "remote"
        else:
            region = "us"

        rates = cls._RATES[region]
        base = rates["med"]

        s = (job.seniority or "senior").lower()
        mult = next((v for k, v in cls._SENIORITY_MULT.items() if k in s), 1.0)

        text = (job.description + " " + " ".join(job.required_skills)).lower()
        premium = min(0.30, sum(v for k, v in cls._SKILL_PREMIUM.items() if k in text))
        exp_bump = max(0, years_exp - 2) * 0.015

        expected = int(base * mult * (1 + premium) * (1 + exp_bump))
        low = int(expected * 0.90)
        high = int(expected * 1.10)

        if job.salary_min and job.salary_max:
            mid = (job.salary_min + job.salary_max) // 2
            if abs(expected - mid) / max(mid, 1) < 0.35:
                expected = int(job.salary_max * 0.95)
                low = int(job.salary_min * 1.05)
                high = int(job.salary_max)

        cur = rates["currency"]
        return {
            "currency": cur,
            "expected": expected,
            "range_low": low,
            "range_high": high,
            "formatted": f"{cur} {expected:,}",
            "formatted_range": f"{cur} {low:,} – {high:,}",
            "region": region,
        }


# ──────────────────────────────────────────────────────────────────────────────
# CANDIDATE DATA BLOCK + TASK BRIEF
# These are passed to the agent's planner as static context.
# ──────────────────────────────────────────────────────────────────────────────

def _work_auth_answer(profile: CandidateProfile, job: JobContext) -> str:
    if job.is_us():
        return (
            "No, I am NOT currently authorized to work in the United States, "
            "and I WILL require visa sponsorship now or in the future (H-1B / O-1)."
        )
    if job.is_eu_uk():
        return (
            "No, I am NOT currently authorized to work in this country, "
            "and I WILL require visa sponsorship (Skilled Worker / EU Blue Card)."
        )
    return (
        "I am authorized to work in India. For roles outside India I will "
        "require visa sponsorship."
    )


def build_candidate_data_block(
    profile: CandidateProfile,
    job: JobContext,
    salary: dict[str, Any],
    resume_pdf_path: str,
) -> str:
    work_auth = _work_auth_answer(profile, job)
    return f"""CONTACT
  Full name:    {profile.full_name}
  First / Last: {profile.first_name} / {profile.last_name}
  Email:        {profile.email}
  Phone:        {profile.phone}   (country code: India +91, local: 93453 64668)
  LinkedIn:     {profile.linkedin}
  GitHub:       {profile.github}
  Portfolio:    {profile.portfolio}
  Location:     {profile.city}, {profile.state}, {profile.country}

PROFESSIONAL
  Current title:   {profile.current_title} @ {profile.current_company}
  Years exp:       {profile.years_experience}
  Education:       {profile.highest_education} in {profile.field_of_study}, {profile.university} ({profile.graduation_year})
  Notice period:   {profile.notice_period}

DEMOGRAPHICS / EEO (use exactly)
  Gender:          {profile.gender}
  Pronouns:        {profile.pronouns}
  Race/Ethnicity:  {profile.ethnicity} (Indian / South Asian)
  Veteran:         {profile.veteran_status}
  Disability:      {profile.disability_status}
  LGBTQ+:          {profile.lgbtq}
  Hispanic/Latino: No

WORK AUTHORIZATION
  {work_auth}

SALARY EXPECTATION
  Expected base:   {salary['formatted']}
  Acceptable rng:  {salary['formatted_range']}
  If asked single: {salary['formatted']}
  If asked range:  {salary['formatted_range']}
  If asked hourly: {salary['currency']} {salary['expected']//2080}/hr

RESUME / CV FILE
  File path: {resume_pdf_path}
  Use upload_file with this path for ANY "Resume" or "CV" field.
"""


def build_task_brief(
    job_url: str,
    job: JobContext,
    auto_submit: bool,
) -> str:
    submit_clause = (
        "When every required field is filled correctly on the FINAL page, click "
        'the Submit/Apply button, then call done(outcome="SUBMITTED", summary=...).'
        if auto_submit
        else 'Fill every field but DO NOT click the final Submit / Apply button. '
        'Stop on the review page and call done(outcome="REVIEW_READY", summary=...).'
    )
    return f"""Apply to a single job posting. Be fast, direct, and grounded — use only
the candidate data provided in the system context.

JOB
  Title:    {job.title}
  Company:  {job.company}
  Location: {job.location}
  URL:      {job_url}

PROCESS RULES
1. Dismiss cookie banners / privacy modals first.
2. Upload the resume to any Resume / CV field (even if optional).
3. Tick "I agree to terms" / privacy-consent checkboxes; leave marketing /
   newsletter / SMS opt-ins unchecked.
4. "How did you hear about us" → "LinkedIn" or first option.
5. REQUIRED short cover-letter (≤300 words) → 2-3 sentences naming the role
   "{job.title}" and the company "{job.company}". OPTIONAL → leave blank.
6. Felony / background-check yes/no → "Yes, I consent" unless asking
   if I have a record (then "No").
7. Phone country-code dropdown → type "India" or "+91" to filter.
8. Multi-page forms → click Next / Continue between pages.
9. {submit_clause}

OPTIONAL vs REQUIRED
- OPTIONAL field with no candidate data → SKIP silently, continue.
- REQUIRED field with no candidate data → done(outcome="NEEDS_MANUAL",
  unseen_data_type=<type>, failure_stage=<stage>, summary=<reason>).
  NEVER invent data. NEVER abandon mid-form without calling done().
"""


# ──────────────────────────────────────────────────────────────────────────────
# PUBLIC ENTRY POINT — same signature as the old browser-use version
# ──────────────────────────────────────────────────────────────────────────────

def _ensure_gemini_api_key() -> Optional[str]:
    """Return the Gemini API key from env, mapping GOOGLE_API_KEY if needed."""
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        v = os.getenv(var)
        if v:
            return v
    return None


async def apply_to_job_url(
    job_url: str,
    *,
    job_title: str = "",
    company: str = "",
    location: str = "",
    description: str = "",
    seniority: str = "senior",
    employment_type: str = "full-time",
    salary_min: Optional[int] = None,
    salary_max: Optional[int] = None,
    required_skills: Optional[list[str]] = None,
    resume_pdf_path: str = "",
    auto_submit: bool = False,
    use_real_profile: bool = True,  # retained for API compat; new agent uses fresh stealth profile
    headless: bool = False,
    model: str = DEFAULT_PRIMARY_MODEL,
    max_steps: int = 40,
) -> dict[str, Any]:
    """Apply to a single job posting using the custom Gemini browser agent.

    Returns a result dict shaped for jb_application_attempts logging — see
    `AgentResult` in src/agents/job_apply_agent.py for the full key set.
    """
    api_key = _ensure_gemini_api_key()
    if not api_key:
        return {
            "success": False,
            "status": "failed",
            "outcome_tag": "PRECHECK",
            "needs_manual": False,
            "failure_stage": "unhandled",
            "failure_reason": "GEMINI_API_KEY / GOOGLE_API_KEY missing in .env",
            "errors": ["missing_api_key"],
            "llm_provider": "google",
            "llm_model": model,
            "job_url": job_url,
            "resume_used": resume_pdf_path,
            "auto_submit": auto_submit,
            "agent_history": [],
            "screenshot_dir": "",
            "screenshots_taken": 0,
            "solver_used": False,
            "solver_invocations": 0,
        }

    profile = CandidateProfile()
    job = JobContext(
        title=job_title, company=company, location=location,
        description=description, seniority=seniority,
        employment_type=employment_type, salary_min=salary_min,
        salary_max=salary_max, required_skills=required_skills or [],
    )
    salary = SalaryCalculator.compute(job, profile.years_experience)

    # Resolve resume path → absolute. Fail-fast if missing.
    resume_abs = ""
    if resume_pdf_path:
        p = Path(resume_pdf_path)
        if p.exists():
            resume_abs = str(p.resolve())
        else:
            logger.error("Resume PDF not found: %s — skipping this job", resume_pdf_path)
            return {
                "success": False,
                "status": "failed",
                "outcome_tag": "PRECHECK",
                "needs_manual": False,
                "failure_stage": "unhandled",
                "failure_reason": f"resume_pdf_not_found: {resume_pdf_path}",
                "errors": ["resume_pdf_not_found"],
                "llm_provider": "google",
                "llm_model": model,
                "job_url": job_url,
                "resume_used": resume_pdf_path,
                "auto_submit": auto_submit,
                "agent_history": [],
                "screenshot_dir": "",
                "screenshots_taken": 0,
                "solver_used": False,
                "solver_invocations": 0,
            }

    candidate_block = build_candidate_data_block(profile, job, salary, resume_abs)
    task_brief = build_task_brief(job_url, job, auto_submit=auto_submit)

    # Determine location code for stealth timezone
    location_code = "IN"
    if job.is_us():
        location_code = "US"
    elif job.is_eu_uk():
        loc_lower = location.lower()
        if "uk" in loc_lower or "london" in loc_lower:
            location_code = "UK"
        elif "germany" in loc_lower or "berlin" in loc_lower:
            location_code = "DE"
        elif "france" in loc_lower or "paris" in loc_lower:
            location_code = "FR"

    logger.info(
        "🚀 Running custom job-apply agent — primary=%s solver=%s headless=%s location=%s",
        model, DEFAULT_SOLVER_MODEL, headless, location_code,
    )

    # The agent itself is synchronous (Selenium-Wire is sync). We keep this
    # function async to preserve the existing API; run the agent in a
    # background thread so it doesn't block the event loop.
    from .agents.job_apply_agent import run_job_application

    def _run() -> dict[str, Any]:
        agent_result = run_job_application(
            api_key=api_key,
            job_url=job_url,
            task_brief=task_brief,
            candidate_data_block=candidate_block,
            resume_pdf_path=resume_abs,
            auto_submit=auto_submit,
            headless=headless,
            location=location_code,
            max_steps=max_steps,
            primary_model=model,
            solver_model=DEFAULT_SOLVER_MODEL,
        )
        d = agent_result.to_dict()
        # Add fields auto_apply.log_application_attempt looks for
        d["salary_offered"] = salary["formatted"]
        d["resume_used"] = resume_abs
        d["job_url"] = job_url
        d["auto_submit"] = auto_submit
        d.setdefault("llm_provider", "google")
        return d

    result = await asyncio.to_thread(_run)

    logger.info(
        "✅ agent finished — status=%s tag=%s steps=%s solver_used=%s%s",
        result.get("status"),
        result.get("outcome_tag"),
        result.get("steps_taken"),
        result.get("solver_used"),
        (f" needs_manual({result.get('unseen_data_type')})"
         if result.get("needs_manual") else ""),
    )
    return result


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        description="Apply to a job using the custom Gemini browser agent",
    )
    parser.add_argument("--url", "-u", required=True, help="Job application URL")
    parser.add_argument("--resume", "-r", help="Absolute path to resume PDF")
    parser.add_argument("--title", default="", help="Job title")
    parser.add_argument("--company", default="", help="Company name")
    parser.add_argument("--location", default="", help="Job location")
    parser.add_argument("--seniority", default="senior")
    parser.add_argument("--description", default="", help="Optional JD text")
    parser.add_argument("--auto-submit", action="store_true",
                        help="Submit final application (use with caution)")
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--model", default=DEFAULT_PRIMARY_MODEL,
                        help=f"Primary Gemini model id (default: {DEFAULT_PRIMARY_MODEL})")
    parser.add_argument("--max-steps", type=int, default=40)
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    result = asyncio.run(apply_to_job_url(
        job_url=args.url,
        job_title=args.title,
        company=args.company,
        location=args.location,
        description=args.description,
        seniority=args.seniority,
        resume_pdf_path=args.resume or "",
        auto_submit=args.auto_submit,
        headless=args.headless,
        model=args.model,
        max_steps=args.max_steps,
    ))

    print("\n" + "=" * 64)
    print("APPLICATION RESULT")
    print("=" * 64)
    print(f"Status         : {result['status']} ({result.get('outcome_tag', '')})")
    print(f"Success        : {result['success']}")
    print(f"Needs manual   : {result.get('needs_manual')}")
    if result.get("failure_stage"):
        print(f"Failure stage  : {result['failure_stage']}")
    if result.get("unseen_data_type"):
        print(f"Unseen data    : {result['unseen_data_type']}")
    if result.get("failure_reason"):
        print(f"Failure reason : {result['failure_reason']}")
    print(f"Steps taken    : {result.get('steps_taken')} / {result.get('max_steps')}")
    print(f"Duration       : {result.get('duration_seconds')}s")
    print(f"Last URL       : {result.get('last_url')}")
    print(f"Screenshots    : {result.get('screenshots_taken')} → {result.get('screenshot_dir')}")
    print(f"Solver used    : {result.get('solver_used')} ({result.get('solver_invocations')} invocations)")
    print(f"Resume used    : {result.get('resume_used')}")
    print(f"Salary asked   : {result.get('salary_offered')}")
    print(f"Model          : {result.get('llm_provider')} / {result.get('llm_model')}")
    if result.get("errors"):
        print(f"Errors         : {result['errors']}")
    print(f"\nFinal result   :\n{result.get('final_result', '')}")


if __name__ == "__main__":
    _main()
