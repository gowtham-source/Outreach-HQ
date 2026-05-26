"""v2 Planner — Gemini 2.5 Flash Lite, TEXT-only context.

No vision tokens in the steady-state loop. The planner sees:
  - task brief + candidate data
  - current accessibility-tree snapshot (text)
  - last few steps (compact trace)

Output: ONE function call from a tool grammar that mirrors `actions.py`.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from google import genai
from google.genai import types

from .actions import (
    ACTION_NAMES, UNSEEN_DATA_TYPES, FAILURE_STAGES, DoneSignal,
)
from .prompts import planner_system_prompt
from .snapshot import Snapshot

logger = logging.getLogger(__name__)


DEFAULT_PRIMARY_MODEL = os.getenv("GEMINI_PRIMARY_MODEL", "gemini-2.5-flash-lite")


# ──────────────────────────────────────────────────────────────────────
# Tool grammar
# ──────────────────────────────────────────────────────────────────────

def _build_tools() -> types.Tool:
    S = types.Schema
    T = types.Type

    decls = [
        types.FunctionDeclaration(
            name="navigate",
            description="Navigate to a URL. Use only for retries or unrelated links.",
            parameters=S(type=T.OBJECT,
                         properties={"url": S(type=T.STRING)},
                         required=["url"]),
        ),
        types.FunctionDeclaration(
            name="click",
            description="Click the element with the given ref (e.g. '@e3').",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING)},
                         required=["ref"]),
        ),
        types.FunctionDeclaration(
            name="fill",
            description="Clear and set value of a textbox/textarea via the native setter.",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING),
                                     "text": S(type=T.STRING)},
                         required=["ref", "text"]),
        ),
        types.FunctionDeclaration(
            name="type_text",
            description="Type characters with real keystrokes — for autocompletes / comboboxes.",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING),
                                     "text": S(type=T.STRING)},
                         required=["ref", "text"]),
        ),
        types.FunctionDeclaration(
            name="select_option",
            description="Pick an option in a <select> or custom combobox (matched by visible text).",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING),
                                     "option": S(type=T.STRING)},
                         required=["ref", "option"]),
        ),
        types.FunctionDeclaration(
            name="check",
            description="Set checkbox/radio state. state=true checks, false unchecks.",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING),
                                     "state": S(type=T.BOOLEAN)},
                         required=["ref", "state"]),
        ),
        types.FunctionDeclaration(
            name="upload_file",
            description="Upload the resume PDF to a file input. Omit file_path to use the default.",
            parameters=S(type=T.OBJECT,
                         properties={"ref": S(type=T.STRING),
                                     "file_path": S(type=T.STRING)},
                         required=["ref"]),
        ),
        types.FunctionDeclaration(
            name="scroll",
            description="Scroll the viewport.",
            parameters=S(type=T.OBJECT,
                         properties={"direction": S(type=T.STRING, enum=["up", "down"]),
                                     "pixels": S(type=T.INTEGER)},
                         required=["direction"]),
        ),
        types.FunctionDeclaration(
            name="press_key",
            description="Press a key (Enter, Tab, Escape, ArrowDown, etc) at current focus.",
            parameters=S(type=T.OBJECT,
                         properties={"key": S(type=T.STRING)},
                         required=["key"]),
        ),
        types.FunctionDeclaration(
            name="wait_for",
            description=("Wait for a condition. Supply ONE of: text, url, "
                         "load_state (load/domcontentloaded/networkidle), fn, seconds."),
            parameters=S(type=T.OBJECT,
                         properties={
                             "text":       S(type=T.STRING),
                             "url":        S(type=T.STRING),
                             "load_state": S(type=T.STRING, enum=["load", "domcontentloaded", "networkidle"]),
                             "fn":         S(type=T.STRING),
                             "seconds":    S(type=T.NUMBER),
                         }),
        ),
        types.FunctionDeclaration(
            name="snapshot",
            description="Force a fresh accessibility-tree snapshot without performing any action.",
            parameters=S(type=T.OBJECT,
                         properties={"reason": S(type=T.STRING)}),
        ),
        types.FunctionDeclaration(
            name="find_role",
            description="Semantic locator: find an element by ARIA role (+ optional accessible name).",
            parameters=S(type=T.OBJECT,
                         properties={"role":   S(type=T.STRING),
                                     "name":   S(type=T.STRING),
                                     "action": S(type=T.STRING, enum=["click", "fill", "type", "check", "uncheck", "select"]),
                                     "value":  S(type=T.STRING)},
                         required=["role", "action"]),
        ),
        types.FunctionDeclaration(
            name="find_text",
            description="Semantic locator: find an element whose accessible name contains text.",
            parameters=S(type=T.OBJECT,
                         properties={"text":   S(type=T.STRING),
                                     "action": S(type=T.STRING, enum=["click", "fill", "type", "check", "uncheck", "select"]),
                                     "value":  S(type=T.STRING)},
                         required=["text", "action"]),
        ),
        types.FunctionDeclaration(
            name="find_label",
            description="Semantic locator: find a form control by its label.",
            parameters=S(type=T.OBJECT,
                         properties={"label":  S(type=T.STRING),
                                     "action": S(type=T.STRING, enum=["fill", "type", "check", "uncheck", "select", "click"]),
                                     "value":  S(type=T.STRING)},
                         required=["label", "action"]),
        ),
        types.FunctionDeclaration(
            name="done",
            description=("Terminate. outcome ∈ SUBMITTED | REVIEW_READY | "
                         "NEEDS_MANUAL | FAILED."),
            parameters=S(
                type=T.OBJECT,
                properties={
                    "outcome":           S(type=T.STRING, enum=["SUBMITTED", "REVIEW_READY", "NEEDS_MANUAL", "FAILED"]),
                    "summary":           S(type=T.STRING),
                    "unseen_data_type":  S(type=T.STRING, enum=UNSEEN_DATA_TYPES),
                    "failure_stage":     S(type=T.STRING, enum=FAILURE_STAGES),
                    "failed_field":      S(type=T.STRING),
                    "failure_reason":    S(type=T.STRING),
                },
                required=["outcome", "summary"],
            ),
        ),
    ]
    return types.Tool(function_declarations=decls)


_TOOLS = _build_tools()


# ──────────────────────────────────────────────────────────────────────
# Result
# ──────────────────────────────────────────────────────────────────────

@dataclass
class PlannerCall:
    raw_text: str
    function_name: str
    function_args: dict[str, Any]
    is_done: bool
    done_signal: Optional[DoneSignal] = None
    error: Optional[str] = None


# ──────────────────────────────────────────────────────────────────────
# History rendering
# ──────────────────────────────────────────────────────────────────────

def render_history(steps: list[dict], max_steps: int = 8) -> str:
    if not steps:
        return "(no prior steps)"
    tail = steps[-max_steps:]
    lines = []
    for s in tail:
        ok = "✓" if s.get("ok", True) else "✗"
        action = s.get("action", "?")
        args = s.get("args") or {}
        hint = (s.get("result_hint") or "")[:80]
        compact = ", ".join(
            f"{k}={v!r}" for k, v in args.items()
            if k not in ("text", "file_path") and v not in (None, "")
        )
        if "text" in args:
            compact = (compact + ", " if compact else "") + f'text="{str(args["text"])[:40]}"'
        if "file_path" in args:
            compact = (compact + ", " if compact else "") + f"file={Path(str(args['file_path'])).name}"
        lines.append(f"  {s.get('step', '?'):>3} {ok} {action}({compact})  — {hint}")
    return "\n".join(lines)


# ──────────────────────────────────────────────────────────────────────
# Planner
# ──────────────────────────────────────────────────────────────────────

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
        self.tools = _TOOLS

    def plan(
        self,
        *,
        task_brief: str,
        snapshot: Snapshot,
        history: list[dict],
        candidate_data_block: str,
    ) -> PlannerCall:
        user_text = self._build_user_message(
            task_brief, snapshot, history, candidate_data_block,
        )

        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=user_text)],
                )],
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

    # ── helpers ────────────────────────────────────────────────────
    def _build_user_message(
        self,
        task_brief: str,
        snapshot: Snapshot,
        history: list[dict],
        candidate_data_block: str,
    ) -> str:
        return f"""TASK BRIEF
==========
{task_brief}

CANDIDATE DATA (use exactly — no invention)
============================================
{candidate_data_block}

RECENT STEPS (last 8)
=====================
{render_history(history, max_steps=8)}

CURRENT PAGE
============
URL:   {snapshot.url}
Title: {snapshot.title}

ACCESSIBILITY-TREE SNAPSHOT
===========================
{snapshot.text}

Pick exactly ONE function call. Use refs (@eN) from the snapshot above —
they go stale the moment the page changes. If a required field needs data
not in the candidate block, call done(outcome="NEEDS_MANUAL", ...).
"""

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
