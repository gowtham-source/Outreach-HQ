"""v2 Job-application orchestrator.

Observation = CDP accessibility-tree snapshot (text, ~200-400 tokens).
Action      = CDP-driven, ref-based, no Selenium element finding.
Solver      = receives snapshot diff + 1-2 screenshots.

The result shape is identical to v1's AgentResult so the existing
jb_application_attempts logging continues to work unchanged.
"""

from __future__ import annotations

import logging
import os
import time
import traceback
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from browser_automation.driver import StealthDriver

from .actions import (
    Actions, ActionResult, DoneSignal,
    UNSEEN_DATA_TYPES, FAILURE_STAGES,
)
from .planner import DEFAULT_PRIMARY_MODEL, Planner, PlannerCall
from .snapshot import Snapshot, take_snapshot
from .solver import DEFAULT_SOLVER_MODEL, RecoveryAction, Solver, SolverResult

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# Result type — KEYS MATCH v1 AgentResult exactly (DB compat)
# ──────────────────────────────────────────────────────────────────────

@dataclass
class AgentResult:
    success: bool = False
    status: str = "failed"
    outcome_tag: str = ""
    needs_manual: bool = False

    failure_stage: Optional[str] = None
    failure_reason: Optional[str] = None
    failed_field: Optional[str] = None
    unseen_data_type: Optional[str] = None
    was_required: Optional[bool] = None
    summary: str = ""

    steps_taken: int = 0
    max_steps: int = 0
    duration_seconds: int = 0
    last_url: str = ""

    llm_provider: str = "google"
    llm_model: str = DEFAULT_PRIMARY_MODEL
    solver_model: str = DEFAULT_SOLVER_MODEL
    solver_used: bool = False
    solver_invocations: int = 0

    job_url: str = ""
    resume_used: str = ""
    auto_submit: bool = False
    salary_offered: str = ""

    final_result: str = ""
    agent_history: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    screenshot_dir: str = ""
    screenshots_taken: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ──────────────────────────────────────────────────────────────────────
# Orchestrator
# ──────────────────────────────────────────────────────────────────────

