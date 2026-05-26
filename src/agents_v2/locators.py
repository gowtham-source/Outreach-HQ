"""Semantic locators — find an `@eN` ref from a Snapshot.

When the planner doesn't have a current ref handy (or one went stale
mid-step), it can ask for an element by role/text/label/placeholder.
Mirrors agent-browser's `find role|text|label|placeholder` commands.
"""

from __future__ import annotations

from typing import Optional

from .snapshot import Snapshot


def _norm(s: str) -> str:
    return (s or "").strip().lower()


def find_by_role(snap: Optional[Snapshot], role: str,
                 name: str = "", exact: bool = False) -> Optional[str]:
    """Return the first `@eN` matching the role (and optional accessible name)."""
    if not snap:
        return None
    want_role = _norm(role)
    want_name = _norm(name)
    for ref, info in snap.refs.items():
        if _norm(info.role) != want_role:
            continue
        if not want_name:
            return ref
        n = _norm(info.name)
        if exact:
            if n == want_name:
                return ref
        else:
            if want_name in n:
                return ref
    return None


def find_by_text(snap: Optional[Snapshot], text: str,
                 exact: bool = False) -> Optional[str]:
    """Return the first ref whose name contains the text."""
    if not snap:
        return None
    want = _norm(text)
    for ref, info in snap.refs.items():
        n = _norm(info.name)
        if exact:
            if n == want:
                return ref
        else:
            if want in n:
                return ref
    return None


def find_by_label(snap: Optional[Snapshot], label: str) -> Optional[str]:
    """For form controls, the accessible 'name' IS the label. Look at textbox /
    combobox / checkbox / radio whose name matches."""
    if not snap:
        return None
    want = _norm(label)
    form_roles = {"textbox", "searchbox", "combobox", "checkbox",
                  "radio", "switch", "listbox", "spinbutton"}
    for ref, info in snap.refs.items():
        if info.role not in form_roles:
            continue
        if want in _norm(info.name):
            return ref
    return None


def find_required_unfilled(snap: Optional[Snapshot]) -> list[str]:
    """Return refs of required form controls that look unfilled.
    Handy for the planner's pre-submit sanity check."""
    if not snap:
        return []
    out: list[str] = []
    form_roles = {"textbox", "searchbox", "combobox", "checkbox",
                  "radio", "listbox", "spinbutton"}
    for ref, info in snap.refs.items():
        if info.role not in form_roles:
            continue
        if not info.properties.get("required"):
            continue
        v = (info.value or "").strip()
        # checkbox/radio considered "filled" if checked
        if info.role in ("checkbox", "radio"):
            if not info.properties.get("checked"):
                out.append(ref)
        else:
            if not v:
                out.append(ref)
    return out
