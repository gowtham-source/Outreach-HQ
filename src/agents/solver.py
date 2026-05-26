"""Solver escalation agent — Gemini 3.1 Flash Lite.

Invoked when the primary planner is stuck:
  - 3+ consecutive failed actions
  - same URL + same element index for 4 steps in a row (loop)
  - planner returns a malformed/no-function response

The solver gets:
  - the original task brief + candidate data
  - the full trajectory (compact form)
  - the last 2-3 screenshots (annotated)

It must either:
  - propose a recovery plan (a list of actions to execute next), or
  - terminate via done(outcome=NEEDS_MANUAL | FAILED, ...)
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Optional

from google import genai
from google.genai import types

from .actions import (
    ACTION_NAMES, UNSEEN_DATA_TYPES, FAILURE_STAGES, DoneSignal,
)
from .planner import _ACTION_TOOLS, render_history
from .prompts import solver_system_prompt

logger = logging.getLogger(__name__)


DEFAULT_SOLVER_MODEL = os.getenv("GEMINI_SOLVER_MODEL", "gemini-3.1-flash-lite")


def _build_solver_tools() -> types.Tool:
    """Solver tools: recovery_plan(actions=[...]) OR done(...).

    Each action in the recovery_plan is a string in the form
    `<action_name>(arg=value, arg=value)` — easier for the model to emit
    than nested structured JSON, and easy to parse on our side.
    """
    S = types.Schema
    T = types.Type
    decls = [
        types.FunctionDeclaration(
            name="recovery_plan",
            description=(
                "Propose 1-5 actions to unstick the primary agent. "
                "Each action is a short string like 'scroll(direction=\"down\", pixels=400)' "
                "or 'click(idx=12)' or 'screenshot_for_analysis(reason=\"refresh index\")'. "
                "Use the same tool grammar as the primary agent. "
                f"Valid action names: {', '.join(ACTION_NAMES)}."
            ),
            parameters=S(
                type=T.OBJECT,
                properties={
                    "actions": S(
                        type=T.ARRAY,
                        items=S(type=T.STRING),
                        description="1-5 action strings to execute in order",
                    ),
                    "reasoning": S(type=T.STRING, description="One sentence on why this should work"),
                },
                required=["actions"],
            ),
        ),
        types.FunctionDeclaration(
            name="done",
            description="Terminate the run when no recovery is possible.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "outcome": S(type=T.STRING, enum=["NEEDS_MANUAL", "FAILED"]),
                    "summary": S(type=T.STRING),
                    "unseen_data_type": S(type=T.STRING, enum=UNSEEN_DATA_TYPES),
                    "failure_stage": S(type=T.STRING, enum=FAILURE_STAGES),
                    "failure_reason": S(type=T.STRING),
                },
                required=["outcome", "summary", "failure_stage"],
            ),
        ),
    ]
    return types.Tool(function_declarations=decls)


_SOLVER_TOOLS = _build_solver_tools()


# ──────────────────────────────────────────────────────────────────────
# Action-string parsing — accepts simple kwarg form
# ──────────────────────────────────────────────────────────────────────

import re

_FN_CALL_RE = re.compile(r"^\s*([a-z_]+)\s*\((.*)\)\s*$", re.DOTALL)
_KW_RE = re.compile(r'(\w+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([-+]?\d+(?:\.\d+)?)|(true|false))')


def parse_action_string(s: str) -> Optional[tuple[str, dict[str, Any]]]:
    """Parse 'click(idx=12)' → ('click', {'idx': 12}). Returns None if malformed."""
    m = _FN_CALL_RE.match(s)
    if not m:
        return None
    name = m.group(1)
    body = m.group(2)
    args: dict[str, Any] = {}
    for km in _KW_RE.finditer(body):
        key = km.group(1)
        if km.group(2) is not None:
            args[key] = km.group(2)
        elif km.group(3) is not None:
            args[key] = km.group(3)
        elif km.group(4) is not None:
            v = km.group(4)
            args[key] = int(v) if "." not in v else float(v)
        elif km.group(5) is not None:
            args[key] = km.group(5).lower() == "true"
    return name, args


# ──────────────────────────────────────────────────────────────────────
# Solver result types
# ──────────────────────────────────────────────────────────────────────

@dataclass
class RecoveryAction:
    name: str
    args: dict[str, Any]


@dataclass
class SolverResult:
    recovery_plan: list[RecoveryAction] = field(default_factory=list)
    reasoning: str = ""
    done_signal: Optional[DoneSignal] = None
    error: Optional[str] = None

    @property
    def is_terminate(self) -> bool:
        return self.done_signal is not None


# ──────────────────────────────────────────────────────────────────────
# Solver
# ──────────────────────────────────────────────────────────────────────

class Solver:
    def __init__(self, api_key: str, model: str = DEFAULT_SOLVER_MODEL):
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.system_prompt = solver_system_prompt()
        self.tools = _SOLVER_TOOLS

    def recover(
        self,
        *,
        task_brief: str,
        candidate_data_block: str,
        history: list[dict],
        last_observation_text: str,
        last_images: list[bytes],
        stuck_reason: str,
    ) -> SolverResult:
        user_text = self._build_message(
            task_brief, candidate_data_block, history,
            last_observation_text, stuck_reason,
        )

        parts: list[types.Part] = [types.Part.from_text(text=user_text)]
        # Attach last 2-3 screenshots
        for img in last_images[-3:]:
            parts.append(types.Part.from_bytes(data=img, mime_type="image/png"))

        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    tools=[self.tools],
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(mode="ANY"),
                    ),
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(thinking_budget=1024),
                ),
            )
        except Exception as e:
            logger.exception("Solver LLM call failed")
            return SolverResult(error=f"solver_llm_error: {e}")

        return self._parse_response(response)

    def _build_message(
        self,
        task_brief: str,
        candidate_data_block: str,
        history: list[dict],
        last_observation_text: str,
        stuck_reason: str,
    ) -> str:
        return f"""STUCK PATTERN DETECTED
