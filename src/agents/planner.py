"""Primary planner agent — Gemini 2.5 Flash Lite with function calling.

One `plan()` call per loop iteration:
  - input: SoM screenshot, indexed element list, recent step history, task brief
  - output: ONE tool call (click/type_text/.../done)

The tool set mirrors `actions.Actions.execute` exactly.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from google import genai
from google.genai import types

from .actions import (
    ACTION_NAMES, UNSEEN_DATA_TYPES, FAILURE_STAGES,
    ActionResult, DoneSignal,
)
from .dom_extractor import PageObservation
from .prompts import planner_system_prompt

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# Tool schema — google-genai FunctionDeclarations
# ──────────────────────────────────────────────────────────────────────

def _build_action_tools() -> types.Tool:
    """All action functions the planner is allowed to call."""
    S = types.Schema
    T = types.Type

    decls = [
        types.FunctionDeclaration(
            name="navigate",
            description="Navigate to a URL. Use only for retries or following an unrelated link.",
            parameters=S(
                type=T.OBJECT,
                properties={"url": S(type=T.STRING, description="Absolute URL")},
                required=["url"],
            ),
        ),
        types.FunctionDeclaration(
            name="click",
            description="Click the element at the given idx.",
            parameters=S(
                type=T.OBJECT,
                properties={"idx": S(type=T.INTEGER, description="Element index from the SoM list")},
                required=["idx"],
            ),
        ),
        types.FunctionDeclaration(
            name="type_text",
            description="Type text into an input/textarea at idx. clear_first defaults to true.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "idx": S(type=T.INTEGER),
                    "text": S(type=T.STRING, description="Text to enter"),
                    "clear_first": S(type=T.BOOLEAN, description="Clear field first (default true)"),
                },
                required=["idx", "text"],
            ),
        ),
        types.FunctionDeclaration(
            name="select_option",
            description="Choose an option in a <select> or combobox.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "idx": S(type=T.INTEGER),
                    "option": S(type=T.STRING, description="Visible text of the option to select"),
                },
                required=["idx", "option"],
            ),
        ),
        types.FunctionDeclaration(
            name="check_box",
            description="Check/uncheck a checkbox or radio. state=true checks, false unchecks.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "idx": S(type=T.INTEGER),
                    "state": S(type=T.BOOLEAN),
                },
                required=["idx", "state"],
            ),
        ),
        types.FunctionDeclaration(
            name="upload_file",
            description="Upload a file to a file-input idx. Omit file_path to use the default resume.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "idx": S(type=T.INTEGER),
                    "file_path": S(type=T.STRING, description="Absolute path; optional"),
                },
                required=["idx"],
            ),
        ),
        types.FunctionDeclaration(
            name="scroll",
            description="Scroll the viewport up or down.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "direction": S(type=T.STRING, enum=["up", "down"]),
                    "pixels": S(type=T.INTEGER, description="Pixels to scroll (default 600)"),
                },
                required=["direction"],
            ),
        ),
        types.FunctionDeclaration(
            name="press_key",
            description="Press a key on whichever element has focus.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "key": S(type=T.STRING, description="Enter / Tab / Escape / ArrowDown / ArrowUp / Space"),
                },
                required=["key"],
            ),
        ),
        types.FunctionDeclaration(
            name="wait_for",
            description="Pause N seconds (max 15) for slow-loading content.",
            parameters=S(
                type=T.OBJECT,
                properties={"seconds": S(type=T.NUMBER)},
                required=["seconds"],
            ),
        ),
        types.FunctionDeclaration(
            name="screenshot_for_analysis",
            description="Force a fresh observation without performing any action.",
            parameters=S(
                type=T.OBJECT,
                properties={"reason": S(type=T.STRING)},
            ),
        ),
        types.FunctionDeclaration(
            name="done",
            description=(
                "Terminate the run. outcome MUST be one of: "
                "SUBMITTED | REVIEW_READY | NEEDS_MANUAL | FAILED."
            ),
            parameters=S(
                type=T.OBJECT,
                properties={
                    "outcome": S(type=T.STRING, enum=["SUBMITTED", "REVIEW_READY", "NEEDS_MANUAL", "FAILED"]),
                    "summary": S(type=T.STRING, description="≤80 char summary of the final state"),
                    "unseen_data_type": S(type=T.STRING, enum=UNSEEN_DATA_TYPES, description="Required if NEEDS_MANUAL"),
                    "failure_stage": S(type=T.STRING, enum=FAILURE_STAGES, description="Required if NEEDS_MANUAL or FAILED"),
                    "failed_field": S(type=T.STRING, description="Short field name (NEEDS_MANUAL)"),
                    "failure_reason": S(type=T.STRING, description="One-line reason"),
                },
                required=["outcome", "summary"],
            ),
        ),
    ]
    return types.Tool(function_declarations=decls)


_ACTION_TOOLS = _build_action_tools()


# ──────────────────────────────────────────────────────────────────────
# History rendering — compact step trace for the prompt
# ──────────────────────────────────────────────────────────────────────

def render_history(steps: list[dict], max_steps: int = 6) -> str:
    if not steps:
        return "(no prior steps)"
    tail = steps[-max_steps:]
    lines = []
    for s in tail:
        action = s.get("action", "?")
        args = s.get("args", {})
        result = s.get("result_hint", "")
        ok = "✓" if s.get("ok", True) else "✗"
        compact_args = ", ".join(f"{k}={v!r}" for k, v in args.items() if k not in ("text", "file_path"))
        # Truncate long args
        if "text" in args:
            t = args["text"]
            compact_args = (compact_args + ", " if compact_args else "") + f'text="{str(t)[:40]}"'
        if "file_path" in args:
            compact_args = (compact_args + ", " if compact_args else "") + f"file={Path(str(args['file_path'])).name}"
        lines.append(f"  {s.get('step', '?'):>3} {ok} {action}({compact_args})  — {result[:80]}")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────
# Planner
# ──────────────────────────────────────────────────────────────────────

DEFAULT_PRIMARY_MODEL = os.getenv("GEMINI_PRIMARY_MODEL", "gemini-2.5-flash-lite")


@dataclass
class PlannerCall:
    """Outcome of one plan() call."""
    raw_text: str
    function_name: str
    function_args: dict[str, Any]
    is_done: bool
    done_signal: Optional[DoneSignal] = None
    error: Optional[str] = None


class Planner:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_PRIMARY_MODEL,
        auto_submit: bool = False,
        thinking_budget: int = 1024,
    ):
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.system_prompt = planner_system_prompt(auto_submit=auto_submit)
        self.thinking_budget = thinking_budget
        self.tools = _ACTION_TOOLS

    def plan(
        self,
        *,
        task_brief: str,
        observation: PageObservation,
        observation_image: bytes,
        history: list[dict],
        candidate_data_block: str,
    ) -> PlannerCall:
        """Make one decision and return a PlannerCall."""
        user_text = self._build_user_message(
            task_brief, observation, history, candidate_data_block,
        )

        parts = [
            types.Part.from_text(text=user_text),
            types.Part.from_bytes(data=observation_image, mime_type="image/png"),
        ]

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
                    thinking_config=types.ThinkingConfig(thinking_budget=self.thinking_budget),
                ),
            )
        except Exception as e:
            logger.exception("Planner LLM call failed")
            return PlannerCall(
                raw_text="", function_name="", function_args={},
                is_done=False, error=f"llm_error: {e}",
            )

        return self._parse_response(response)

    # ── helpers ────────────────────────────────────────────────────────
    def _build_user_message(
        self,
        task_brief: str,
        observation: PageObservation,
        history: list[dict],
        candidate_data_block: str,
    ) -> str:
        return f"""TASK BRIEF
