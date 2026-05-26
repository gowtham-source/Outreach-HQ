"""LLM-driven Typst compile-error recovery.

When `typst compile` exits non-zero, we send the source + the stderr to
Gemini with a focused 'fix only the parse/render error, change nothing else'
prompt, get back a patched .typ source, and re-compile. We try up to
`MAX_REPAIR_ATTEMPTS` rounds before giving up and routing the job to
needs_manual_edit.

Common failures we see in practice:
  • Unescaped `#` inside content blocks
  • Lists that mix raw newlines with `+`/`-` markers
  • Stray closing braces from over-eager truncation
  • Missing semicolons in `#let foo = ( ... )` tuples
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Optional

from google import genai
from google.genai import types

from .token_tracker import track_call

logger = logging.getLogger(__name__)


REPAIR_MODEL  = os.getenv("RESUME_REPAIR_MODEL", "gemini-2.5-flash")
MAX_REPAIR_ATTEMPTS = 3


REPAIR_SYSTEM = """You are a Typst compiler expert. The user will give you a Typst source
file that fails to compile, plus the compiler's stderr.

Your job: produce a CORRECTED Typst source that compiles cleanly. Rules:
  - Output ONLY the full corrected Typst source. No prose, no markdown
    fences, no comments about what you changed.
  - Preserve the structure, content, and formatting of the original. Fix
    ONLY what the compiler complained about. Do NOT rewrite sections,
    don't shorten, don't change wording. Treat this as a syntactic patch.
  - Escape `#`, `@`, `$`, and `*` only when the compiler complains about
    them. Don't pre-emptively escape things that already work.
  - Keep all `#let`, `#import`, `#show`, and `#set` rules in their
    original positions.
  - If the error mentions an unclosed bracket / brace / parenthesis,
    find the closest matching pair and balance it.
  - If the error mentions an unknown function or variable, only rename
    it if the typo is obvious from context — otherwise leave it.

Return the entire file. No partial diffs.
"""


def repair_typst_source(
    *,
    api_key: str,
    typst_source: str,
    stderr: str,
    job_id: Optional[int] = None,
    attempt_no: int = 1,
) -> Optional[str]:
    """Ask Gemini to fix the source. Returns patched source or None on failure."""
    client = genai.Client(api_key=api_key)

    # Trim stderr — only the first few errors matter
    stderr_snippet = "\n".join(stderr.splitlines()[:40])[:4000]
    source_snippet = typst_source[:18000]   # keep prompt bounded

    user = f"""COMPILER STDERR
================
{stderr_snippet}

TYPST SOURCE
=============
{source_snippet}

Output the full corrected Typst source now.
"""

    try:
        response = track_call(
            task="resume.repair",
            sub_task=f"attempt_{attempt_no}",
            model=REPAIR_MODEL,
            job_id=job_id,
            request_summary=f"repair typst (attempt {attempt_no})",
            call=lambda: client.models.generate_content(
                model=REPAIR_MODEL,
                contents=[types.Content(role="user", parts=[types.Part.from_text(text=user)])],
                config=types.GenerateContentConfig(
                    system_instruction=REPAIR_SYSTEM,
                    temperature=0.0,
                    thinking_config=types.ThinkingConfig(thinking_budget=2048),
                ),
            ),
        )
    except Exception as e:
        logger.warning("repair call failed: %s", e)
        return None

    try:
        text_parts = []
        for p in response.candidates[0].content.parts:
            if getattr(p, "text", None):
                text_parts.append(p.text)
        text = "\n".join(text_parts).strip()
    except Exception:
        return None

    # Strip a fenced ```typst block if the model added one anyway.
    m = re.match(r"^```(?:typst|typ)?\s*\n(.*?)\n```\s*$", text, re.DOTALL)
    if m:
        text = m.group(1)
    return text or None


def compile_with_repair(
    *,
    api_key: str,
    typst_source: str,
    typ_path: Path,
    pdf_path: Path,
    job_id: Optional[int] = None,
    max_attempts: int = MAX_REPAIR_ATTEMPTS,
) -> dict:
    """Write source → compile → if fail, repair-loop. Returns:
        {
          ok:               bool,
          pdf_path:         Path,
          final_source:     str,
          attempts:         int,    # 0 = first try worked
          repair_log:       list[{stderr, model}],
        }
    """
    typ_path.parent.mkdir(parents=True, exist_ok=True)
    current_source = typst_source
    repair_log: list[dict] = []
    last_stderr = ""

    for attempt in range(max_attempts + 1):   # +1 because the first try doesn't count
        typ_path.write_text(current_source, encoding="utf-8")
        try:
            result = subprocess.run(
                ["typst", "compile", str(typ_path), str(pdf_path)],
                capture_output=True, text=True, timeout=60,
            )
        except FileNotFoundError:
            return {
                "ok": False,
                "pdf_path": pdf_path,
                "final_source": current_source,
                "attempts": attempt,
                "repair_log": repair_log,
                "error": "typst binary not found in PATH",
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "pdf_path": pdf_path,
                "final_source": current_source,
                "attempts": attempt,
                "repair_log": repair_log,
                "error": "typst compile timeout (60s)",
            }

        if result.returncode == 0:
            return {
                "ok": True,
                "pdf_path": pdf_path,
                "final_source": current_source,
                "attempts": attempt,
                "repair_log": repair_log,
                "error": None,
            }

        # Failed — try repair (unless we're out of attempts)
        last_stderr = (result.stderr or "").strip() or "(no stderr)"
        if attempt >= max_attempts:
            break

        logger.warning("typst compile failed (attempt %d); invoking LLM repair", attempt + 1)
        patched = repair_typst_source(
            api_key=api_key,
            typst_source=current_source,
            stderr=last_stderr,
            job_id=job_id,
            attempt_no=attempt + 1,
        )
        if not patched or patched.strip() == current_source.strip():
            logger.warning("repair returned no useful patch; aborting")
            repair_log.append({
                "attempt": attempt + 1,
                "stderr":  last_stderr[:1500],
                "model":   REPAIR_MODEL,
                "outcome": "no_patch",
            })
            break

        repair_log.append({
            "attempt": attempt + 1,
            "stderr":  last_stderr[:1500],
            "model":   REPAIR_MODEL,
            "outcome": "patched",
            "delta_bytes": len(patched) - len(current_source),
        })
        current_source = patched

    return {
        "ok": False,
        "pdf_path": pdf_path,
        "final_source": current_source,
        "attempts": max_attempts,
        "repair_log": repair_log,
        "error": last_stderr[:1500],
    }
