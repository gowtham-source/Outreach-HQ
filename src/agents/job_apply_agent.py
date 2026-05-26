"""Job-application agent orchestrator.

Wires together:
  - StealthDriver (Selenium-Wire + CDP-injected stealth JS)
  - dom_extractor      (per-step interactive-element list)
  - screenshot         (capture, SoM-annotate, downsample, save)
  - Actions            (Selenium executors)
  - Planner            (Gemini 2.5 Flash Lite, function calling)
  - Solver             (Gemini 3.1 Flash Lite, recovery escalation)

The loop:
  observe → plan → execute → record → repeat
With error-screenshot capture on every failure, and solver escalation
on consecutive failures, loops, or malformed planner output.

Public surface (used by web_application_agent.py):
  run_job_application(...) -> AgentResult
"""

from __future__ import annotations

import logging
import os
import time
import traceback
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from browser_automation.driver import StealthDriver

from .actions import (
    Actions, ActionResult, DoneSignal,
    UNSEEN_DATA_TYPES, FAILURE_STAGES,
)
from .dom_extractor import PageObservation, extract_page
from .planner import DEFAULT_PRIMARY_MODEL, Planner, PlannerCall
from .screenshot import build_step_image
from .solver import DEFAULT_SOLVER_MODEL, RecoveryAction, Solver, SolverResult

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# Result type — populated for jb_application_attempts logging
# ──────────────────────────────────────────────────────────────────────

@dataclass
class AgentResult:
    success: bool = False
    status: str = "failed"               # submitted | review_ready | needs_manual | failed
    outcome_tag: str = ""
    needs_manual: bool = False

    # Failure forensics
    failure_stage: Optional[str] = None
    failure_reason: Optional[str] = None
    failed_field: Optional[str] = None
    unseen_data_type: Optional[str] = None
    was_required: Optional[bool] = None
    summary: str = ""

    # Execution metadata
    steps_taken: int = 0
    max_steps: int = 0
    duration_seconds: int = 0
    last_url: str = ""

    # LLM
    llm_provider: str = "google"
    llm_model: str = DEFAULT_PRIMARY_MODEL
    solver_model: str = DEFAULT_SOLVER_MODEL
    solver_used: bool = False
    solver_invocations: int = 0

    # Files / inputs
    job_url: str = ""
    resume_used: str = ""
    auto_submit: bool = False
    salary_offered: str = ""

    # Logs
    final_result: str = ""
    agent_history: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    screenshot_dir: str = ""
    screenshots_taken: int = 0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d


# ──────────────────────────────────────────────────────────────────────
# Orchestrator
# ──────────────────────────────────────────────────────────────────────

