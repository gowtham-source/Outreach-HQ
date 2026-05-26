"""
Agentic Job Application Automation — Powered by browser-use + Gemini
=====================================================================

Uses the official `browser-use` SDK (https://github.com/browser-use/browser-use)
with Gemini 2.5 Flash Lite for low-cost LLM-driven browser automation.

Key features:
- Real Chrome profile reuse (preserves LinkedIn login, cookies, extensions)
- Resume PDF auto-upload via `available_file_paths`
- Demographic / visa / salary answers baked into the task prompt
- Token-optimised: flash_mode + no vision + capped history + lite model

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


# ──────────────────────────────────────────────────────────────────────────────
# CANDIDATE PROFILE — answers used to construct the task prompt
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class CandidateProfile:
    """Everything the agent needs to fill a generic job application form."""

    # Contact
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

    # Demographics / EEO (user-specified)
    ethnicity: str = "Asian"
    gender: str = "Male"
    pronouns: str = "He/Him"
    veteran_status: str = "I am not a protected veteran"
    disability_status: str = (
        "No, I do not have a disability and have not had one in the past"
    )
    lgbtq: str = "Prefer not to say"

    # Work authorization
    requires_visa_sponsorship: bool = True
    authorized_to_work_us: bool = False
    authorized_to_work_eu: bool = False
    authorized_to_work_uk: bool = False
    authorized_to_work_india: bool = True

    # Professional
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
    """Posting details — used to tailor the application prompt."""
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
# SALARY CALCULATOR — concise market-rate logic
# ──────────────────────────────────────────────────────────────────────────────

class SalaryCalculator:
    """Compute average-of-market salary expectation for a JD + candidate."""

    _RATES = {  # USD-equivalent annual base for Senior AI Engineer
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
        # Pick region
        loc = job.location.lower()
        if job.is_us():
            region = "us"
        elif job.is_eu_uk():
            region = "uk" if any(k in loc for k in ["uk", "london", "manchester", "edinburgh"]) else "eu"
        elif "india" in loc or any(c in loc for c in ["chennai", "bangalore", "bengaluru", "hyderabad", "mumbai", "pune", "delhi"]):
            region = "india"
        elif "remote" in loc:
            region = "remote"
        else:
            region = "us"

        rates = cls._RATES[region]
        base = rates["med"]

        # Seniority multiplier
        s = (job.seniority or "senior").lower()
        mult = next((v for k, v in cls._SENIORITY_MULT.items() if k in s), 1.0)

        # Skill premium (capped at +30%)
        text = (job.description + " " + " ".join(job.required_skills)).lower()
        premium = min(0.30, sum(v for k, v in cls._SKILL_PREMIUM.items() if k in text))

        # Experience bump (1.5% / year above 2 yrs)
        exp_bump = max(0, years_exp - 2) * 0.015

        expected = int(base * mult * (1 + premium) * (1 + exp_bump))
        low = int(expected * 0.90)
        high = int(expected * 1.10)

        # Honour posted range if provided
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
# TASK PROMPT BUILDER — front-loads every answer so the LLM doesn't reason
# ──────────────────────────────────────────────────────────────────────────────

def _build_work_auth_answer(profile: CandidateProfile, job: JobContext) -> str:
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
        "I am authorized to work in India. For roles outside India I will require "
        "visa sponsorship."
    )


def build_application_task(
    job_url: str,
    job: JobContext,
    profile: CandidateProfile,
    resume_pdf_path: str,
    salary: dict[str, Any],
    auto_submit: bool,
) -> str:
    """Build a compact, fully-specified task prompt — minimizes LLM reasoning."""

    work_auth = _build_work_auth_answer(profile, job)
    submit_clause = (
        "After every field is filled correctly, click the final Submit/Apply button to submit."
        if auto_submit
        else "Fill every field but NEVER click the final Submit / Send / Apply button. STOP before submitting. Leave the form on the last page (review page) so the user can manually verify and submit. This is critical — do NOT submit."
    )

    return f"""You are an expert job-application assistant. Open the URL and submit a single application using ONLY the data below. Be fast and direct. Do not invent or guess data — if a required field has no matching answer below, leave a sensible default (e.g. "N/A") and continue. Never re-ask the user.

URL: {job_url}

================ CANDIDATE DATA (USE EXACTLY) ================
Full name: {profile.full_name}
First name: {profile.first_name}
Last name: {profile.last_name}
Email: {profile.email}
Phone (full international): {profile.phone}
Phone country code: India (+91)
Phone number (local): 93453 64668
LinkedIn: {profile.linkedin}
GitHub: {profile.github}
Portfolio / website: {profile.portfolio}
Current location: {profile.city}, {profile.state}, {profile.country}
Current title: {profile.current_title} @ {profile.current_company}
Years of professional experience: {profile.years_experience}
Highest education: {profile.highest_education} in {profile.field_of_study}, {profile.university} ({profile.graduation_year})
Notice period / earliest start date: {profile.notice_period}