======================
{stuck_reason}

TASK BRIEF
==========
{task_brief}

CANDIDATE DATA
==============
{candidate_data_block}

FULL TRAJECTORY (last 12 steps)
================================
{render_history(history, max_steps=12)}

CURRENT PAGE (last observation)
================================
{last_observation_text}

The {len(self._image_count_hint())} image(s) below are the most recent SoM
screenshots. Propose a recovery plan or terminate."""

    @staticmethod
    def _image_count_hint() -> list[int]:
        # noop placeholder so the prompt mentions plural correctly; real count
        # is set by the caller via prompt context — we don't have it here.
        return [1, 2, 3]

    def _parse_response(self, response) -> SolverResult:
        try:
            candidate = response.candidates[0]
            parts = candidate.content.parts
        except Exception as e:
            return SolverResult(error=f"no_candidates: {e}")

        function_call = None
        for p in parts:
            if getattr(p, "function_call", None):
                function_call = p.function_call
                break

        if function_call is None:
            return SolverResult(error="no_function_call_in_solver_response")

        name = function_call.name or ""
        try:
            args = dict(function_call.args) if function_call.args else {}
        except Exception:
            args = {}

        if name == "done":
            outcome = (args.get("outcome") or "FAILED").upper()
            return SolverResult(
                done_signal=DoneSignal(
                    outcome=outcome,
                    summary=str(args.get("summary") or "")[:200],
                    unseen_data_type=args.get("unseen_data_type") or None,
                    failure_stage=args.get("failure_stage") or None,
                    failure_reason=str(args.get("failure_reason") or args.get("summary") or "")[:300] or None,
                ),
            )

        if name == "recovery_plan":
            raw_actions = list(args.get("actions") or [])
            parsed: list[RecoveryAction] = []
            for s in raw_actions:
                if not isinstance(s, str):
                    continue
                pa = parse_action_string(s)
                if pa is None:
                    logger.warning("Solver emitted malformed action: %r", s)
                    continue
                pname, pargs = pa
                if pname not in ACTION_NAMES:
                    logger.warning("Solver proposed unknown action: %s", pname)
                    continue
                parsed.append(RecoveryAction(name=pname, args=pargs))
            return SolverResult(
                recovery_plan=parsed,
                reasoning=str(args.get("reasoning") or "")[:300],
            )

        return SolverResult(error=f"unknown_solver_function: {name}")
