"""CDP Accessibility-tree snapshot — v2.

Pulls the full a11y tree via `Accessibility.getFullAXTree` and renders it
as a compact text snapshot with `@e1, @e2, ...` refs that index back to
the underlying backendDOMNodeId.

This is the v2 equivalent of v1's DOM extractor + SoM screenshot
combination — but text-only, semantically richer (uses the same tree
screen readers see), and roughly 10× cheaper to feed to an LLM.

Reference: vercel-labs/agent-browser cli/src/native/snapshot.rs
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


# Roles that always get a ref (interactive controls).
INTERACTIVE_ROLES = {
    "button", "link", "textbox", "searchbox", "combobox", "listbox",
    "option", "checkbox", "radio", "switch", "slider", "spinbutton",
    "menuitem", "menuitemcheckbox", "menuitemradio", "tab",
    "treeitem", "scrollbar", "MenuListPopup",
}

# Roles that get a ref only when they carry meaningful text.
# StaticText is intentionally excluded — too noisy. We render its parent's
# accessible name instead.
CONTENT_ROLES = {
    "heading", "alert", "status", "dialog", "alertdialog",
}

# Roles that are useful as structural context (rendered but no ref).
STRUCTURAL_ROLES = {
    "form", "main", "navigation", "region", "article", "section",
    "list", "listitem", "group", "tablist", "tabpanel",
    "Iframe", "iframe",
}


@dataclass
class AXNodeInfo:
    """One referable accessibility node."""
    ref: str                            # "@e1"
    backend_node_id: int                # CDP backendDOMNodeId — survives DOM mutations
    role: str
    name: str
    value: str = ""
    properties: dict = field(default_factory=dict)  # checked, expanded, required, ...
    description: str = ""               # one-line "[button] \"Apply\"" for logging


@dataclass
class Snapshot:
    """The text snapshot the planner sees, plus the ref → node map."""
    url: str
    title: str
    text: str
    refs: dict[str, AXNodeInfo] = field(default_factory=dict)

    def resolve(self, ref: str) -> Optional[AXNodeInfo]:
        if not ref:
            return None
        if not ref.startswith("@"):
            ref = f"@{ref.lstrip('@e')}" if not ref.startswith("e") else f"@{ref}"
        return self.refs.get(ref)


# ──────────────────────────────────────────────────────────────────────
# AX node parsing helpers
# ──────────────────────────────────────────────────────────────────────

def _ax_string(field_obj) -> str:
    """AX values from CDP come as {type, value} dicts; unwrap to string."""
    if not field_obj:
        return ""
    if isinstance(field_obj, dict):
        v = field_obj.get("value", "")
        return str(v) if v is not None else ""
    return str(field_obj)


def _ax_props(properties: Optional[list]) -> dict:
    """Flatten AXProperty list into a simple dict."""
    out: dict = {}
    if not properties:
        return out
    for p in properties:
        try:
            name = p.get("name")
            v = p.get("value", {})
            if isinstance(v, dict):
                val = v.get("value")
            else:
                val = v
            if val is None:
                continue
            out[name] = val
        except Exception:
            continue
    return out


# ──────────────────────────────────────────────────────────────────────
# Tree building
# ──────────────────────────────────────────────────────────────────────

@dataclass
class _Node:
    node_id: str
    role: str
    name: str
    value: str
    backend_node_id: Optional[int]
    properties: dict
    children: list[int] = field(default_factory=list)
    parent: Optional[int] = None
    ignored: bool = False
    ref: Optional[str] = None


def _build_tree(ax_nodes: list[dict]) -> tuple[list[_Node], list[int]]:
    """Build the parent/child tree from a flat AX node list."""
    nodes: list[_Node] = []
    id_to_idx: dict[str, int] = {}

    for raw in ax_nodes:
        role = _ax_string(raw.get("role"))
        name = _ax_string(raw.get("name"))
        value = _ax_string(raw.get("value"))
        ignored = bool(raw.get("ignored", False))
        properties = _ax_props(raw.get("properties"))
        backend = raw.get("backendDOMNodeId")
        node_id = raw.get("nodeId") or ""

        n = _Node(
            node_id=node_id, role=role, name=name, value=value,
            backend_node_id=backend, properties=properties,
            ignored=ignored,
        )
        id_to_idx[node_id] = len(nodes)
        nodes.append(n)

    # Wire parent/child links.
    for i, raw in enumerate(ax_nodes):
        for cid in raw.get("childIds") or []:
            j = id_to_idx.get(cid)
            if j is not None:
                nodes[i].children.append(j)
                nodes[j].parent = i

    # Roots are nodes whose parent is missing from the slice.
    roots = [i for i, n in enumerate(nodes) if n.parent is None]
    return nodes, roots


def _should_ref(node: _Node) -> bool:
    """Decide whether this node deserves an `@eN` reference."""
    if node.ignored or not node.role:
        return False
    role = node.role
    if role in INTERACTIVE_ROLES:
        return True
    if role in CONTENT_ROLES:
        return bool(node.name.strip())
    return False


def _node_description(node: _Node, ref: Optional[str] = None) -> str:
    """Single-line `[role] "name"` style description."""
    pieces: list[str] = []
    if ref:
        pieces.append(ref)
    pieces.append(f"[{node.role}]")
    if node.name:
        pieces.append(f'"{node.name[:80]}"')
    if node.value:
        pieces.append(f'value="{node.value[:50]}"')
    p = node.properties
    if p.get("required"):
        pieces.append("(required)")
    if p.get("disabled"):
        pieces.append("[disabled]")
    if "checked" in p:
        c = p["checked"]
        if c is True or c == "true":
            pieces.append("[checked]")
        elif c == "mixed":
            pieces.append("[mixed]")
        else:
            pieces.append("[unchecked]")
    if "expanded" in p:
        pieces.append("[expanded]" if p["expanded"] in (True, "true") else "[collapsed]")
    if "selected" in p and p["selected"] in (True, "true"):
        pieces.append("[selected]")
    if "invalid" in p and p["invalid"] not in (False, "false", None, ""):
        pieces.append("[invalid]")
    return " ".join(pieces)


# ──────────────────────────────────────────────────────────────────────
# Public API
# ──────────────────────────────────────────────────────────────────────

def take_snapshot(driver, max_refs: int = 150) -> Snapshot:
    """Return a typed Snapshot containing a text rendering + ref map."""
    # Make sure CDP domains are enabled (idempotent).
    try:
        driver.execute_cdp_cmd("DOM.enable", {})
        driver.execute_cdp_cmd("Accessibility.enable", {})
    except Exception:
        pass

    try:
        raw = driver.execute_cdp_cmd("Accessibility.getFullAXTree", {})
    except Exception as e:
        logger.warning("getFullAXTree failed: %s — falling back to empty snapshot", e)
        return Snapshot(url=_safe(driver, "current_url"), title=_safe(driver, "title"), text="")

    ax_nodes = raw.get("nodes") or []
    tree, roots = _build_tree(ax_nodes)

    # Assign refs in DFS order, but only to interesting nodes.
    refs: dict[str, AXNodeInfo] = {}
    counter = [1]  # mutable so it survives the recursion

    def _walk(idx: int, depth: int, lines: list[str]) -> None:
        node = tree[idx]
        if node.ignored and node.role != "RootWebArea":
            for c in node.children:
                _walk(c, depth, lines)
            return
        # Skip StaticText — the parent's accessible name already covers it.
        if node.role in ("StaticText", "InlineTextBox"):
            return

        my_ref: Optional[str] = None
        if _should_ref(node) and node.backend_node_id is not None and len(refs) < max_refs:
            my_ref = f"@e{counter[0]}"
            counter[0] += 1
            node.ref = my_ref
            refs[my_ref] = AXNodeInfo(
                ref=my_ref,
                backend_node_id=node.backend_node_id,
                role=node.role,
                name=node.name,
                value=node.value,
                properties=node.properties,
                description=_node_description(node, my_ref),
            )

        # Render line if this node has a ref OR is a structural container with named children.
        if my_ref:
            lines.append("  " * depth + _node_description(node, my_ref))
            child_depth = depth + 1
        elif node.role in STRUCTURAL_ROLES or node.role == "RootWebArea":
            # Structural containers don't get a ref but provide indentation context.
            child_depth = depth + (1 if node.role != "RootWebArea" else 0)
        else:
            # Pure pass-through — no indentation, no line.
            child_depth = depth

        for c in node.children:
            _walk(c, child_depth, lines)

    lines: list[str] = []
    for r in roots:
        _walk(r, 0, lines)

    url = _safe(driver, "current_url")
    title = _safe(driver, "title")

    text = "\n".join(lines) if lines else "(empty accessibility tree)"

    return Snapshot(url=url, title=title, text=text, refs=refs)


def _safe(driver, attr: str) -> str:
    try:
        return getattr(driver, attr) or ""
    except Exception:
        return ""


# ──────────────────────────────────────────────────────────────────────
# Diff — used by the solver to see "what changed since last step"
# ──────────────────────────────────────────────────────────────────────

def diff_snapshots(prev: Snapshot, curr: Snapshot, max_lines: int = 40) -> str:
    """Tiny line-level diff between two snapshots. Token-cheap and structural."""
    import difflib
    a = prev.text.splitlines()
    b = curr.text.splitlines()
    diff = list(difflib.unified_diff(a, b, n=1, lineterm=""))
    if not diff:
        return "(no change)"
    # Drop the header lines from unified_diff
    diff = [d for d in diff if not d.startswith(("---", "+++", "@@"))]
    if len(diff) > max_lines:
        diff = diff[:max_lines] + [f"... ({len(diff) - max_lines} more lines)"]
    return "\n".join(diff)
