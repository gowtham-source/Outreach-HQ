"""CDP-driven action executors for v2.

Every action takes a `@eN` ref (or a semantic locator) and resolves it to
a backendDOMNodeId, then performs the operation via raw CDP calls. We
skip Selenium's own `find_element` machinery entirely — that path is
slow, races with React re-renders, and gives unreliable selectors.

Public API mirrors the v1 surface so the orchestrator and database
schema don't need to change.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from .snapshot import AXNodeInfo, Snapshot

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# Enumerated vocabularies — match v1 / migration 008 exactly.
# ──────────────────────────────────────────────────────────────────────

UNSEEN_DATA_TYPES = [
    "profile_photo", "identity_doc", "video_intro", "portfolio_pdf",
    "custom_assessment", "security_check", "reference_contact",
    "salary_slip", "essay_long_form", "transcript",
    "cover_letter_required", "tax_doc", "manual_login", "other",
]

FAILURE_STAGES = [
    "navigate", "login", "form_fill", "upload", "demographics",
    "eeo", "submit", "timeout", "unknown_field", "captcha", "unhandled",
]

ACTION_NAMES = [
    "navigate", "click", "fill", "type_text", "select_option",
    "check", "upload_file", "scroll", "press_key",
    "wait_for", "snapshot", "done",
    # Semantic locator wrappers
    "find_role", "find_text", "find_label",
]


# ──────────────────────────────────────────────────────────────────────
# Result types
# ──────────────────────────────────────────────────────────────────────

@dataclass
class ActionResult:
    ok: bool
    action: str
    args: dict[str, Any]
    reason: str = ""
    state_change_hint: str = ""
    raised: Optional[str] = None


@dataclass
class DoneSignal:
    outcome: str                   # SUBMITTED | REVIEW_READY | NEEDS_MANUAL | FAILED
    summary: str = ""
    unseen_data_type: Optional[str] = None
    failure_stage: Optional[str] = None
    failed_field: Optional[str] = None
    failure_reason: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.outcome in ("SUBMITTED", "REVIEW_READY")


# ──────────────────────────────────────────────────────────────────────
# CDP helpers — small wrappers around execute_cdp_cmd
# ──────────────────────────────────────────────────────────────────────

def _resolve_node(driver, backend_node_id: int) -> Optional[str]:
    """backendNodeId → Runtime objectId. Survives React re-renders better than DOM querying."""
    try:
        out = driver.execute_cdp_cmd(
            "DOM.resolveNode",
            {"backendNodeId": int(backend_node_id)},
        )
        return (out.get("object") or {}).get("objectId")
    except Exception as e:
        logger.debug("resolveNode failed for backend=%s: %s", backend_node_id, e)
        return None


def _call_fn(driver, object_id: str, fn_decl: str, args: Optional[list] = None) -> dict:
    """Invoke a JS function with `this` bound to the resolved element."""
    params: dict = {
        "objectId": object_id,
        "functionDeclaration": fn_decl,
        "returnByValue": True,
        "awaitPromise": True,
    }
    if args:
        params["arguments"] = [{"value": a} for a in args]
    return driver.execute_cdp_cmd("Runtime.callFunctionOn", params)


def _scroll_into_view(driver, object_id: str) -> None:
    try:
        driver.execute_cdp_cmd("DOM.scrollIntoViewIfNeeded", {"objectId": object_id})
    except Exception:
        # Fallback to a JS scroll
        try:
            _call_fn(
                driver, object_id,
                "function() { this.scrollIntoView({block:'center', inline:'center'}); }",
            )
        except Exception:
            pass


def _bbox_center(driver, object_id: str) -> Optional[tuple[float, float]]:
    """Bounding-box center in CSS pixels (for synthetic mouse events)."""
    try:
        r = _call_fn(
            driver, object_id,
            """function() {
                const r = this.getBoundingClientRect();
                return {x: r.x + r.width/2, y: r.y + r.height/2};
            }""",
        )
        v = (r.get("result") or {}).get("value")
        if v and "x" in v and "y" in v:
            return float(v["x"]), float(v["y"])
    except Exception:
        pass
    return None


# ──────────────────────────────────────────────────────────────────────
# Actions
# ──────────────────────────────────────────────────────────────────────

class Actions:
    """All tool calls route through `execute(name, args)`."""

    def __init__(self, driver, available_files: Optional[list[str]] = None):
        self.driver = driver
        self.available_files = [str(Path(f).resolve()) for f in (available_files or [])]
        self.current_snapshot: Optional[Snapshot] = None

    # ── snapshot binding ───────────────────────────────────────────
    def set_snapshot(self, snap: Snapshot) -> None:
        self.current_snapshot = snap

    def _resolve_ref(self, ref: str) -> Optional[AXNodeInfo]:
        if not self.current_snapshot:
            return None
        return self.current_snapshot.resolve(ref)

    # ── navigation ────────────────────────────────────────────────
    def navigate(self, url: str, **_) -> ActionResult:
        try:
            self.driver.get(url)
            # Light settle — actual waits should use wait_for
            time.sleep(1.5)
            return ActionResult(
                ok=True, action="navigate", args={"url": url},
                state_change_hint=f"navigated to {url}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="navigate", args={"url": url},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    # ── ref-driven actions ────────────────────────────────────────
    def click(self, ref: str, **_) -> ActionResult:
        node = self._resolve_ref(ref)
        if not node:
            return ActionResult(
                ok=False, action="click", args={"ref": ref},
                reason=f"unknown ref {ref}", raised="UnknownRef",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="click", args={"ref": ref},
                reason="resolveNode returned no objectId (stale ref?)",
                raised="StaleRef",
            )
        _scroll_into_view(self.driver, obj_id)
        try:
            _call_fn(self.driver, obj_id, "function() { this.click(); }")
            time.sleep(0.4)
            return ActionResult(
                ok=True, action="click", args={"ref": ref},
                state_change_hint=f"clicked {node.role} '{node.name[:40]}'",
            )
        except Exception as e:
            # Fall back to synthetic mouse events at the bbox centre
            center = _bbox_center(self.driver, obj_id)
            if center:
                try:
                    x, y = center
                    self.driver.execute_cdp_cmd(
                        "Input.dispatchMouseEvent",
                        {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
                    )
                    self.driver.execute_cdp_cmd(
                        "Input.dispatchMouseEvent",
                        {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
                    )
                    time.sleep(0.4)
                    return ActionResult(
                        ok=True, action="click", args={"ref": ref},
                        state_change_hint=f"clicked {node.role} '{node.name[:40]}' (mouse)",
                    )
                except Exception as e2:
                    return ActionResult(
                        ok=False, action="click", args={"ref": ref},
                        reason=f"both .click() and mouse fallback failed: {e2}",
                        raised=type(e2).__name__,
                    )
            return ActionResult(
                ok=False, action="click", args={"ref": ref},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def fill(self, ref: str, text: str, **_) -> ActionResult:
        """Clear, focus, and set the value of a text input via the native setter
        + an input event so React/Vue see the change."""
        node = self._resolve_ref(ref)
        if not node:
            return ActionResult(
                ok=False, action="fill", args={"ref": ref},
                reason=f"unknown ref {ref}", raised="UnknownRef",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="fill", args={"ref": ref},
                reason="stale ref", raised="StaleRef",
            )
        _scroll_into_view(self.driver, obj_id)
        try:
            _call_fn(
                self.driver, obj_id,
                """function(value) {
                    this.focus();
                    const proto = (this.tagName === 'TEXTAREA')
                        ? window.HTMLTextAreaElement.prototype
                        : window.HTMLInputElement.prototype;
                    const setter = Object.getOwnPropertyDescriptor(proto, 'value');
                    if (setter && setter.set) {
                        setter.set.call(this, value);
                    } else {
                        this.value = value;
                    }
                    this.dispatchEvent(new Event('input',  {bubbles: true}));
                    this.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                args=[text],
            )
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="fill",
                args={"ref": ref, "text": text[:40] + ("…" if len(text) > 40 else "")},
                state_change_hint=f"filled {node.role} '{node.name[:40]}'",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="fill", args={"ref": ref},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def type_text(self, ref: str, text: str, **_) -> ActionResult:
        """Type characters one-by-one with synthetic keyboard events (for
        autocompletes / comboboxes that watch keystrokes)."""
        node = self._resolve_ref(ref)
        if not node:
            return ActionResult(
                ok=False, action="type_text", args={"ref": ref},
                reason=f"unknown ref {ref}", raised="UnknownRef",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="type_text", args={"ref": ref},
                reason="stale ref", raised="StaleRef",
            )
        _scroll_into_view(self.driver, obj_id)
        try:
            _call_fn(self.driver, obj_id, "function() { this.focus(); }")
            # Use Input.insertText — single CDP call for the whole string,
            # but still fires input events.
            self.driver.execute_cdp_cmd("Input.insertText", {"text": text})
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="type_text",
                args={"ref": ref, "text": text[:40]},
                state_change_hint=f"typed into {node.role} '{node.name[:40]}'",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="type_text", args={"ref": ref},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def select_option(self, ref: str, option: str, **_) -> ActionResult:
        """Works for native <select> AND custom combobox patterns (opens,
        searches by text, clicks the option)."""
        node = self._resolve_ref(ref)
        if not node:
            return ActionResult(
                ok=False, action="select_option", args={"ref": ref, "option": option},
                reason=f"unknown ref {ref}", raised="UnknownRef",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="select_option", args={"ref": ref, "option": option},
                reason="stale ref", raised="StaleRef",
            )
        _scroll_into_view(self.driver, obj_id)
        try:
            # Native <select> path
            r = _call_fn(
                self.driver, obj_id,
                """function(opt) {
                    if (this.tagName !== 'SELECT') return {native: false};
                    const o = Array.from(this.options).find(
                        x => (x.text || '').trim().toLowerCase() === opt.toLowerCase()
                          || (x.value || '').toLowerCase() === opt.toLowerCase()
                          || (x.text || '').trim().toLowerCase().includes(opt.toLowerCase())
                    );
                    if (!o) return {native: true, ok: false};
                    this.value = o.value;
                    this.dispatchEvent(new Event('change', {bubbles: true}));
                    return {native: true, ok: true, picked: o.text};
                }""",
                args=[option],
            )
            v = (r.get("result") or {}).get("value") or {}
            if v.get("native") and v.get("ok"):
                return ActionResult(
                    ok=True, action="select_option",
                    args={"ref": ref, "option": option},
                    state_change_hint=f"selected '{v.get('picked', option)}'",
                )
            # Combobox / custom path: click to open → type to filter → press Enter
            _call_fn(self.driver, obj_id, "function() { this.click(); this.focus(); }")
            time.sleep(0.3)
            try:
                self.driver.execute_cdp_cmd("Input.insertText", {"text": option})
                time.sleep(0.4)
            except Exception:
                pass
            # Press Enter
            self.driver.execute_cdp_cmd(
                "Input.dispatchKeyEvent",
                {"type": "rawKeyDown", "key": "Enter", "code": "Enter",
                 "windowsVirtualKeyCode": 13},
            )
            self.driver.execute_cdp_cmd(
                "Input.dispatchKeyEvent",
                {"type": "keyUp", "key": "Enter", "code": "Enter",
                 "windowsVirtualKeyCode": 13},
            )
            time.sleep(0.3)
            return ActionResult(
                ok=True, action="select_option",
                args={"ref": ref, "option": option},
                state_change_hint=f"combobox: opened + typed '{option}' + Enter",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="select_option",
                args={"ref": ref, "option": option},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def check(self, ref: str, state: bool = True, **_) -> ActionResult:
        node = self._resolve_ref(ref)
        if not node:
            return ActionResult(
                ok=False, action="check", args={"ref": ref, "state": state},
                reason=f"unknown ref {ref}", raised="UnknownRef",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="check", args={"ref": ref, "state": state},
                reason="stale ref", raised="StaleRef",
            )
        _scroll_into_view(self.driver, obj_id)
        try:
            _call_fn(
                self.driver, obj_id,
                """function(want) {
                    const cur = !!this.checked;
                    if (cur !== want) this.click();
                }""",
                args=[bool(state)],
            )
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="check", args={"ref": ref, "state": state},
                state_change_hint=f"{'checked' if state else 'unchecked'} {node.name[:40]}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="check", args={"ref": ref, "state": state},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def upload_file(self, ref: str = "", file_path: str = "", **_) -> ActionResult:
        node = self._resolve_ref(ref) if ref else None
        if not node:
            return ActionResult(
                ok=False, action="upload_file", args={"ref": ref, "file_path": file_path},
                reason=f"unknown ref {ref!r}", raised="UnknownRef",
            )
        if not file_path and self.available_files:
            file_path = self.available_files[0]
        abs_path = str(Path(file_path).resolve()) if file_path else ""
        if not abs_path or not Path(abs_path).exists():
            return ActionResult(
                ok=False, action="upload_file", args={"ref": ref, "file_path": file_path},
                reason=f"file not found: {abs_path or '(empty)'}",
                raised="FileNotFoundError",
            )
        obj_id = _resolve_node(self.driver, node.backend_node_id)
        if not obj_id:
            return ActionResult(
                ok=False, action="upload_file",
                args={"ref": ref, "file_path": file_path},
                reason="resolveNode returned no objectId (stale ref?)",
                raised="StaleRef",
            )
        try:
            _scroll_into_view(self.driver, obj_id)

            # Single Runtime.evaluate to locate the right file input.
            # Strategy: pick the file input nearest to the ref element by
            # walking up the DOM ancestors until we find one in scope.
            # First, tag the ref element with a marker so we can find it
            # from a top-level expression (avoids deep objectId chains).
            _call_fn(
                self.driver, obj_id,
                "function() { this.setAttribute('data-abv2-target', '1'); }",
            )
            r = self.driver.execute_cdp_cmd(
                "Runtime.evaluate",
                {
                    "expression": r"""
                        (function() {
                            const el = document.querySelector('[data-abv2-target="1"]');
                            if (!el) return null;
                            el.removeAttribute('data-abv2-target');
                            // 1. Already a file input
                            if (el.tagName === 'INPUT' && (el.type||'').toLowerCase() === 'file') return el;
                            // 2. File input inside this element's subtree
                            let i = el.querySelector && el.querySelector('input[type=file]');
                            if (i) return i;
                            // 3. Walk ancestors and search siblings
                            let cur = el.parentElement;
                            for (let depth = 0; cur && depth < 6; depth++, cur = cur.parentElement) {
                                i = cur.querySelector('input[type=file]');
                                if (i) return i;
                            }
                            // 4. Last resort — first visible file input on the page
                            return document.querySelector('input[type=file]');
                        })()
                    """,
                    "returnByValue": False,
                },
            )
            res = r.get("result") or {}
            file_obj_id = res.get("objectId")
            if not file_obj_id:
                return ActionResult(
                    ok=False, action="upload_file",
                    args={"ref": ref, "file_path": file_path},
                    reason="no <input type=file> reachable from this element",
                    raised="NoFileInput",
                )

            # setFileInputFiles takes objectId directly.
            self.driver.execute_cdp_cmd(
                "DOM.setFileInputFiles",
                {"objectId": file_obj_id, "files": [abs_path]},
            )
            # Release the object handle to keep the chain short
            try:
                self.driver.execute_cdp_cmd("Runtime.releaseObject", {"objectId": file_obj_id})
            except Exception:
                pass
            time.sleep(1.5)
            return ActionResult(
                ok=True, action="upload_file",
                args={"ref": ref, "file_path": Path(abs_path).name},
                state_change_hint=f"uploaded {Path(abs_path).name} via {node.name[:40] or node.role}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="upload_file",
                args={"ref": ref, "file_path": file_path},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    # ── viewport / keyboard ───────────────────────────────────────
    def scroll(self, direction: str = "down", pixels: int = 600, **_) -> ActionResult:
        try:
            dy = pixels if direction == "down" else -pixels
            self.driver.execute_script(f"window.scrollBy(0, {dy});")
            time.sleep(0.3)
            return ActionResult(
                ok=True, action="scroll",
                args={"direction": direction, "pixels": pixels},
                state_change_hint=f"scrolled {direction} {pixels}px",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="scroll", args={"direction": direction, "pixels": pixels},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def press_key(self, key: str, **_) -> ActionResult:
        try:
            self.driver.execute_cdp_cmd(
                "Input.dispatchKeyEvent",
                {"type": "rawKeyDown", "key": key, "code": key,
                 "windowsVirtualKeyCode": _vk(key)},
            )
            self.driver.execute_cdp_cmd(
                "Input.dispatchKeyEvent",
                {"type": "keyUp", "key": key, "code": key,
                 "windowsVirtualKeyCode": _vk(key)},
            )
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="press_key", args={"key": key},
                state_change_hint=f"pressed {key}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="press_key", args={"key": key},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    # ── waiting (delegated to waits module) ───────────────────────
    def wait_for(self, **kwargs) -> ActionResult:
        from .waits import wait_for
        return wait_for(self.driver, **kwargs)

    # ── snapshot refresh / re-observe ─────────────────────────────
    def snapshot(self, reason: str = "", **_) -> ActionResult:
        return ActionResult(
            ok=True, action="snapshot", args={"reason": reason},
            state_change_hint="requested fresh snapshot",
        )

    # ── semantic locators ─────────────────────────────────────────
    def find_role(self, role: str, name: str = "", action: str = "click",
                  value: str = "", **_) -> ActionResult:
        from .locators import find_by_role
        return self._exec_locator_action(
            find_by_role(self.current_snapshot, role, name),
            action, value, locator=f"role={role} name={name!r}",
        )

    def find_text(self, text: str, action: str = "click",
                  value: str = "", **_) -> ActionResult:
        from .locators import find_by_text
        return self._exec_locator_action(
            find_by_text(self.current_snapshot, text),
            action, value, locator=f"text={text!r}",
        )

    def find_label(self, label: str, action: str = "fill",
                   value: str = "", **_) -> ActionResult:
        from .locators import find_by_label
        return self._exec_locator_action(
            find_by_label(self.current_snapshot, label),
            action, value, locator=f"label={label!r}",
        )

    def _exec_locator_action(self, ref: Optional[str], action: str,
                             value: str, locator: str) -> ActionResult:
        if not ref:
            return ActionResult(
                ok=False, action=f"find/{action}", args={"locator": locator},
                reason=f"no element matched {locator}", raised="LocatorMiss",
            )
        if action == "click":
            return self.click(ref)
        if action == "fill":
            return self.fill(ref, value)
        if action == "type":
            return self.type_text(ref, value)
        if action == "check":
            return self.check(ref, True)
        if action == "uncheck":
            return self.check(ref, False)
        if action == "select":
            return self.select_option(ref, value)
        return ActionResult(
            ok=False, action=f"find/{action}", args={"locator": locator},
            reason=f"unknown action {action}", raised="UnknownAction",
        )

    # ── dispatcher ────────────────────────────────────────────────
    def execute(self, name: str, args: dict[str, Any]) -> ActionResult:
        fn = getattr(self, name, None)
        if not fn or not callable(fn) or name == "execute":
            return ActionResult(
                ok=False, action=name, args=args,
                reason=f"unknown action '{name}'", raised="UnknownAction",
            )
        try:
            return fn(**args)
        except TypeError as e:
            return ActionResult(
                ok=False, action=name, args=args,
                reason=f"bad arguments: {e}", raised="TypeError",
            )


# ──────────────────────────────────────────────────────────────────────
# Tiny Windows VK-code map for the common keys
# ──────────────────────────────────────────────────────────────────────

_VK = {
    "Enter": 13, "Return": 13, "Tab": 9, "Escape": 27,
    "Space": 32, "Backspace": 8, "Delete": 46,
    "ArrowDown": 40, "ArrowUp": 38, "ArrowLeft": 37, "ArrowRight": 39,
    "Home": 36, "End": 35, "PageUp": 33, "PageDown": 34,
}

def _vk(key: str) -> int:
    if key in _VK:
        return _VK[key]
    if len(key) == 1:
        return ord(key.upper())
    return 0