class JobApplyAgent:

    # Loop / escalation tunables
    MAX_CONSECUTIVE_FAILURES = 3        # → invoke solver
    LOOP_DETECTION_WINDOW = 4           # same (url, action, idx) N times in a row
    MAX_SOLVER_INVOCATIONS = 2          # hard cap per run
    OBSERVATION_RETRY = 2               # JS extractor flakes occasionally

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

        # Screenshot directory
        root = screenshots_root or (
            Path(__file__).resolve().parent.parent.parent / "data" / "auto_apply" / "screenshots"
        )
        ts = datetime.now().strftime("%Y%m%dT%H%M%S")
        self.screenshot_dir = root / f"{ts}_{self.attempt_id}"
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)

        # Driver
        self.stealth = StealthDriver(headless=headless, location=location)
        self._driver_started = False

        # LLM clients
        self.planner = Planner(
            api_key=api_key,
            model=primary_model,
            auto_submit=auto_submit,
        )
        self.solver = Solver(api_key=api_key, model=solver_model)

        # Executor (driver is bound after start)
        self.actions: Optional[Actions] = None

        # State trace
        self.history: list[dict] = []
        self.last_images: list[bytes] = []      # raw bytes of last few annotated screenshots
        self.consecutive_failures = 0
        self.solver_invocations = 0
        self.screenshots_taken = 0

    # ── lifecycle ──────────────────────────────────────────────────────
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

    # ── observation ────────────────────────────────────────────────────
    def observe(self, step_no: int, suffix: str = "") -> tuple[PageObservation, bytes, Path]:
        """Extract elements + capture an annotated screenshot."""
        obs = None
        last_err = None
        for _ in range(self.OBSERVATION_RETRY):
            try:
                obs = extract_page(self.stealth.driver)
                break
            except Exception as e:
                last_err = e
                time.sleep(0.6)
        if obs is None:
            raise RuntimeError(f"DOM extractor failed after retries: {last_err}")

        self.actions.set_observation(obs)  # type: ignore[union-attr]
        annotated, saved_path = build_step_image(
            self.stealth.driver, obs, self.screenshot_dir, step_no, suffix=suffix,
        )
        self.screenshots_taken += 1
        # Keep the last 3 images in memory for the solver
        self.last_images.append(annotated)
        if len(self.last_images) > 3:
            self.last_images.pop(0)
        return obs, annotated, saved_path

    # ── stuck detection ────────────────────────────────────────────────
    def _is_looping(self) -> bool:
        """Detect a loop: same URL + same action+idx for LOOP_DETECTION_WINDOW steps."""
        tail = self.history[-self.LOOP_DETECTION_WINDOW:]
        if len(tail) < self.LOOP_DETECTION_WINDOW:
            return False
        keys = set()
        for s in tail:
            keys.add((
                s.get("url", ""),
                s.get("action", ""),
                str(s.get("args", {}).get("idx", "")),
            ))
        return len(keys) == 1

    # ── main loop ──────────────────────────────────────────────────────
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
            ok = self.start()
            if not ok:
                result.errors.append("driver_start_failed")
                result.failure_stage = "navigate"
                result.failure_reason = "could not start stealth Chrome driver"
                result.duration_seconds = int(time.time() - started_at)
                return result

        # Verify fingerprint quickly (also primes the JS)
        try:
            self.stealth.verify_fingerprint()
        except Exception as e:
            logger.debug("fingerprint verify skipped: %s", e)

        # Step 0 — navigate (up to 3 attempts with backoff for transient ERR_CONNECTION_CLOSED)
        nav = None
        _NAV_RETRIES = 3
        for _attempt in range(_NAV_RETRIES):
            nav = self.actions.navigate(url=job_url)  # type: ignore[union-attr]
            if nav.ok:
                break
            logger.warning(
                "navigate attempt %d/%d failed: %s", _attempt + 1, _NAV_RETRIES, nav.reason[:120]
            )
            if _attempt < _NAV_RETRIES - 1:
                wait_secs = 4 * (_attempt + 1)   # 4s, 8s
                logger.info("retrying in %ds …", wait_secs)
                time.sleep(wait_secs)

        self._record_step(0, nav, observation_url=job_url)
        if not nav.ok:
            self._screenshot_on_error(step_no=0)
            result.failure_stage = "navigate"
            result.failure_reason = nav.reason
            result.errors.append(f"navigate: {nav.reason}")
            result.last_url = self._safe_url()
            result.duration_seconds = int(time.time() - started_at)
            result.agent_history = self.history
            result.screenshots_taken = self.screenshots_taken
            return result

        step_no = 1
        try:
            while step_no <= max_steps:
                # ── observe ─────────────────────────────────────────────
                try:
                    obs, img, _path = self.observe(step_no)
                except Exception as e:
                    logger.exception("observe failed; trying solver")
                    self._capture_error_shot(step_no, reason="observe_failed")
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        last_obs_text=f"observe failed: {e}",
                        stuck_reason=f"DOM extraction crashed: {e}",
                        result=result,
                    ):
                        result.failure_stage = "unhandled"
                        result.failure_reason = f"observe failed: {e}"
                        result.errors.append(str(e))
                        break
                    continue

                # ── plan ────────────────────────────────────────────────
                call = self.planner.plan(
                    task_brief=task_brief,
                    observation=obs,
                    observation_image=img,
                    history=self.history,
                    candidate_data_block=candidate_data_block,
                )

                # Planner failure → solver
                if call.error or not call.function_name:
                    logger.warning("planner returned error: %s", call.error)
                    self.consecutive_failures += 1
                    self._capture_error_shot(step_no, reason="planner_error")
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        last_obs_text=obs.render_index(),
                        stuck_reason=f"planner error: {call.error}",
                        result=result,
                    ):
                        # Hard fail
                        result.failure_stage = "unhandled"
                        result.failure_reason = f"planner: {call.error}"
                        result.errors.append(str(call.error))
                        break
                    step_no += 1
                    continue

                # ── done? ───────────────────────────────────────────────
                if call.is_done and call.done_signal is not None:
                    self._record_step(step_no, ActionResult(
                        ok=True, action="done", args=call.function_args,
                        state_change_hint=f"done({call.done_signal.outcome})",
                    ), observation_url=obs.url)
                    self._apply_done(call.done_signal, result, obs)
                    break

                # ── execute ─────────────────────────────────────────────
                action_res = self.actions.execute(call.function_name, call.function_args)  # type: ignore[union-attr]
                self._record_step(step_no, action_res, observation_url=obs.url)

                if action_res.action == "screenshot_for_analysis":
                    # Just a refresh — next iteration will re-observe
                    self.consecutive_failures = 0
                    step_no += 1
                    continue

                if not action_res.ok:
                    self.consecutive_failures += 1
                    self._capture_error_shot(
                        step_no, reason=f"{action_res.action}_failed",
                    )
                else:
                    self.consecutive_failures = 0

                # ── loop / threshold detection ─────────────────────────
                stuck_reason = None
                if self.consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                    stuck_reason = (
                        f"{self.consecutive_failures} consecutive failed actions; "
                        f"last error: {action_res.reason}"
                    )
                elif self._is_looping():
                    stuck_reason = (
                        f"loop detected — same action repeated {self.LOOP_DETECTION_WINDOW}× "
                        f"on the same URL"
                    )

                if stuck_reason:
                    if not self._maybe_escalate(
                        task_brief, candidate_data_block,
                        last_obs_text=obs.render_index(),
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
                result.failure_reason = (
                    f"hit step limit ({max_steps}) without a done() call"
                )
                result.errors.append("timeout")

        except Exception as e:
            logger.exception("Uncaught exception in agent loop")
            self._capture_error_shot(step_no, reason="loop_crash")
            result.failure_stage = "unhandled"
            result.failure_reason = f"uncaught: {e}"
            result.errors.append(traceback.format_exc()[-1500:])
        finally:
            result.steps_taken = len(self.history)
            result.duration_seconds = int(time.time() - started_at)
            result.last_url = self._safe_url()
            result.agent_history = self.history
            result.screenshots_taken = self.screenshots_taken
            result.solver_used = self.solver_invocations > 0
            result.solver_invocations = self.solver_invocations
            self.stop()

        return result

    # ── escalation ─────────────────────────────────────────────────────
    def _maybe_escalate(
        self,
        task_brief: str,
        candidate_data_block: str,
        last_obs_text: str,
        stuck_reason: str,
        result: AgentResult,
    ) -> bool:
        """Invoke solver. Returns True if loop should continue, False to abort."""
        if self.solver_invocations >= self.MAX_SOLVER_INVOCATIONS:
            logger.warning("solver invocation cap hit (%d) — aborting", self.MAX_SOLVER_INVOCATIONS)
            return False

        self.solver_invocations += 1
        logger.warning(
            "🛟 Solver escalation #%d — %s", self.solver_invocations, stuck_reason,
        )

        sr: SolverResult = self.solver.recover(
            task_brief=task_brief,
            candidate_data_block=candidate_data_block,
            history=self.history,
            last_observation_text=last_obs_text,
            last_images=self.last_images,
            stuck_reason=stuck_reason,
        )

        # Record solver activation in history for debugging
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
            return True  # keep going; primary may recover on its own

        if sr.done_signal is not None:
            # Solver decided to terminate
            self._apply_done(sr.done_signal, result, observation=None)
            return False

        # Execute recovery actions
        for ra in sr.recovery_plan:
            if not self.actions:
                break
            res = self.actions.execute(ra.name, ra.args)
            self._record_step(len(self.history), res, observation_url=self._safe_url(), suffix="_solver")
            if not res.ok:
                logger.warning("solver recovery action failed: %s — %s", ra.name, res.reason)
                # Don't penalise consecutive_failures during recovery; it's expected churn

        # Reset failure counter — give the primary another chance
        self.consecutive_failures = 0
        return True

    # ── helpers ────────────────────────────────────────────────────────
    def _apply_done(
        self,
        done: DoneSignal,
        result: AgentResult,
        observation: Optional[PageObservation],
    ) -> None:
        result.outcome_tag = done.outcome
        result.summary = done.summary
        if done.outcome == "SUBMITTED":
            result.status = "submitted"
            result.success = True
        elif done.outcome == "REVIEW_READY":
            result.status = "review_ready"
            result.success = True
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
            + (f" [{done.unseen_data_type}/{done.failure_stage}]" if done.outcome == "NEEDS_MANUAL" else "")
        )

    def _record_step(
        self,
        step_no: int,
        action_res: ActionResult,
        observation_url: str,
        suffix: str = "",
    ) -> None:
        self.history.append({
            "step": step_no,
            "action": action_res.action,
            "args": action_res.args,
            "ok": action_res.ok,
            "result_hint": action_res.state_change_hint or action_res.reason,
            "raised": action_res.raised,
            "url": observation_url,
            "suffix": suffix,
        })

    def _capture_error_shot(self, step_no: int, reason: str = "error") -> Optional[Path]:
        """Take a raw screenshot when something went wrong. No DOM extraction."""
        try:
            from .screenshot import capture_screenshot, save_to_disk
            png = capture_screenshot(self.stealth.driver)
            fname = f"step_{step_no:03d}_{reason}.png"
            path = save_to_disk(png, self.screenshot_dir, fname)
            self.screenshots_taken += 1
            logger.info("📸 error-shot saved: %s", path.name)
            # Add to last_images so the solver can see it
            self.last_images.append(png)
            if len(self.last_images) > 3:
                self.last_images.pop(0)
            return path
        except Exception as e:
            logger.warning("error-shot failed: %s", e)
            return None

    def _screenshot_on_error(self, step_no: int) -> None:
        self._capture_error_shot(step_no, reason="hard_fail")

    def _safe_url(self) -> str:
        try:
            return self.stealth.driver.current_url if self.stealth.driver else ""
        except Exception:
            return ""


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
    """One-shot helper used by web_application_agent.py."""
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
