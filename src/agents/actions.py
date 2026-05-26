"""Action executors — Selenium-backed implementations of the agent's tool set.

The planner emits a function call (e.g. `click(idx=12)`); `Actions.execute`
maps the index back to the page element captured in the last observation
and performs the operation via Selenium. Every action returns a structured
result with `ok`, `reason`, and an optional `state_change` hint that the
planner can use on the next step.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    NoSuchElementException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from .dom_extractor import PageElement, PageObservation

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# Enumerated vocabularies — kept identical to migration 008 so analytics
# continue to work without a schema change.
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
    "navigate", "click", "type_text", "select_option",
    "check_box", "upload_file", "scroll", "press_key",
    "wait_for", "screenshot_for_analysis", "done",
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
    state_change_hint: str = ""    # short note for the planner
    raised: Optional[str] = None   # exception class name if any


@dataclass
class DoneSignal:
    """Emitted when the agent calls done(); short-circuits the loop."""
    outcome: str                   # SUBMITTED | REVIEW_READY | NEEDS_MANUAL | FAILED
    summary: str = ""
    unseen_data_type: Optional[str] = None
    failure_stage: Optional[str] = None
    failed_field: Optional[str] = None
    failure_reason: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.outcome in ("SUBMITTED", "REVIEW_READY")

    @property
    def needs_manual(self) -> bool:
        return self.outcome == "NEEDS_MANUAL"


# ──────────────────────────────────────────────────────────────────────
# Executor
# ──────────────────────────────────────────────────────────────────────

class Actions:
    """All tool calls go through `execute(action_name, args)`."""

    def __init__(self, driver, available_files: Optional[list[str]] = None):
        self.driver = driver
        self.available_files = [str(Path(f).resolve()) for f in (available_files or [])]
        self.current_observation: Optional[PageObservation] = None

    # ── helpers ────────────────────────────────────────────────────────
    def set_observation(self, obs: PageObservation) -> None:
        self.current_observation = obs

    def _find_element_by_idx(self, idx: int) -> PageElement:
        if not self.current_observation:
            raise ValueError("No observation set — call set_observation() first")
        for el in self.current_observation.elements:
            if el.idx == idx:
                return el
        raise ValueError(f"No element with idx={idx} in current observation")

    def _resolve_selenium_element(self, page_el: PageElement):
        sel = page_el.selector
        if sel.startswith("//"):
            return self.driver.find_element(By.XPATH, sel)
        return self.driver.find_element(By.CSS_SELECTOR, sel)

    def _scroll_into_view(self, sel_el) -> None:
        try:
            self.driver.execute_script(
                "arguments[0].scrollIntoView({block:'center', inline:'center'});",
                sel_el,
            )
            time.sleep(0.25)
        except Exception:
            pass

    # ── individual actions ─────────────────────────────────────────────
    def navigate(self, url: str, **_) -> ActionResult:
        try:
            self.driver.get(url)
            time.sleep(3.0)  # let SPA/React pages fully render
            return ActionResult(
                ok=True, action="navigate", args={"url": url},
                state_change_hint=f"navigated to {url}",
            )
        except (TimeoutException, WebDriverException) as e:
            return ActionResult(
                ok=False, action="navigate", args={"url": url},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def click(self, idx: int, **_) -> ActionResult:
        try:
            el = self._find_element_by_idx(idx)
            sel_el = self._resolve_selenium_element(el)
            self._scroll_into_view(sel_el)
            try:
                sel_el.click()
            except (ElementClickInterceptedException, ElementNotInteractableException):
                # Fall back to JS click
                self.driver.execute_script("arguments[0].click();", sel_el)
            time.sleep(0.4)
            return ActionResult(
                ok=True, action="click", args={"idx": idx},
                state_change_hint=f"clicked {el.kind} '{el.label[:40]}'",
            )
        except (NoSuchElementException, StaleElementReferenceException, ValueError) as e:
            return ActionResult(
                ok=False, action="click", args={"idx": idx},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def type_text(self, idx: int, text: str, clear_first: bool = True, **_) -> ActionResult:
        try:
            el = self._find_element_by_idx(idx)
            sel_el = self._resolve_selenium_element(el)
            self._scroll_into_view(sel_el)
            if clear_first:
                try:
                    sel_el.clear()
                except Exception:
                    # Some inputs reject .clear(); use ctrl+a + delete
                    sel_el.send_keys(Keys.CONTROL, "a")
                    sel_el.send_keys(Keys.DELETE)
            sel_el.send_keys(text)
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="type_text",
                args={"idx": idx, "text": text[:40] + ("…" if len(text) > 40 else "")},
                state_change_hint=f"typed into {el.kind} '{el.label[:40]}'",
            )
        except (NoSuchElementException, ElementNotInteractableException, ValueError) as e:
            return ActionResult(
                ok=False, action="type_text", args={"idx": idx},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def select_option(self, idx: int, option: str, **_) -> ActionResult:
        try:
            el = self._find_element_by_idx(idx)
            sel_el = self._resolve_selenium_element(el)
            self._scroll_into_view(sel_el)
            if el.tag == "select":
                drop = Select(sel_el)
                # Try by visible text, then by value, then by partial
                try:
                    drop.select_by_visible_text(option)
                except Exception:
                    try:
                        drop.select_by_value(option)
                    except Exception:
                        # Fuzzy partial match
                        for o in drop.options:
                            if option.lower() in (o.text or "").lower():
                                drop.select_by_visible_text(o.text)
                                break
                        else:
                            raise ValueError(f"No option matching '{option}'")
            else:
                # Custom combobox — click to open, type to filter, press enter
                sel_el.click()
                time.sleep(0.3)
                sel_el.send_keys(option)
                time.sleep(0.3)
                sel_el.send_keys(Keys.ENTER)
            time.sleep(0.3)
            return ActionResult(
                ok=True, action="select_option",
                args={"idx": idx, "option": option},
                state_change_hint=f"selected '{option}' in {el.label[:40]}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="select_option",
                args={"idx": idx, "option": option},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def check_box(self, idx: int, state: bool = True, **_) -> ActionResult:
        try:
            el = self._find_element_by_idx(idx)
            sel_el = self._resolve_selenium_element(el)
            self._scroll_into_view(sel_el)
            current = sel_el.is_selected() if el.tag == "input" else (el.checked or False)
            if current != state:
                try:
                    sel_el.click()
                except Exception:
                    self.driver.execute_script("arguments[0].click();", sel_el)
            time.sleep(0.2)
            return ActionResult(
                ok=True, action="check_box",
                args={"idx": idx, "state": state},
                state_change_hint=f"{'checked' if state else 'unchecked'} {el.label[:40]}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="check_box", args={"idx": idx, "state": state},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def upload_file(self, idx: int, file_path: str, **_) -> ActionResult:
        try:
            # Allow agent to omit path → default to first available file (usually the resume)
            if not file_path and self.available_files:
                file_path = self.available_files[0]
            abs_path = str(Path(file_path).resolve())
            if not Path(abs_path).exists():
                return ActionResult(
                    ok=False, action="upload_file",
                    args={"idx": idx, "file_path": file_path},
                    reason=f"file not found: {abs_path}",
                    raised="FileNotFoundError",
                )
            el = self._find_element_by_idx(idx)
            sel_el = self._resolve_selenium_element(el)
            # send_keys works on <input type=file> directly; for wrapped uploaders we
            # also try to find a sibling input
            try:
                sel_el.send_keys(abs_path)
            except (ElementNotInteractableException, WebDriverException):
                input_el = sel_el.find_element(By.XPATH, ".//input[@type='file']")
                input_el.send_keys(abs_path)
            time.sleep(1.2)  # uploads need a moment
            return ActionResult(
                ok=True, action="upload_file",
                args={"idx": idx, "file_path": Path(abs_path).name},
                state_change_hint=f"uploaded {Path(abs_path).name} to {el.label[:40]}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="upload_file",
                args={"idx": idx, "file_path": file_path},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def scroll(self, direction: str = "down", pixels: int = 600, **_) -> ActionResult:
        try:
            dy = pixels if direction == "down" else -pixels
            self.driver.execute_script(f"window.scrollBy(0, {dy});")
            time.sleep(0.4)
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
            key_map = {
                "Enter": Keys.ENTER, "Return": Keys.ENTER,
                "Tab": Keys.TAB, "Escape": Keys.ESCAPE,
                "Space": Keys.SPACE, "Backspace": Keys.BACKSPACE,
                "ArrowDown": Keys.ARROW_DOWN, "ArrowUp": Keys.ARROW_UP,
            }
            k = key_map.get(key, key)
            # Send to whichever element currently has focus
            active = self.driver.switch_to.active_element
            active.send_keys(k)
            time.sleep(0.3)
            return ActionResult(
                ok=True, action="press_key", args={"key": key},
                state_change_hint=f"pressed {key}",
            )
        except Exception as e:
            return ActionResult(
                ok=False, action="press_key", args={"key": key},
                reason=str(e)[:300], raised=type(e).__name__,
            )

    def wait_for(self, seconds: float = 2.0, **_) -> ActionResult:
        seconds = max(0.0, min(15.0, float(seconds)))
        time.sleep(seconds)
        return ActionResult(
            ok=True, action="wait_for", args={"seconds": seconds},
            state_change_hint=f"waited {seconds}s",
        )

    def screenshot_for_analysis(self, reason: str = "", **_) -> ActionResult:
        return ActionResult(
            ok=True, action="screenshot_for_analysis", args={"reason": reason},
            state_change_hint="requested fresh observation",
        )

    # ── dispatcher ─────────────────────────────────────────────────────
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
