"""Centralized LLM token + cost tracking.

Every Gemini call in the codebase should be wrapped with `track(...)`. It
logs:
  - which task fired the call (e.g. 'resume.write', 'outreach.research')
  - which model
  - input / output / reasoning tokens
  - precomputed USD cost (from PRICING table below)
  - per-job correlation when applicable

Two usage patterns:

  1. Wrap a generate_content call:
        from src.token_tracker import track_call
        resp = track_call(
            task="resume.write",
            model="gemini-2.5-flash-lite",
            job_id=job_id,
            call=lambda: client.models.generate_content(...),
        )

  2. Manually log usage you already have:
        from src.token_tracker import log_usage
        log_usage(task="outreach.research", model=..., input_tokens=..., ...)

The pricing table is per-1M-token in USD. Update when Google changes prices.
"""

from __future__ import annotations

import contextvars
import logging
import os
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from . import db

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────
# Pricing (USD per 1M tokens) — Google Gemini, verified 2026-05 against
# https://ai.google.dev/gemini-api/docs/pricing
#
# Models that bill differently above 200k input tokens use "input_long"
# and "output_long" keys. compute_cost() picks the right tier based on
# the actual input_tokens value.
#
# Audio input is billed separately on some Flash models — captured in
# "input_audio" but only used when caller passes input_audio_tokens.
# (We don't differentiate today; the standard input rate is used.)
#
# Add new models here when you start using them; unknown models cost 0
# (you'll still see them logged in jb_token_usage, just with cost=0).
# ─────────────────────────────────────────────────────────────────────

PRICING: dict[str, dict[str, float]] = {
    # ── 2.5 family — standard rates ────────────────────────────────
    "gemini-2.5-flash-lite": {"input": 0.10, "output":  0.40},
    "gemini-2.5-flash":      {"input": 0.30, "output":  2.50},
    "gemini-2.5-pro": {
        # Tiered: ≤200k input tokens, then a bump.
        "input":       1.25, "output":       10.00,
        "input_long":  2.50, "output_long":  15.00,
        "long_threshold": 200_000,
    },

    # ── 3.x family ─────────────────────────────────────────────────
    "gemini-3.1-flash-lite": {"input": 0.25, "output":  1.50},
    "gemini-3.5-flash":      {"input": 1.50, "output":  9.00},
    "gemini-3.1-pro-preview": {
        "input":       2.00, "output":       12.00,
        "input_long":  4.00, "output_long":  18.00,
        "long_threshold": 200_000,
    },
    # Common aliases agents in this repo may emit
    "gemini-3-pro":          {"input": 2.00, "output": 12.00,
                              "input_long": 4.00, "output_long": 18.00,
                              "long_threshold": 200_000},
    "gemini-3.1-flash":      {"input": 1.50, "output":  9.00},

    # ── Legacy 1.5 family (kept for jobs scored before the migration) ──
    "gemini-1.5-flash":      {"input": 0.075, "output": 0.30},
    "gemini-1.5-pro":        {"input": 1.25,  "output": 5.00},

    # ── Gemma open models — free on the API ────────────────────────
    "gemma-3-27b-it":        {"input": 0.0,   "output": 0.0},
    "gemma-4-26b-a4b-it":    {"input": 0.0,   "output": 0.0},
}


def compute_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """Cost in USD for one call. Handles the >200k context-window bump on
    Pro models (Gemini 2.5 Pro, Gemini 3.x Pro)."""
    rates = PRICING.get(model)
    if not rates:
        # Prefix match (e.g. 'gemini-2.5-flash-lite-001' → known base)
        for known, r in PRICING.items():
            if model.startswith(known):
                rates = r
                break
    if not rates:
        return 0.0

    threshold = rates.get("long_threshold")
    if threshold and input_tokens > threshold:
        in_rate  = rates.get("input_long",  rates["input"])
        out_rate = rates.get("output_long", rates["output"])
    else:
        in_rate  = rates["input"]
        out_rate = rates["output"]
    return (
        (input_tokens  / 1_000_000) * in_rate
        + (output_tokens / 1_000_000) * out_rate
    )


# ─────────────────────────────────────────────────────────────────────
# Service-run context — set by service.py, consumed by every track_call
# so we can attribute a call to the run that fired it.
# ─────────────────────────────────────────────────────────────────────

_current_run_id: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "service_run_id", default=None,
)

_current_job_id: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "tracker_job_id", default=None,
)


@contextmanager
def service_run(run_id: int) -> Iterator[None]:
    """Bind a service_run_id so subsequent track_call() calls record it."""
    tok = _current_run_id.set(run_id)
    try:
        yield
    finally:
        _current_run_id.reset(tok)


@contextmanager
def for_job(job_id: int) -> Iterator[None]:
    """Bind a job_id for the duration of a block — every LLM call inside
    will attribute its tokens to this job."""
    tok = _current_job_id.set(job_id)
    try:
        yield
    finally:
        _current_job_id.reset(tok)


# ─────────────────────────────────────────────────────────────────────
# Token extraction — Gemini API responses
# ─────────────────────────────────────────────────────────────────────

def _extract_tokens(response: Any) -> tuple[int, int, int, int]:
    """Return (input_tokens, output_tokens, reasoning_tokens, cached_tokens).
    Tolerant to the shape of google-genai SDK responses."""
    inp = out = reasoning = cached = 0
    um = getattr(response, "usage_metadata", None) or getattr(response, "usageMetadata", None)
    if um:
        inp       = int(getattr(um, "prompt_token_count",     0) or getattr(um, "promptTokenCount",     0) or 0)
        out       = int(getattr(um, "candidates_token_count", 0) or getattr(um, "candidatesTokenCount", 0) or 0)
        reasoning = int(getattr(um, "thoughts_token_count",   0) or getattr(um, "thoughtsTokenCount",   0) or 0)
        cached    = int(getattr(um, "cached_content_token_count", 0)
                        or getattr(um, "cachedContentTokenCount", 0) or 0)
    return inp, out, reasoning, cached


