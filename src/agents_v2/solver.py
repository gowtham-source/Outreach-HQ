"""v2 Solver — recovery agent (Gemini 3.1 Flash Lite).

Triggered when the primary planner is stuck. Gets:
  - the full step trajectory
  - the PREVIOUS snapshot text
  - the CURRENT snapshot text
  - a line-level DIFF between the two
  - 1-2 annotated screenshots (only when visual orientation helps)

Returns EITHER a small recovery plan (1-5 action strings) OR a terminal
done() call.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from google import genai
from google.genai import types

from .actions import (
    ACTION_NAMES, UNSEEN_DATA_TYPES, FAILURE_STAGES, DoneSignal,
)
from .prompts import solver_system_prompt
from .snapshot import Snapshot, diff_snapshots

logger = logging.getLogger(__name__)


DEFAULT_SOLVER_MODEL = os.getenv("GEMINI_SOLVER_MODEL", "gemini-3.1-flash-lite")


# ──────────────────────────────────────────────────────────────────────
# Tool grammar — just two functions
# ──────────────────────────────────────────────────────────────────────

def _build_solver_tools() -> types.Tool:
    S = types.Schema
    T = types.Type
    return types.Tool(function_declarations=[
        types.FunctionDeclaration(
            name="recovery_plan",
            description=("Propose 1-5 action strings to execute next. Each action "
                         "is a string like 'click(@e7)' or 'fill(@e3, \"Gowtham\")'."),
            parameters=S(
                type=T.OBJECT,
                properties={
                    "actions":   S(type=T.ARRAY, items=S(type=T.STRING)),
                    "reasoning": S(type=T.STRING),
                },
                required=["actions"],
            ),
        ),
        types.FunctionDeclaration(
            name="done",
            description="Terminate when recovery is impossible.",
            parameters=S(
                type=T.OBJECT,
                properties={
                    "outcome":          S(type=T.STRING, enum=["NEEDS_MANUAL", "FAILED"]),
                    "summary":          S(type=T.STRING),
                    "unseen_data_type": S(type=T.STRING, enum=UNSEEN_DATA_TYPES),
                    "failure_stage":    S(type=T.STRING, enum=FAILURE_STAGES),
                    "failed_field":     S(type=T.STRING),
                    "failure_reason":   S(type=T.STRING),
                },
                required=["outcome", "summary"],
            ),
        ),
    ])


_SOLVER_TOOLS = _build_solver_tools()


# ──────────────────────────────────────────────────────────────────────
# Result types
# ──────────────────────────────────────────────────────────────────────

@dataclass
class RecoveryAction:
    name: str
    args: dict[str, Any]


@dataclass
class SolverResult:
    reasoning: str = ""
    recovery_plan: list[RecoveryAction] = field(default_factory=list)
    done_signal: Optional[DoneSignal] = None
    error: Optional[str] = None


# ──────────────────────────────────────────────────────────────────────
# Action-string parser
# Accepts forms like:
#   click(@e3)
#   fill(@e2, "Gowtham")
#   select_option(@e9, "Yes")
#   find_role(role="button", name="Apply", action="click")
#   wait_for(text="Application submitted")
#   scroll(direction="down", pixels=800)
# ──────────────────────────────────────────────────────────────────────

_FN_RE = re.compile(r"^\s*([a-z_]+)\s*\((.*)\)\s*$", re.DOTALL)


def parse_action_string(s: str) -> Optional[RecoveryAction]:
    if not s:
        return None
    m = _FN_RE.match(s.strip())
    if not m:
        return None
    name = m.group(1)
    body = m.group(2).strip()
    if name not in ACTION_NAMES:
        return None
    args: dict[str, Any] = {}
    if not body:
        return RecoveryAction(name=name, args=args)

    # Tokenise comma-separated, respecting "..." quotes
    parts: list[str] = []
    buf, in_str, esc = "", False, False
    for ch in body:
        if esc:
            buf += ch; esc = False; continue
        if ch == "\\":
            buf += ch; esc = True; continue
        if ch == '"':
            buf += ch; in_str = not in_str; continue
        if ch == "," and not in_str:
            parts.append(buf.strip()); buf = ""; continue
        buf += ch
    if buf.strip():
        parts.append(buf.strip())

    # Positional ref / opt for click(@e3) and fill(@e3, "txt")
    for i, p in enumerate(parts):
        if "=" in p and not p.startswith('"') and not p.startswith("@"):
            k, v = p.split("=", 1)
            args[k.strip()] = _coerce(v.strip())
            continue
        # Positional
        if i == 0 and p.startswith("@"):
            args["ref"] = p
        elif i == 0:
            # Some actions take URL/direction first
            args.setdefault("_pos0", _coerce(p))
        elif i == 1:
            args.setdefault("_pos1", _coerce(p))
        elif i == 2:
            args.setdefault("_pos2", _coerce(p))

    # Map positional → named depending on the action
    _map_positional(name, args)

    return RecoveryAction(name=name, args=args)


def _coerce(v: str) -> Any:
    s = v.strip()
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1].replace('\\"', '"').replace("\\'", "'")
    if s.lower() == "true":  return True
    if s.lower() == "false": return False
    try:
        if "." in s: return float(s)
        return int(s)
    except ValueError:
        return s


def _map_positional(name: str, args: dict) -> None:
    """Coerce _pos0/_pos1/_pos2 → the right kwargs for each action."""
    p0 = args.pop("_pos0", None)
    p1 = args.pop("_pos1", None)
    p2 = args.pop("_pos2", None)

    if name == "navigate":
        if p0 is not None and "url" not in args: args["url"] = p0
    elif name == "click":
        if p0 is not None and "ref" not in args: args["ref"] = p0
    elif name in ("fill", "type_text"):
        if p0 is not None and "ref" not in args:  args["ref"] = p0
        if p1 is not None and "text" not in args: args["text"] = p1
    elif name == "select_option":
        if p0 is not None and "ref" not in args:    args["ref"] = p0
        if p1 is not None and "option" not in args: args["option"] = p1
    elif name == "check":
        if p0 is not None and "ref" not in args:   args["ref"] = p0
        if p1 is not None and "state" not in args: args["state"] = p1
    elif name == "upload_file":
        if p0 is not None and "ref" not in args:        args["ref"] = p0
        if p1 is not None and "file_path" not in args:  args["file_path"] = p1
    elif name == "scroll":
        if p0 is not None and "direction" not in args: args["direction"] = p0
        if p1 is not None and "pixels" not in args:    args["pixels"] = p1
    elif name == "press_key":
        if p0 is not None and "key" not in args: args["key"] = p0


# ──────────────────────────────────────────────────────────────────────
# Solver
# ──────────────────────────────────────────────────────────────────────

class Solver:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_SOLVER_MODEL,
        thinking_budget: int = 1024,
    ):
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.system_prompt = solver_system_prompt()
        self.thinking_budget = thinking_budget

    def recover(
        self,
        *,
        task_brief: str,
        candidate_data_block: str,
        history: list[dict],
        prev_snapshot: Optional[Snapshot],
        curr_snapshot: Optional[Snapshot],
        last_images: Optional[list[bytes]] = None,
        stuck_reason: str = "",
    ) -> SolverResult:

        # Compose the user message
        diff = (
            diff_snapshots(prev_snapshot, curr_snapshot)
            if (prev_snapshot and curr_snapshot)
            else "(no prior snapshot)"
        )

        prev_text = prev_snapshot.text if prev_snapshot else "(none)"
        curr_text = curr_snapshot.text if curr_snapshot else "(none)"

        user_text = f"""STUCK REASON