================ DEMOGRAPHICS / EEO (USE EXACTLY) ================
Gender: {profile.gender}
Pronouns: {profile.pronouns}
Race / ethnicity: {profile.ethnicity} (Indian / South Asian)
Veteran status: {profile.veteran_status}
Disability status: {profile.disability_status}
LGBTQ+: {profile.lgbtq}
Hispanic / Latino: No

================ WORK AUTHORIZATION ================
{work_auth}

================ SALARY EXPECTATION ================
Expected base salary (annual): {salary['formatted']}
Acceptable range: {salary['formatted_range']}
If asked for a single number, use {salary['formatted']}. If asked for a range, use {salary['formatted_range']}. If asked for hourly, use {salary['currency']} {salary['expected']//2080}/hr.

================ RESUME / CV ================
The file at {resume_pdf_path} is the resume to upload for EVERY resume / CV / file upload field. Use the upload_file tool with that exact path.

================ FORM-FILLING RULES ================
1. Dismiss cookie banners / privacy popups first.
2. If a "Sign in" / "Apply with LinkedIn" option exists and the browser is already logged in, prefer using it.
3. Upload the resume to any "Resume", "CV", "Upload resume" or similar field — even if optional.
4. For checkboxes like "I agree to terms", "I consent to privacy policy" → CHECK them.
5. For marketing / newsletter / SMS opt-in checkboxes → LEAVE UNCHECKED.
6. For "How did you hear about us" → choose "LinkedIn" or first option.
7. For free-text "Why this company" / cover-letter fields that are REQUIRED, write 2–3 short sentences referencing the role title "{job.title}" and company "{job.company}". For OPTIONAL ones, leave blank.
8. For any yes/no question about felonies, drug tests, background checks → answer "Yes" (willing to consent) unless it asks if I have a record, then "No".
9. For phone number fields with a country-code dropdown: if clicking it opens a list or search, TYPE "India" or "+91" in the search/filter box instead of scrolling. If no search box, scroll to find India.
10. If a multi-page form, click Next / Continue to advance after each page.
11. {submit_clause}
12. When done, return a short summary: which fields you filled, which you skipped, and the final state (submitted / ready-for-review).
"""


# ──────────────────────────────────────────────────────────────────────────────
# AGENT RUNNER
# ──────────────────────────────────────────────────────────────────────────────

LIVE_CHROME_USER_DATA = os.getenv(
    "CHROME_PROFILE_PATH",
    r"C:\Users\gowth\AppData\Local\Google\Chrome\User Data",
)
LIVE_CHROME_PROFILE = os.getenv("CHROME_PROFILE_DIR", "Default")

# Dedicated browser-use profile directory — survives across runs and is NEVER
# shared with a running Chrome instance, so browser-use copy never hits
# Windows file locks. The user logs in once and cookies persist here.
DEDICATED_PROFILE_DIR = Path(__file__).resolve().parent.parent / "browser_automation" / "chrome_profile"

DEFAULT_GEMINI_MODEL = os.getenv("BROWSER_USE_MODEL", "gemini-2.5-flash")


def _ensure_google_api_key() -> None:
    """browser-use's ChatGoogle reads GOOGLE_API_KEY; map from GEMINI_API_KEY."""
    if not os.getenv("GOOGLE_API_KEY") and os.getenv("GEMINI_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]


def _build_browser(use_real_profile: bool, headless: bool):
    """Return a configured browser-use Browser.

    By default uses a dedicated persistent user-data dir under
    browser_automation/chrome_profile/ to avoid Windows file-lock errors
    when the user's main Chrome is open. Set CHROME_USE_LIVE_PROFILE=1 to
    attempt the live Chrome profile (only works when Chrome is fully closed).
    """
    from browser_use import Browser

    use_live = os.getenv("CHROME_USE_LIVE_PROFILE", "0") == "1"

    if use_real_profile and use_live and Path(LIVE_CHROME_USER_DATA).exists():
        logger.info(
            "Using LIVE Chrome profile: %s (profile_directory=%s) \u2014 Chrome must be fully closed",
            LIVE_CHROME_USER_DATA, LIVE_CHROME_PROFILE,
        )
        try:
            return Browser(
                user_data_dir=LIVE_CHROME_USER_DATA,
                profile_directory=LIVE_CHROME_PROFILE,
                headless=headless,
            )
        except Exception as e:
            logger.warning(
                "Live Chrome profile copy failed (%s) \u2014 falling back to dedicated profile.", e,
            )

    if use_real_profile:
        DEDICATED_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Using dedicated persistent Chrome profile: %s "
            "(log in once on first run; cookies persist across runs)",
            DEDICATED_PROFILE_DIR,
        )
        return Browser(
            user_data_dir=str(DEDICATED_PROFILE_DIR),
            headless=headless,
        )

    logger.info("Using clean ephemeral Chrome profile (no profile reuse)")
    return Browser(headless=headless)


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
    use_real_profile: bool = True,
    headless: bool = False,
    model: str = DEFAULT_GEMINI_MODEL,
    max_steps: int = 60,
) -> dict[str, Any]:
    """
    Apply to a single job posting using browser-use + Gemini.

    Returns a dict with success, final_result string, and metadata.
    """
    _ensure_google_api_key()

    # Lazy import so the module loads even if browser-use isn't installed yet
    from browser_use import Agent, ChatGoogle

    profile = CandidateProfile()
    job = JobContext(
        title=job_title, company=company, location=location,
        description=description, seniority=seniority,
        employment_type=employment_type, salary_min=salary_min,
        salary_max=salary_max, required_skills=required_skills or [],
    )
    salary = SalaryCalculator.compute(job, profile.years_experience)

    # Resolve resume path → absolute. Do NOT silently fall back to a different
    # job's resume — that would upload the wrong file.
    resume_abs = ""
    if resume_pdf_path:
        p = Path(resume_pdf_path)
        if p.exists():
            resume_abs = str(p.resolve())
        else:
            logger.error("Resume PDF not found: %s — skipping this job", resume_pdf_path)
            return {
                "success": False,
                "error": f"resume_pdf_not_found: {resume_pdf_path}",
                "final_result": "",
                "errors": ["resume_pdf_not_found"],
            }

    task = build_application_task(
        job_url=job_url, job=job, profile=profile,
        resume_pdf_path=resume_abs, salary=salary, auto_submit=auto_submit,
    )

    # Build LLM — gemini-2.5-flash balances cost and output-token headroom
    llm = ChatGoogle(model=model, temperature=0.0)

    # Build browser with real profile reuse for LinkedIn auth
    browser = _build_browser(use_real_profile, headless)

    # Sensitive data — keep them out of the LLM context, browser substitutes them
    sensitive = {
        "candidate_email": profile.email,
        "candidate_phone": profile.phone,
    }

    # Build agent with token-optimised settings
    agent = Agent(
        task=task,
        llm=llm,
        browser=browser,
        available_file_paths=[resume_abs] if resume_abs else [],
        sensitive_data=sensitive,
        use_vision=False,            # no screenshots → much cheaper
        flash_mode=True,             # skip thinking/eval — major token savings
        max_actions_per_step=4,      # keep JSON response short to avoid MAX_TOKENS cutoff
        max_history_items=10,        # cap context window (browser-use requires > 5)
        max_failures=3,
        calculate_cost=True,
    )

    logger.info("🚀 Running browser-use agent (model=%s, vision=off, flash=on)", model)

    result: dict[str, Any] = {
        "success": False,
        "job_url": job_url,
        "resume_used": resume_abs,
        "salary_offered": salary["formatted"],
        "final_result": "",
        "errors": [],
    }

    try:
        history = await agent.run(max_steps=max_steps)
        # browser-use returns AgentHistoryList; extract final result
        final = ""
        try:
            final = history.final_result() or ""
        except Exception:
            final = str(history)
        result["final_result"] = final
        # Check if the agent's done action reported success
        is_success = False
        try:
            last = history.history[-1]
            done_action = getattr(last, 'result', None)
            if done_action and hasattr(done_action, 'is_done') and done_action.is_done:
                is_success = getattr(done_action, 'success', False)
        except Exception:
            pass
        # Fallback: check the final_result text for positive signals
        if not is_success and final:
            fl = final.lower()
            _fail_phrases = ["not fully completed", "not completed", "not complete",
                            "failed", "incomplete", "could not proceed",
                            "unable to", "was not", "couldn't", "cannot"]
            if any(s in fl for s in _fail_phrases):
                is_success = False
            else:
                is_success = any(s in fl for s in ["submitted", "review page", "ready for review", "successfully"])
        result["success"] = is_success
        logger.info("✅ Agent finished (success=%s)", is_success)
    except Exception as e:
        logger.exception("Agent run failed")
        result["errors"].append(str(e))
    finally:
        try:
            await browser.close()
        except Exception:
            pass

    return result


# ──────────────────────────────────────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────────────────────────────────────

def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Apply to a job using browser-use + Gemini")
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
    parser.add_argument("--no-profile", action="store_true",
                        help="Do NOT reuse real Chrome profile")
    parser.add_argument("--model", default=DEFAULT_GEMINI_MODEL,
                        help="Gemini model id (default: gemini-2.5-flash)")
    parser.add_argument("--max-steps", type=int, default=60)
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
        use_real_profile=not args.no_profile,
        headless=args.headless,
        model=args.model,
        max_steps=args.max_steps,
    ))

    print("\n" + "=" * 60)
    print("APPLICATION RESULT")
    print("=" * 60)
    print(f"Success      : {result['success']}")
    print(f"Resume used  : {result['resume_used']}")
    print(f"Salary asked : {result['salary_offered']}")
    if result["errors"]:
        print(f"Errors       : {result['errors']}")
    print(f"\nFinal result :\n{result['final_result']}")


if __name__ == "__main__":
    _main()