# ─────────────────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────────────────

def log_usage(
    *,
    task: str,
    model: str,
    input_tokens: int,
    output_tokens: int,
    reasoning_tokens: int = 0,
    cached_tokens: int = 0,
    latency_ms: Optional[int] = None,
    sub_task: Optional[str] = None,
    provider: str = "google",
    job_id: Optional[int] = None,
    resume_id: Optional[int] = None,
    outreach_id: Optional[int] = None,
    attempt_id: Optional[int] = None,
    error: Optional[str] = None,
    request_summary: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> Optional[int]:
    """Insert a row into jb_token_usage. Returns the row id, or None on failure
    (we never want token logging to crash the caller)."""
    job_id      = job_id      if job_id is not None else _current_job_id.get()
    run_id      = _current_run_id.get()
    cost        = compute_cost(model, input_tokens, output_tokens)
    summary     = (request_summary or "")[:300] or None

    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jb_token_usage (
                        service_run_id, task, sub_task, model, provider,
                        input_tokens, output_tokens, reasoning_tokens, cached_tokens,
                        cost_usd, latency_ms, job_id, resume_id, outreach_id, attempt_id,
                        error, request_summary, metadata
                    ) VALUES (
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s,
                        %s, %s, %s
                    ) RETURNING id
                    """,
                    (
                        run_id, task, sub_task, model, provider,
                        int(input_tokens), int(output_tokens),
                        int(reasoning_tokens), int(cached_tokens),
                        round(cost, 6), latency_ms,
                        job_id, resume_id, outreach_id, attempt_id,
                        error, summary,
                        _to_jsonb(metadata),
                    ),
                )
                return cur.fetchone()[0]
    except Exception as e:
        logger.warning("token_tracker.log_usage failed (non-fatal): %s", e)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def track_call(
    *,
    task: str,
    model: str,
    call: Callable[[], Any],
    sub_task: Optional[str] = None,
    job_id: Optional[int] = None,
    request_summary: Optional[str] = None,
    metadata: Optional[dict] = None,
) -> Any:
    """Run `call()` and log token usage from its response.

    The `call` callable must return a google-genai response with a usage_metadata
    attribute (which `client.models.generate_content` does)."""
    t0 = time.perf_counter()
    err: Optional[str] = None
    response: Any = None
    try:
        response = call()
        return response
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
        raise
    finally:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        inp = out = thinking = cached = 0
        if response is not None:
            inp, out, thinking, cached = _extract_tokens(response)
        log_usage(
            task=task, sub_task=sub_task, model=model,
            input_tokens=inp, output_tokens=out,
            reasoning_tokens=thinking, cached_tokens=cached,
            latency_ms=latency_ms, job_id=job_id,
            error=err, request_summary=request_summary, metadata=metadata,
        )


# ─────────────────────────────────────────────────────────────────────
# Service-run lifecycle helpers
# ─────────────────────────────────────────────────────────────────────

def start_service_run(mode: str = "service", config: Optional[dict] = None) -> Optional[int]:
    """Insert a new row in jb_service_runs and return its id."""
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO jb_service_runs (mode, status, config)
                    VALUES (%s, 'running', %s)
                    RETURNING id
                    """,
                    (mode, _to_jsonb(config)),
                )
                return cur.fetchone()[0]
    except Exception as e:
        logger.warning("start_service_run failed (non-fatal): %s", e)
        return None
    finally:
        try:
            conn.close()
        except Exception:
            pass


def finish_service_run(
    run_id: Optional[int],
    *,
    status: str = "succeeded",
    summary: Optional[dict] = None,
    error: Optional[str] = None,
) -> None:
    if run_id is None:
        return
    try:
        conn = db.get_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE jb_service_runs
                       SET completed_at = NOW(),
                           status       = %s,
                           summary      = %s,
                           error        = %s
                     WHERE id = %s
                    """,
                    (status, _to_jsonb(summary), error, run_id),
                )
    except Exception as e:
        logger.warning("finish_service_run failed: %s", e)
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────
# Small helpers
# ─────────────────────────────────────────────────────────────────────

def _to_jsonb(d: Any) -> Optional[str]:
    if d is None:
        return None
    import json
    try:
        return json.dumps(d, default=str)
    except Exception:
        return None


# ─────────────────────────────────────────────────────────────────────
# Cost-by-X analytics (used by the dashboard and CLI)
# ─────────────────────────────────────────────────────────────────────

def totals(since_days: int = 7) -> dict:
    """Return rolled-up cost / token usage for the last N days."""
    try:
        conn = db.get_connection()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COALESCE(SUM(input_tokens),  0),
                       COALESCE(SUM(output_tokens), 0),
                       COALESCE(SUM(cost_usd),      0)::NUMERIC(12,4),
                       COUNT(*)
                  FROM jb_token_usage
                 WHERE occurred_at >= NOW() - INTERVAL '%s days'
                """,
                (since_days,),
            )
            row = cur.fetchone()
            return {
                "input_tokens":  int(row[0]),
                "output_tokens": int(row[1]),
                "cost_usd":      float(row[2]),
                "calls":         int(row[3]),
                "since_days":    since_days,
            }
    finally:
        conn.close()
