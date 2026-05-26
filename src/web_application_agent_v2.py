"""Public entry point for AGENTS V2 (AX-tree edition).

Thin wrapper around `src.agents_v2.run_job_application` — same signature
as `src.web_application_agent.apply_to_job_url`, reuses CandidateProfile,
JobContext, SalaryCalculator, build_candidate_data_block, build_task_brief
from v1 so we don't duplicate that configuration.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

# Reuse v1's candidate profile / job context / salary calc / prompt builders.
from .web_application_agent import (
    CandidateProfile, JobContext, SalaryCalculator,
    build_candidate_data_block, build_task_brief,
    _ensure_gemini_api_key,
)
from .agents_v2 import DEFAULT_PRIMARY_MODEL, DEFAULT_SOLVER_MODEL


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
    model: str = DEFAULT_PRIMARY_MODEL,
    max_steps: int = 40,
) -> dict[str, Any]:
    """Apply to a single posting using the v2 (AX-tree + refs) agent."""
    api_key = _ensure_gemini_api_key()
    if not api_key:
        return _failed_precheck(
            job_url, resume_pdf_path, model, auto_submit,
            reason="GEMINI_API_KEY / GOOGLE_API_KEY missing in .env",
            tag="missing_api_key",
        )

    profile = CandidateProfile()
    job = JobContext(
        title=job_title, company=company, location=location,
        description=description, seniority=seniority,
        employment_type=employment_type, salary_min=salary_min,
        salary_max=salary_max, required_skills=required_skills or [],
    )
    salary = SalaryCalculator.compute(job, profile.years_experience)

    resume_abs = ""
    if resume_pdf_path:
        p = Path(resume_pdf_path)
        if p.exists():
            resume_abs = str(p.resolve())
        else:
            logger.error("Resume PDF not found: %s — skipping this job", resume_pdf_path)
            return _failed_precheck(
                job_url, resume_pdf_path, model, auto_submit,
                reason=f"resume_pdf_not_found: {resume_pdf_path}",
                tag="resume_pdf_not_found",
            )

    candidate_block = build_candidate_data_block(profile, job, salary, resume_abs)
    task_brief = build_task_brief(job_url, job, auto_submit=auto_submit)

    location_code = "IN"
    if job.is_us():
        location_code = "US"
    elif job.is_eu_uk():
        ll = location.lower()
        if "uk" in ll or "london" in ll:
            location_code = "UK"
        elif "germany" in ll or "berlin" in ll:
            location_code = "DE"
        elif "france" in ll or "paris" in ll:
            location_code = "FR"

    logger.info(
        "🚀 V2 agent — primary=%s solver=%s headless=%s location=%s",
        model, DEFAULT_SOLVER_MODEL, headless, location_code,
    )

    from .agents_v2.job_apply_agent import run_job_application

    def _run() -> dict[str, Any]:
        result = run_job_application(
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
        d = result.to_dict()
        d["salary_offered"] = salary["formatted"]
        d["resume_used"] = resume_abs
        d["job_url"] = job_url
        d["auto_submit"] = auto_submit
        d.setdefault("llm_provider", "google")
        return d

    out = await asyncio.to_thread(_run)
    logger.info(
        "✅ V2 finished — status=%s tag=%s steps=%d solver_used=%s%s",
        out.get("status"), out.get("outcome_tag", ""),
        out.get("steps_taken", 0), out.get("solver_used", False),
        f" needs_manual({out.get('unseen_data_type', '')})" if out.get("needs_manual") else "",
    )
    return out


def _failed_precheck(job_url, resume_path, model, auto_submit, *, reason, tag) -> dict:
    return {
        "success": False, "status": "failed", "outcome_tag": "PRECHECK",
        "needs_manual": False, "failure_stage": "unhandled",
        "failure_reason": reason, "errors": [tag],
        "llm_provider": "google", "llm_model": model,
        "job_url": job_url, "resume_used": resume_path,
        "auto_submit": auto_submit,
        "agent_history": [], "screenshot_dir": "", "screenshots_taken": 0,
        "solver_used": False, "solver_invocations": 0,
    }
