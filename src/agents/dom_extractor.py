"""DOM element extractor.

Runs a JavaScript snippet inside the page to harvest every interactive
element together with its position, label, type, and a robust selector.
The result is the index list the planner picks from each step.

The snippet is intentionally defensive — pages can lie about computed
styles, hide elements behind shadow roots, or place inputs offscreen. We
filter to anything visible-ish and cap the list to keep token costs down.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────────────────────────────
# JS extractor — returned as text and executed via driver.execute_script
# ──────────────────────────────────────────────────────────────────────

EXTRACT_JS = r"""
return (function() {
  const SELECTOR = [
    'input', 'button', 'select', 'textarea',
    'a[href]',
    '[role="button"]', '[role="textbox"]', '[role="checkbox"]',
    '[role="combobox"]', '[role="radio"]', '[role="switch"]',
    '[role="menuitem"]', '[role="tab"]', '[role="link"]',
    '[contenteditable="true"]',
    'label'
  ].join(',');

  function buildSelector(el) {
    if (el.id && /^[a-zA-Z][\w-]*$/.test(el.id)) {
      return '#' + CSS.escape(el.id);
    }
    const name = el.getAttribute('name');
    if (name) {
      return el.tagName.toLowerCase() + '[name="' + CSS.escape(name) + '"]';
    }
    const dataTestId = el.getAttribute('data-testid') || el.getAttribute('data-test-id');
    if (dataTestId) {
      return '[data-testid="' + CSS.escape(dataTestId) + '"]';
    }
    // XPath fallback
    const path = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && cur !== document.body) {
      let sibIdx = 1;
      let sib = cur.previousElementSibling;
      while (sib) {
        if (sib.tagName === cur.tagName) sibIdx++;
        sib = sib.previousElementSibling;
      }
      path.unshift(cur.tagName.toLowerCase() + '[' + sibIdx + ']');
      cur = cur.parentElement;
    }
    return '//' + path.join('/');
  }

  function labelFor(el) {
    // 1. aria-label / aria-labelledby
    const aria = el.getAttribute('aria-label');
    if (aria) return aria.trim();
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const ref = document.getElementById(labelledBy);
      if (ref) return (ref.textContent || '').trim();
    }
    // 2. <label for="id">
    if (el.id) {
      const labEl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (labEl) return (labEl.textContent || '').trim();
    }
    // 3. wrapping <label>
    const parentLabel = el.closest('label');
    if (parentLabel) return (parentLabel.textContent || '').trim();
    // 4. button text
    const tag = el.tagName.toLowerCase();
    if (tag === 'button' || tag === 'a') {
      const txt = (el.textContent || '').trim();
      if (txt) return txt;
    }
    // 5. placeholder / title / name
    return (el.getAttribute('placeholder')
        || el.getAttribute('title')
        || el.getAttribute('name')
        || '').trim();
  }

  const out = [];
  let counter = 0;
  const seen = new WeakSet();

  document.querySelectorAll(SELECTOR).forEach((el) => {
    if (seen.has(el)) return;
    seen.add(el);
    if (counter >= 80) return;

    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return;

    const style = getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none' || parseFloat(style.opacity || '1') < 0.05) return;

    // Skip elements far above the viewport — keep ones below (the agent can scroll)
    if (rect.bottom < -200) return;

    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || '').toLowerCase();

    // Skip <label> if it just wraps another control we'll capture separately
    if (tag === 'label' && el.querySelector('input,select,textarea,button')) return;

    const lbl = labelFor(el).slice(0, 120);

    let kind = tag;
    if (tag === 'input') {
      kind = type || 'text';
    } else if (role) {
      kind = role;
    }

    out.push({
      idx: counter++,
      tag: tag,
      kind: kind,
      type: type,
      role: role,
      name: (el.getAttribute('name') || '').slice(0, 80),
      label: lbl,
      value: ('value' in el ? (el.value || '') : '').slice(0, 120),
      placeholder: (el.getAttribute('placeholder') || '').slice(0, 80),
      checked: ('checked' in el ? !!el.checked : null),
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      required: el.hasAttribute('required') || el.getAttribute('aria-required') === 'true',
      bbox: [Math.round(rect.x), Math.round(rect.y), Math.round(rect.width), Math.round(rect.height)],
      in_viewport: rect.top >= 0 && rect.bottom <= (window.innerHeight || 0),
      selector: buildSelector(el),
      href: (tag === 'a' ? (el.getAttribute('href') || '') : '').slice(0, 200)
    });
  });

  return {
    url: location.href,
    title: document.title || '',
    viewport: {w: window.innerWidth, h: window.innerHeight, scrollY: window.scrollY},
    page_height: document.documentElement.scrollHeight,
    elements: out
  };
})();
"""


# ──────────────────────────────────────────────────────────────────────
# Python data classes
# ──────────────────────────────────────────────────────────────────────

@dataclass
class PageElement:
    idx: int
    tag: str
    kind: str
    type: str
    role: str
    name: str
    label: str
    value: str
    placeholder: str
    checked: Optional[bool]
    disabled: bool
    required: bool
    bbox: tuple[int, int, int, int]
    in_viewport: bool
    selector: str
    href: str = ""

    def describe(self) -> str:
        """One-line human-readable description for the LLM prompt."""
        pieces = [f"[{self.idx}]", self.kind]
        if self.label:
            pieces.append(f'"{self.label[:60]}"')
        elif self.placeholder:
            pieces.append(f'placeholder="{self.placeholder[:40]}"')
        elif self.name:
            pieces.append(f"name={self.name}")
        if self.required:
            pieces.append("(required)")
        if self.value and self.kind not in ("password",):
            pieces.append(f'value="{self.value[:30]}"')
        if self.checked is True:
            pieces.append("[checked]")
        elif self.checked is False:
            pieces.append("[unchecked]")
        if self.disabled:
            pieces.append("[disabled]")
        if not self.in_viewport:
            pieces.append("(below-fold)")
        return " ".join(pieces)


@dataclass
class PageObservation:
    url: str
    title: str
    viewport_w: int
    viewport_h: int
    scroll_y: int
    page_height: int
    elements: list[PageElement] = field(default_factory=list)

    def render_index(self) -> str:
        """Render the indexed element list as text for the LLM."""
        if not self.elements:
            return "(no interactive elements detected on this page)"
        lines = [el.describe() for el in self.elements]
        return "\n".join(lines)


def extract_page(driver) -> PageObservation:
    """Run the JS extractor and return a typed observation."""
    raw = driver.execute_script(EXTRACT_JS)
    if not raw or not isinstance(raw, dict):
        logger.warning("DOM extractor returned non-dict: %r", raw)
        return PageObservation(
            url=driver.current_url, title=driver.title or "",
            viewport_w=0, viewport_h=0, scroll_y=0, page_height=0,
        )

    elements: list[PageElement] = []
    for r in (raw.get("elements") or []):
        try:
            elements.append(PageElement(
                idx=r["idx"],
                tag=r.get("tag", ""),
                kind=r.get("kind", ""),
                type=r.get("type", ""),
                role=r.get("role", ""),
                name=r.get("name", ""),
                label=r.get("label", ""),
                value=r.get("value", ""),
                placeholder=r.get("placeholder", ""),
                checked=r.get("checked"),
                disabled=bool(r.get("disabled")),
                required=bool(r.get("required")),
                bbox=tuple(r.get("bbox") or (0, 0, 0, 0)),  # type: ignore
                in_viewport=bool(r.get("in_viewport")),
                selector=r.get("selector", ""),
                href=r.get("href", ""),
            ))
        except Exception as e:
            logger.debug("Skipping malformed element record: %s", e)

    vp = raw.get("viewport", {}) or {}
    return PageObservation(
        url=raw.get("url", driver.current_url),
        title=raw.get("title", driver.title or ""),
        viewport_w=int(vp.get("w", 0) or 0),
        viewport_h=int(vp.get("h", 0) or 0),
        scroll_y=int(vp.get("scrollY", 0) or 0),
        page_height=int(raw.get("page_height", 0) or 0),
        elements=elements,
    )