class JobApplyAgent:

    MAX_CONSECUTIVE_FAILURES = 3
    LOOP_DETECTION_WINDOW = 4
    MAX_SOLVER_INVOCATIONS = 2
    SNAPSHOT_RETRY = 2
    NAV_RETRIES = 3

    def __init__(
        self,
        *,
        api_key: str,
        primary_model: str = DEFAULT_PRIMARY_MODEL,
        solver_model: str = DEFAULT_SOLVER_MODEL,
        screenshots_root: Optional[Path] = None,
        headless: bool = False,
        location: str = "IN",
        auto_submit: bool = False,
        available_files: Optional[list[str]] = None,
    ):
        self.attempt_id = uuid.uuid4().hex[:12]
        self.primary_model = primary_model
        self.solver_model = solver_model
        self.auto_submit = auto_submit
        self.available_files = available_files or []

        root = screenshots_root or (
            Path(__file__).resolve().parent.parent.parent / "data" / "auto_apply_v2" / "screenshots"
        )
        ts = datetime.now().strftime("%Y%m%dT%H%M%S")
        self.screenshot_dir = root / f"{ts}_{self.attempt_id}"
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)

        self.stealth = StealthDriver(headless=headless, location=location)
        self._driver_started = False

        self.planner = Planner(
            api_key=api_key, model=primary_model, auto_submit=auto_submit,
        )
        self.solver = Solver(api_key=api_key, model=solver_model)

        self.actions: Optional[Actions] = None

        self.history: list[dict] = []
        self.snapshots: list[Snapshot] = []           # last 2 kept
        self.last_images: list[bytes] = []            # raw PNG bytes
        self.consecutive_failures = 0
        self.solver_invocations = 0
        self.screenshots_taken = 0

    # ── lifecycle ──────────────────────────────────────────────────
    def start(self) -> bool:
        if not self.stealth.start():
            return False
        self._driver_started = True
        self.actions = Actions(self.stealth.driver, self.available_files)
        return True

    def stop(self) -> None:
        if self._driver_started and self.stealth.driver:
            try:
                self.stealth.driver.quit()
            except Exception:
                pass
            self._driver_started = False

    # ── observe ────────────────────────────────────────────────────
    def observe(self, step_no: int) -> Snapshot:
        snap = None
        last_err = None
        for _ in range(self.SNAPSHOT_RETRY):
            try:
                snap = take_snapshot(self.stealth.driver)
                if snap.refs or snap.text:
                    break
            except Exception as e:
                last_err = e
                time.sleep(0.6)
        if snap is None:
            raise RuntimeError(f"snapshot failed after retries: {last_err}")

        self.actions.set_snapshot(snap)  # type: ignore[union-attr]
        # Keep last 2 snapshots for the solver diff
        self.snapshots.append(snap)
        if len(self.snapshots) > 2:
            self.snapshots.pop(0)

        return snap

    # ── loop / stuck detection ─────────────────────────────────────
    def _is_looping(self) -> bool:
        tail = self.history[-self.LOOP_DETECTION_WINDOW:]
        if len(tail) < self.LOOP_DETECTION_WINDOW:
            return False
        keys = set()
        for s in tail:
            keys.add((
                s.get("url", ""),
                s.get("action", ""),
                str((s.get("args") or {}).get("ref", "")),
            ))
        return len(keys) == 1

    # ── main loop ──────────────────────────────────────────────────
    def run(
        self,
        *,
        job_url: str,
        task_brief: str,
        candidate_data_block: str,
        max_steps: int = 40,
    ) -> AgentResult:
        result = AgentResult(
            max_steps=max_steps,
            llm_model=self.primary_model,
            solver_model=self.solver_model,
            auto_submit=self.auto_submit,
            job_url=job_url,
            resume_used=self.available_files[0] if self.available_files else "",
            screenshot_dir=str(self.screenshot_dir),
        )
        started_at = time.time()

        if not self._driver_started:
            if not self.start():
                result.errors.append("driver_start_failed")
                result.failure_stage = "navigate"
                result.failure_reason = "could not start stealth Chrome driver"
                result.duration_seconds = int(time.time() - started_at)
                return result

        # Quick fingerprint warm-up (also primes the stealth JS)
        try:
            self.stealth.verify_fingerprint()
        except Exception:
            pass

        # Step 0 — navigate (3 attempts with backoff)
        nav = None
        for attempt in range(self.NAV_RETRIES):
            nav = self.actions.navigate(url=job_url)  # type: ignore[union-attr]
            if nav.ok:
                break
            logger.warning("navigate attempt %d/%d failed: %s",
                           attempt + 1, self.NAV_RETRIES, nav.reason[:120])
            if attempt < self.NAV_RETRIES - 1:
                time.sleep(4 * (attempt + 1))

        self._record_step(0, nav, url=job_url)
        if not nav.ok:
            self._error_shot(0, "navigate_failed")
            result.failure_stage = "navigate"
            result.failure_reason = nav.reason
            result.errors.append(f"navigate: {nav.reason}")
            self._finalize(result, started_at)
            return result

        # Give the SPA a moment to render before the first snapshot
        try:
            self.actions.wait_for(load_state="networkidle", timeout=8)  # type: ignore[union-attr]
        except Exception:
            time.sleep(2.0)

        step_no = 1
        try:
            while step_no <= max_steps:
                # ── observe ─────────────────────────────────────
                try:
                    snap = self.observe(step_no)
                except Exception as e:
                    logger.exception("observe failed; escalating")
                    self._error_shot(step_no, "observe_failed")
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        stuck_reason=f"snapshot crashed: {e}",
                        result=result,
                    ):
                        result.failure_stage = "unhandled"
                        result.failure_reason = f"observe failed: {e}"
                        result.errors.append(str(e))
                        break
                    continue

                # ── plan ────────────────────────────────────────
                call = self.planner.plan(
                    task_brief=task_brief,
                    snapshot=snap,
                    history=self.history,
                    candidate_data_block=candidate_data_block,
                )

                if call.error or not call.function_name:
                    logger.warning("planner error: %s", call.error)
                    self.consecutive_failures += 1
                    self._error_shot(step_no, "planner_error")
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        stuck_reason=f"planner error: {call.error}",
                        result=result,
                    ):
                        result.failure_stage = "unhandled"
                        result.failure_reason = f"planner: {call.error}"
                        result.errors.append(str(call.error))
                        break
                    step_no += 1
                    continue

                # ── done? ───────────────────────────────────────
                if call.is_done and call.done_signal is not None:
                    self._record_step(
                        step_no,
                        ActionResult(
                            ok=True, action="done", args=call.function_args,
                            state_change_hint=f"done({call.done_signal.outcome})",
                        ),
                        url=snap.url,
                    )
                    self._apply_done(call.done_signal, result)
                    break

                # ── execute ─────────────────────────────────────
                action_res = self.actions.execute(  # type: ignore[union-attr]
                    call.function_name, call.function_args,
                )
                self._record_step(step_no, action_res, url=snap.url)

                if action_res.action == "snapshot":
                    self.consecutive_failures = 0
                    step_no += 1
                    continue

                if not action_res.ok:
                    self.consecutive_failures += 1
                    self._error_shot(step_no, f"{action_res.action}_failed")
                else:
                    self.consecutive_failures = 0

                # ── stuck-detection ─────────────────────────────
                stuck_reason = None
                if self.consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                    stuck_reason = (
                        f"{self.consecutive_failures} consecutive failures; "
                        f"last: {action_res.reason}"
                    )
                elif self._is_looping():
                    stuck_reason = (
                        f"loop — same action × {self.LOOP_DETECTION_WINDOW} on same URL"
                    )

                if stuck_reason:
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        stuck_reason=stuck_reason,
                        result=result,
                    ):
                        result.failure_stage = result.failure_stage or "unhandled"
                        result.failure_reason = stuck_reason
                        result.errors.append(stuck_reason)
                        break

                step_no += 1

            else:
                # max_steps reached without done()
                result.failure_stage = "timeout"
                result.failure_reason = f"hit step limit ({max_steps}) without done()"
                result.errors.append("timeout")

        except Exception as e:
            logger.exception("Uncaught exception in agent loop")
            self._error_shot(step_no, "loop_crash")
            result.failure_stage = "unhandled"
            result.failure_reason = f"uncaught: {e}"
            result.errors.append(traceback.format_exc()[-1500:])
        finally:
            self._finalize(result, started_at)

        return result

    # ── solver escalation ─────────────────────────────────────────
    def _maybe_escalate(
        self,
        task_brief: str,
        candidate_data_block: str,
        stuck_reason: str,
        result: AgentResult,
    ) -> bool:
        if self.solver_invocations >= self.MAX_SOLVER_INVOCATIONS:
            logger.warning("solver cap (%d) hit — aborting", self.MAX_SOLVER_INVOCATIONS)
            return False
        self.solver_invocations += 1
        logger.warning("🛟 Solver #%d — %s", self.solver_invocations, stuck_reason)

        prev = self.snapshots[0] if len(self.snapshots) >= 2 else None
        curr = self.snapshots[-1] if self.snapshots else None

        # Take one orientation screenshot for the solver
        shot = self._raw_screenshot()
        if shot:
            self.last_images.append(shot)
            if len(self.last_images) > 3:
                self.last_images.pop(0)

        sr: SolverResult = self.solver.recover(
            task_brief=task_brief,
            candidate_data_block=candidate_data_block,
            history=self.history,
            prev_snapshot=prev,
            curr_snapshot=curr,
            last_images=self.last_images,
            stuck_reason=stuck_reason,
        )

        self.history.append({
            "step": len(self.history),
            "action": "_solver_invoked",
            "args": {"reason": stuck_reason},
            "ok": True,
            "result_hint": (
                f"terminate: {sr.done_signal.outcome}" if sr.done_signal
                else f"plan: {len(sr.recovery_plan)} actions — {sr.reasoning[:80]}"
            ),
            "url": self._safe_url(),
        })

        if sr.error:
            logger.warning("solver returned error: %s", sr.error)
            self.consecutive_failures = 0
            return True

        if sr.done_signal is not None:
            self._apply_done(sr.done_signal, result)
            return False

        # Execute the recovery actions
        for ra in sr.recovery_plan:
            if not self.actions:
                break
            # Refresh snapshot before each recovery action so refs are fresh
            try:
                self.observe(step_no=len(self.history))
            except Exception:
                pass
            res = self.actions.execute(ra.name, ra.args)
            self._record_step(len(self.history), res, url=self._safe_url(), suffix="_solver")
            if not res.ok:
                logger.warning("solver action failed: %s — %s", ra.name, res.reason)

        self.consecutive_failures = 0
        return True

    # ── done bookkeeping ──────────────────────────────────────────
    def _apply_done(self, done: DoneSignal, result: AgentResult) -> None:
        result.outcome_tag = done.outcome
        result.summary = done.summary
        if done.outcome == "SUBMITTED":
            result.status = "submitted"; result.success = True
        elif done.outcome == "REVIEW_READY":
            result.status = "review_ready"; result.success = True
        elif done.outcome == "NEEDS_MANUAL":
            result.status = "needs_manual"
            result.needs_manual = True
            result.unseen_data_type = done.unseen_data_type
            result.failure_stage = done.failure_stage or "unknown_field"
            result.failed_field = done.failed_field
            result.failure_reason = done.failure_reason or done.summary
            result.was_required = True
        else:
            result.status = "failed"
            result.failure_stage = done.failure_stage or "unhandled"
            result.failure_reason = done.failure_reason or done.summary

        result.final_result = (
            f"{done.outcome}: {done.summary}"
            + (f" [{done.unseen_data_type}/{done.failure_stage}]"
               if done.outcome == "NEEDS_MANUAL" else "")
        )

    # ── helpers ────────────────────────────────────────────────────
    def _record_step(
        self,
        step_no: int,
        action_res: ActionResult,
        url: str,
        suffix: str = "",
    ) -> None:
        self.history.append({
            "step": step_no,
            "action": action_res.action,
            "args": action_res.args,
            "ok": action_res.ok,
            "result_hint": action_res.state_change_hint or action_res.reason,
            "raised": action_res.raised,
            "url": url,
            "suffix": suffix,
        })

    def _error_shot(self, step_no: int, reason: str) -> None:
        try:
            png = self._raw_screenshot()
            if png:
                fname = f"step_{step_no:03d}_{reason}.png"
                (self.screenshot_dir / fname).write_bytes(png)
                self.screenshots_taken += 1
                self.last_images.append(png)
                if len(self.last_images) > 3:
                    self.last_images.pop(0)
        except Exception as e:
            logger.debug("error-shot failed: %s", e)

    def _raw_screenshot(self) -> Optional[bytes]:
        try:
            png = self.stealth.driver.get_screenshot_as_png()
            return png
        except Exception:
            return None

    def _safe_url(self) -> str:
        try:
            return self.stealth.driver.current_url if self.stealth.driver else ""
        except Exception:
            return ""

    def _finalize(self, result: AgentResult, started_at: float) -> None:
        result.steps_taken = len(self.history)
        result.duration_seconds = int(time.time() - started_at)
        result.last_url = self._safe_url()
        result.agent_history = self.history
        result.screenshots_taken = self.screenshots_taken
        result.solver_used = self.solver_invocations > 0
        result.solver_invocations = self.solver_invocations
        self.stop()


# ──────────────────────────────────────────────────────────────────────
# Convenience entry point
# ──────────────────────────────────────────────────────────────────────

def run_job_application(
    *,
    api_key: str,
    job_url: str,
    task_brief: str,
    candidate_data_block: str,
    resume_pdf_path: str = "",
    auto_submit: bool = False,
    headless: bool = False,
    location: str = "IN",
    max_steps: int = 40,
    primary_model: str = DEFAULT_PRIMARY_MODEL,
    solver_model: str = DEFAULT_SOLVER_MODEL,
) -> AgentResult:
    available = [resume_pdf_path] if resume_pdf_path else []
    agent = JobApplyAgent(
        api_key=api_key,
        primary_model=primary_model,
        solver_model=solver_model,
        headless=headless,
        location=location,
        auto_submit=auto_submit,
        available_files=available,
    )
    try:
        return agent.run(
            job_url=job_url,
            task_brief=task_brief,
            candidate_data_block=candidate_data_block,
            max_steps=max_steps,
        )
    finally:
        agent.stop()