==========
{task_brief}

CANDIDATE DATA (use exactly — no invention)
============================================
{candidate_data_block}

RECENT STEPS (last 6)
=====================
{render_history(history, max_steps=6)}

CURRENT PAGE
============
URL:   {observation.url}
Title: {observation.title}
Scroll position: {observation.scroll_y}px of {observation.page_height}px

INTERACTIVE ELEMENTS (idx → kind / label / state)
================================================
{observation.render_index()}

The image below is a Set-of-Mark screenshot — each numbered box matches an
idx above. Pick exactly ONE function call. If you've completed the form
and reached the review page (or submitted), call done(). If a REQUIRED
field needs data not in the candidate block, call done(outcome="NEEDS_MANUAL", ...)."""

    def _parse_response(self, response) -> PlannerCall:
        try:
            candidate = response.candidates[0]
            parts = candidate.content.parts
        except Exception as e:
            return PlannerCall(
                raw_text=str(response), function_name="", function_args={},
                is_done=False, error=f"no_candidates: {e}",
            )

        raw_text_parts = []
        function_call = None
        for p in parts:
            if getattr(p, "function_call", None):
                function_call = p.function_call
                break
            if getattr(p, "text", None):
                raw_text_parts.append(p.text)
        raw_text = "\n".join(raw_text_parts).strip()

        if function_call is None:
            return PlannerCall(
                raw_text=raw_text, function_name="", function_args={},
                is_done=False, error="no_function_call_in_response",
            )

        name = function_call.name or ""
        # `args` may be a dict-like proto Struct; normalize to plain dict
        try:
            args = dict(function_call.args) if function_call.args else {}
        except Exception:
            args = {}

        if name == "done":
            outcome = (args.get("outcome") or "FAILED").upper()
            done = DoneSignal(
                outcome=outcome,
                summary=str(args.get("summary") or "")[:200],
                unseen_data_type=args.get("unseen_data_type") or None,
                failure_stage=args.get("failure_stage") or None,
                failed_field=str(args.get("failed_field") or "")[:120] or None,
                failure_reason=str(args.get("failure_reason") or args.get("summary") or "")[:300] or None,
            )
            return PlannerCall(
                raw_text=raw_text, function_name=name, function_args=args,
                is_done=True, done_signal=done,
            )

        if name not in ACTION_NAMES:
            return PlannerCall(
                raw_text=raw_text, function_name=name, function_args=args,
                is_done=False, error=f"unknown_action: {name}",
            )

        return PlannerCall(
            raw_text=raw_text, function_name=name, function_args=args,
            is_done=False,
        )