============
{stuck_reason}

TASK BRIEF
==========
{task_brief}

CANDIDATE DATA
==============
{candidate_data_block}

STEP TRAJECTORY (last 12)
=========================
{_render_trajectory(history, n=12)}

PREVIOUS SNAPSHOT
=================
URL:   {prev_snapshot.url if prev_snapshot else '—'}
{prev_text[:2500]}

CURRENT SNAPSHOT
================
URL:   {curr_snapshot.url if curr_snapshot else '—'}
{curr_text[:2500]}

DIFF (prev → curr)
==================
{diff}

Decide ONE of:
- recovery_plan(actions=[1-5 action strings])
- done(outcome=NEEDS_MANUAL|FAILED, summary=..., ...)
"""

        parts: list = [types.Part.from_text(text=user_text)]
        for img in (last_images or [])[-2:]:
            try:
                parts.append(types.Part.from_bytes(data=img, mime_type="image/png"))
            except Exception:
                pass

        try:
            response = self.client.models.generate_content(
                model=self.model,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    tools=[_SOLVER_TOOLS],
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(mode="ANY"),
                    ),
                    temperature=0.1,
                    thinking_config=types.ThinkingConfig(thinking_budget=self.thinking_budget),
                ),
            )
        except Exception as e:
            logger.exception("Solver LLM call failed")
            return SolverResult(error=f"llm_error: {e}")

        return self._parse(response)

    def _parse(self, response) -> SolverResult:
        try:
            parts = response.candidates[0].content.parts
        except Exception as e:
            return SolverResult(error=f"no_candidates: {e}")

        function_call = None
        reasoning_text = []
        for p in parts:
            if getattr(p, "function_call", None):
                function_call = p.function_call
                break
            if getattr(p, "text", None):
                reasoning_text.append(p.text)
        reasoning = "\n".join(reasoning_text).strip()

        if function_call is None:
            return SolverResult(reasoning=reasoning, error="no_function_call")

        name = function_call.name
        try:
            args = dict(function_call.args) if function_call.args else {}
        except Exception:
            args = {}

        if name == "done":
            outcome = (args.get("outcome") or "FAILED").upper()
            return SolverResult(
                reasoning=reasoning,
                done_signal=DoneSignal(
                    outcome=outcome,
                    summary=str(args.get("summary") or "")[:200],
                    unseen_data_type=args.get("unseen_data_type") or None,
                    failure_stage=args.get("failure_stage") or None,
                    failed_field=str(args.get("failed_field") or "")[:120] or None,
                    failure_reason=str(args.get("failure_reason") or args.get("summary") or "")[:300] or None,
                ),
            )

        if name == "recovery_plan":
            action_strings = list(args.get("actions") or [])
            plan: list[RecoveryAction] = []
            for s in action_strings[:5]:
                parsed = parse_action_string(str(s))
                if parsed:
                    plan.append(parsed)
                else:
                    logger.warning("solver action_string unparseable: %r", s)
            return SolverResult(
                reasoning=args.get("reasoning", "") or reasoning,
                recovery_plan=plan,
            )

        return SolverResult(reasoning=reasoning, error=f"unknown_function: {name}")


def _render_trajectory(history: list[dict], n: int = 12) -> str:
    if not history:
        return "(no steps yet)"
    lines = []
    for s in history[-n:]:
        ok = "✓" if s.get("ok", True) else "✗"
        action = s.get("action", "?")
        args = s.get("args") or {}
        compact = ", ".join(f"{k}={v!r}" for k, v in args.items() if v not in (None, ""))
        hint = (s.get("result_hint") or "")[:80]
        lines.append(f"  {s.get('step', '?'):>3} {ok} {action}({compact[:120]})  — {hint}")
    return "\n".join(lines)
