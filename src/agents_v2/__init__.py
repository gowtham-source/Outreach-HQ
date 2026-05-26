"""
agents_v2 — Custom Gemini browser agent (AX-tree edition).

Inspired by vercel-labs/agent-browser:
  - Observation = CDP accessibility-tree snapshot rendered as compact text
    with @e1, @e2, ... refs (no vision tokens in the steady-state loop).
  - Actions = CDP-driven (resolveNode + callFunctionOn / setFileInputFiles /
    dispatchKeyEvent), no Selenium element finding.
  - Semantic locators (find_role / find_text / find_label) as ref fallback.
  - First-class waits (wait_for text / url / load_state / fn / seconds).
  - Solver receives snapshot DIFF (not just screenshots) when escalated.

Public surface matches v1 so jb_application_attempts logging works
unchanged.
"""

from .job_apply_agent import (
    AgentResult, JobApplyAgent, run_job_application,
)
from .actions import (
    ACTION_NAMES, UNSEEN_DATA_TYPES, FAILURE_STAGES,
)
from .snapshot import Snapshot, AXNodeInfo, take_snapshot, diff_snapshots
from .planner import DEFAULT_PRIMARY_MODEL
from .solver import DEFAULT_SOLVER_MODEL

__all__ = [
    "JobApplyAgent", "AgentResult", "run_job_application",
    "ACTION_NAMES", "UNSEEN_DATA_TYPES", "FAILURE_STAGES",
    "Snapshot", "AXNodeInfo", "take_snapshot", "diff_snapshots",
    "DEFAULT_PRIMARY_MODEL", "DEFAULT_SOLVER_MODEL",
]
