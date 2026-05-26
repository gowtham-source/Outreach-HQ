"""First-class wait primitives.

The dominant failure mode of v1 was bad timing — actions racing with
React re-renders, navigations, dropdown expansions. v2 makes waiting a
first-class action with five variants matching agent-browser's CLI:

  wait_for(text="...")          — until the text appears anywhere on the page
  wait_for(url="**/dash")       — until window.location matches a glob
  wait_for(load_state="networkidle")  — load / domcontentloaded / networkidle
  wait_for(fn="window.ready")   — until the JS expression is truthy
  wait_for(seconds=2.5)         — dumb sleep (last resort)
"""

from __future__ import annotations

import fnmatch
import logging
import time
from typing import Optional

from .actions import ActionResult

logger = logging.getLogger(__name__)


def wait_for(driver,
             text: Optional[str] = None,
             url: Optional[str] = None,
             load_state: Optional[str] = None,
             fn: Optional[str] = None,
             seconds: Optional[float] = None,
             timeout: float = 25.0,
             poll: float = 0.4,
             **_) -> ActionResult:
    """One unified entry point — pick whichever criteria matches."""

    if seconds is not None and seconds > 0:
        s = max(0.0, min(30.0, float(seconds)))
        time.sleep(s)
        return ActionResult(
            ok=True, action="wait_for", args={"seconds": s},
            state_change_hint=f"waited {s}s",
        )

    deadline = time.time() + timeout

    if text:
        target = text.lower()
        while time.time() < deadline:
            try:
                body = driver.execute_script(
                    "return document.body ? document.body.innerText : '';"
                ) or ""
                if target in body.lower():
                    return ActionResult(
                        ok=True, action="wait_for", args={"text": text},
                        state_change_hint=f"text appeared: {text[:40]!r}",
                    )
            except Exception:
                pass
            time.sleep(poll)
        return ActionResult(
            ok=False, action="wait_for", args={"text": text},
            reason=f"text {text!r} did not appear within {timeout}s",
            raised="WaitTimeout",
        )

    if url:
        pattern = url
        while time.time() < deadline:
            try:
                curr = driver.current_url or ""
                if fnmatch.fnmatch(curr, pattern) or pattern in curr:
                    return ActionResult(
                        ok=True, action="wait_for", args={"url": url},
                        state_change_hint=f"URL matched: {curr}",
                    )
            except Exception:
                pass
            time.sleep(poll)
        return ActionResult(
            ok=False, action="wait_for", args={"url": url},
            reason=f"URL did not match {url!r} within {timeout}s",
            raised="WaitTimeout",
        )

    if load_state:
        state = load_state.lower()
        if state == "domcontentloaded":
            while time.time() < deadline:
                try:
                    rs = driver.execute_script("return document.readyState")
                    if rs in ("interactive", "complete"):
                        return ActionResult(
                            ok=True, action="wait_for",
                            args={"load_state": load_state},
                            state_change_hint=f"readyState={rs}",
                        )
                except Exception:
                    pass
                time.sleep(poll)
        elif state == "load":
            while time.time() < deadline:
                try:
                    if driver.execute_script("return document.readyState") == "complete":
                        return ActionResult(
                            ok=True, action="wait_for",
                            args={"load_state": load_state},
                            state_change_hint="readyState=complete",
                        )
                except Exception:
                    pass
                time.sleep(poll)
        elif state in ("networkidle", "networkidle0"):
            # Coarse approximation — track XHR/fetch in-flight via a tiny shim.
            try:
                driver.execute_script(_NETWORK_IDLE_SHIM)
            except Exception:
                pass
            while time.time() < deadline:
                try:
                    in_flight = driver.execute_script(
                        "return (window.__abv2_in_flight || 0);"
                    )
                    if int(in_flight or 0) == 0:
                        # Need it to STAY 0 for ~500ms
                        time.sleep(0.5)
                        in_flight = driver.execute_script(
                            "return (window.__abv2_in_flight || 0);"
                        )
                        if int(in_flight or 0) == 0:
                            return ActionResult(
                                ok=True, action="wait_for",
                                args={"load_state": load_state},
                                state_change_hint="network idle",
                            )
                except Exception:
                    pass
                time.sleep(poll)
        else:
            return ActionResult(
                ok=False, action="wait_for", args={"load_state": load_state},
                reason=f"unknown load_state {load_state!r}",
                raised="BadArg",
            )
        return ActionResult(
            ok=False, action="wait_for", args={"load_state": load_state},
            reason=f"load_state {load_state} not reached within {timeout}s",
            raised="WaitTimeout",
        )

    if fn:
        expr = fn
        while time.time() < deadline:
            try:
                val = driver.execute_script(f"return ({expr});")
                if val:
                    return ActionResult(
                        ok=True, action="wait_for", args={"fn": expr[:60]},
                        state_change_hint=f"fn truthy: {expr[:40]}",
                    )
            except Exception:
                pass
            time.sleep(poll)
        return ActionResult(
            ok=False, action="wait_for", args={"fn": expr[:60]},
            reason=f"fn never became truthy within {timeout}s",
            raised="WaitTimeout",
        )

    # No criteria → 1s default
    time.sleep(1.0)
    return ActionResult(
        ok=True, action="wait_for", args={},
        state_change_hint="default 1s wait",
    )


# A tiny shim injected to track in-flight XHR + fetch requests.
_NETWORK_IDLE_SHIM = r"""
if (!window.__abv2_net_shim) {
    window.__abv2_net_shim = true;
    window.__abv2_in_flight = 0;
    const _f = window.fetch;
    window.fetch = function() {
        window.__abv2_in_flight++;
        return _f.apply(this, arguments).finally(() => { window.__abv2_in_flight--; });
    };
    const X = window.XMLHttpRequest;
    if (X && X.prototype) {
        const _send = X.prototype.send;
        X.prototype.send = function() {
            window.__abv2_in_flight++;
            this.addEventListener('loadend', () => { window.__abv2_in_flight--; });
            return _send.apply(this, arguments);
        };
    }
}
"""
