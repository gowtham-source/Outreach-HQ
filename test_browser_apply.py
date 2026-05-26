"""
Browser-automation smoke test — picks up AFTER resume generation.

Runs Phase 5 only (apply agent) for the Anthropic "Applied AI Engineer" job
that was scraped and résumé-generated in the last test run.

Usage:
    uv run python test_browser_apply.py
    uv run python test_browser_apply.py --submit       # actually click Submit
    uv run python test_browser_apply.py --headless     # headless Chrome
    uv run python test_browser_apply.py --url <URL>    # override the job URL
    uv run python test_browser_apply.py --resume <PDF> # override resume path
"""

import argparse
import asyncio
import io
import json
import logging
import sys
from pathlib import Path

# Force UTF-8 output on Windows so box-drawing chars don't crash
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from dotenv import load_dotenv
load_dotenv()

# ── logging ────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
)
# Quiet noisy third-party loggers
for _noisy in ("urllib3", "selenium", "PIL", "google", "httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

logger = logging.getLogger("test_browser_apply")

# ── defaults from the last test run ────────────────────────────────────
DEFAULT_JOB_URL  = "https://job-boards.greenhouse.io/anthropic/jobs/5055488008?gh_src=LinkedIn"
DEFAULT_RESUME   = str(
    Path(__file__).parent / "resumes" / "resume_Anthropic_20260526T123924.pdf"
)
DEFAULT_TITLE    = "Applied AI Engineer"
DEFAULT_COMPANY  = "Anthropic"
DEFAULT_LOCATION = "Tokyo, Tokyo, Japan"
DEFAULT_DESC = (
    "Anthropic is seeking an Applied AI Engineer to work on deploying and "
    "improving large language models for real-world use cases. The role "
    "involves LLM evaluation, fine-tuning, safety alignment, and building "
    "AI-powered products. Strong Python, ML research background expected."
)


# ── main ───────────────────────────────────────────────────────────────

async def run(
    job_url: str,
    resume_pdf: str,
    job_title: str,
    company: str,
    location: str,
    description: str,
    auto_submit: bool,
    headless: bool,
    use_v2: bool = False,
) -> dict:
    if use_v2:
        from src.web_application_agent_v2 import apply_to_job_url
        logger.info("Using AGENTS V2 (AX-tree + refs)")
    else:
        from src.web_application_agent import apply_to_job_url
        logger.info("Using AGENTS V1 (DOM extractor + SoM screenshots)")

    resume_path = Path(resume_pdf)
    if not resume_path.exists():
        logger.error("❌ Resume PDF not found: %s", resume_path)
        sys.exit(1)

    print("\n" + "═" * 60)
    print("🤖  BROWSER AUTOMATION TEST")
    print("═" * 60)
    print(f"  Job:      {job_title} @ {company}")
    print(f"  Location: {location}")
    print(f"  URL:      {job_url}")
    print(f"  Resume:   {resume_path.name}")
    print(f"  Submit:   {auto_submit}   Headless: {headless}")
    print("═" * 60 + "\n")

    result = await apply_to_job_url(
        job_url=job_url,
        job_title=job_title,
        company=company,
        location=location,
        description=description,
        seniority="senior",
        employment_type="full-time",
        resume_pdf_path=str(resume_path.resolve()),
        auto_submit=auto_submit,
        headless=headless,
    )

    return result


def _print_result(result: dict) -> None:
    print("\n" + "═" * 60)
    print("📋  RESULT")
    print("═" * 60)

    success = result.get("success", False)
    status  = result.get("status", "unknown")
    outcome = result.get("outcome_tag", "")
    icon    = "✅" if success else "❌"

    print(f"  {icon}  success={success}  status={status}  outcome={outcome}")
    print(f"  Steps taken:   {result.get('steps_taken', 0)} / {result.get('max_steps', 0)}")
    print(f"  Duration:      {result.get('duration_seconds', 0)}s")
    print(f"  Last URL:      {result.get('last_url', '')}")
    print(f"  Screenshots:   {result.get('screenshots_taken', 0)}  →  {result.get('screenshot_dir', '')}")

    if result.get("solver_used"):
        print(f"  Solver used:   yes  ({result.get('solver_invocations', 0)} invocations)")

    if result.get("salary_offered"):
        print(f"  Salary offered: {result['salary_offered']}")

    if result.get("final_result"):
        print(f"  Final:         {result['final_result']}")

    if result.get("failure_stage"):
        print(f"  Failure stage: {result['failure_stage']}")
    if result.get("failure_reason"):
        print(f"  Failure reason:{result['failure_reason'][:120]}")
    if result.get("unseen_data_type"):
        print(f"  Unseen data:   {result['unseen_data_type']}")

    errors = result.get("errors") or []
    if errors:
        print(f"\n  Errors ({len(errors)}):")
        for e in errors:
            print(f"    • {str(e)[:200]}")

    history = result.get("agent_history") or []
    if history:
        print(f"\n  Step trace ({len(history)} steps):")
        for s in history:
            ok_sym = "✓" if s.get("ok", True) else "✗"
            action = s.get("action", "?")
            args = s.get("args", {})
            hint = s.get("result_hint", "") or ""
            compact = ", ".join(
                f"{k}={v!r}" for k, v in args.items()
                if k not in ("text", "file_path")
            )
            if "text" in args:
                t = str(args["text"])
                compact = (compact + ", " if compact else "") + f'text="{t[:35]}"'
            if "file_path" in args:
                compact = (compact + ", " if compact else "") + f"file={Path(str(args['file_path'])).name}"
            print(
                f"    {s.get('step', '?'):>3} {ok_sym} {action}({compact})"
                + (f"  — {hint[:70]}" if hint else "")
            )

    print("═" * 60 + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Browser-automation smoke test (Phase 5 only)")
    parser.add_argument("--url",      default=DEFAULT_JOB_URL, help="Job apply URL")
    parser.add_argument("--resume",   default=DEFAULT_RESUME,  help="Path to resume PDF")
    parser.add_argument("--title",    default=DEFAULT_TITLE,   help="Job title")
    parser.add_argument("--company",  default=DEFAULT_COMPANY, help="Company name")
    parser.add_argument("--location", default=DEFAULT_LOCATION,help="Job location")
    parser.add_argument("--submit",   action="store_true",     help="Actually click Submit")
    parser.add_argument("--headless", action="store_true",     help="Run Chrome headless")
    parser.add_argument("--v2",       action="store_true",     help="Use agents_v2 (AX-tree + refs)")

    args = parser.parse_args()

    result = asyncio.run(run(
        job_url=args.url,
        resume_pdf=args.resume,
        job_title=args.title,
        company=args.company,
        location=args.location,
        description=DEFAULT_DESC,
        auto_submit=args.submit,
        headless=args.headless,
        use_v2=args.v2,
    ))

    _print_result(result)

    # Dump full JSON for forensics
    out_path = Path("data") / "apply_test_result.json"
    out_path.parent.mkdir(exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, ensure_ascii=False, default=str)
    print(f"💾  Full result saved to: {out_path}\n")

    sys.exit(0 if result.get("success") else 1)


if __name__ == "__main__":
    main()
