"""Custom autonomous browser agent for job applications.

Replaces browser-use with a tailored implementation:
  - Selenium-Wire driver (reuses browser_automation.StealthDriver for stealth)
  - Hybrid Set-of-Mark observation: annotated screenshot + DOM index
  - Primary planner: Gemini 2.5 Flash Lite (function calling)
  - Solver escalation: Gemini 3.1 Flash Lite (when stuck)
  - Screenshot on every step + every error
  - Structured terminate-conditions for jb_application_attempts analytics

Public entry point:
    from src.agents import JobApplyAgent, run_job_application
"""

from .job_apply_agent import JobApplyAgent, run_job_application, AgentResult
from .actions import (
    ACTION_NAMES,
    UNSEEN_DATA_TYPES,
    FAILURE_STAGES,
)

__all__ = [
    "JobApplyAgent",
    "run_job_application",
    "AgentResult",
    "ACTION_NAMES",
    "UNSEEN_DATA_TYPES",
    "FAILURE_STAGES",
]
