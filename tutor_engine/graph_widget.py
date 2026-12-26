"""Interactive Antigravity-themed SVG knowledge graph widget generator for any Session DAG."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from .files import atomic_write
from .graph import (
    SkillGraph,
    frontier_classification,
    topological_layers,
)
from .models import Session, Subskill, parse_utc_iso
from .spaced_review import topic_learning_speed

CHART_VARS = [
    "var(--qt-sky)",
    "var(--qt-violet)",
    "var(--qt-teal)",
    "var(--qt-amber)",
    "var(--qt-coral)",
    "var(--qt-royal)",
]


def _card_lines(name: str, line1_max: int = 12, line2_max: int = 15) -> list[str]:
    """Wrap a punchy subskill display name cleanly onto 1-2 lines, breaking on spaces or hyphens."""
    clean = " ".join(name.split())
    if len(clean) <= line1_max:
        return [clean]
    breaks = [m.end() for m in re.finditer(r"-*[^ -]+-*|-+", clean)]

    def line_end(start: int, limit: int) -> int:
        ends = [e for e in breaks if e > start]
        return max((e for e in ends if e - start <= limit), default=ends[0])

    def clip(text: str, limit: int) -> str:
        return text if len(text) <= limit else text[: limit - 1].rstrip(" ,&-") + "…"

    end1 = line_end(0, line1_max)
    if end1 == len(clean):
        return [clip(clean, line2_max)]
    start2 = end1 + (clean[end1] == " ")
    end2 = line_end(start2, line2_max)
    line2 = clip(clean[start2:end2], line2_max)
    if end2 < len(clean) and not line2.endswith("…"):
        line2 = line2.rstrip(" ,&-") + "…"
    return [clip(clean[:end1], line1_max), line2]


def _short_branch_label(index: int, branch_name: str) -> str:
    """Create a concise branch filter pill label like 'B1 Electrostatics'."""
    head = branch_name.split(",")[0].split("&")[0].strip()
    words = head.split()
    compact = " ".join(words[:2]) if words else branch_name
    if len(compact) > 16:
        compact = words[0][:15]
    return f"B{index + 1} {compact}"


def _branch_ids(session: Session) -> list[str]:
    """Declared branches first, then any that only a subskill names."""
    return list(dict.fromkeys([*session.branches, *(s.branch for s in session.subskills if s.branch)]))


def build_graph_structure(session: Session) -> dict[str, Any]:
    """Compute static DAG topology & layout (changes only when subskills/prereqs/encompasses change)."""
    layers = topological_layers(session, scope="all")
    graph = SkillGraph(session)
    by_id = graph.by_id

    # Build branch metadata
    branch_ids = _branch_ids(session)

    branches_out: list[dict[str, Any]] = []
    if branch_ids:
        for idx, bid in enumerate(branch_ids):
            bname = session.branches.get(bid, bid.replace("-", " ").title())
            bshort = session.branch_short_names.get(bid, "").strip()
            short_pill = f"B{idx + 1} {bshort}" if bshort else _short_branch_label(idx, bname)
            branches_out.append(
                {
                    "id": bid,
                    "short": short_pill,
                    "name": f"B{idx + 1} · {bname}",
                    "color": CHART_VARS[idx % len(CHART_VARS)],
                }
            )
    else:
        branches_out.append(
            {
                "id": "_all",
                "short": session.topic[:18],
                "name": session.topic,
                "color": CHART_VARS[0],
            }
        )

    # Partition into weakly connected components (preserving original subskill order) so each
    # component lays out cleanly in its own vertical band without unrelated branches stretching it.
    global_col_of: dict[str, int] = {}
    for col_idx, layer in enumerate(layers):
        for sub in layer:
            global_col_of[sub.id] = col_idx

    adj: dict[str, list[str]] = {s.id: [] for s in session.subskills}
    for sub in session.subskills:
        for p in sub.prereqs:
            if p in by_id:
                adj[sub.id].append(p)
                adj[p].append(sub.id)

    order_index = {s.id: i for i, s in enumerate(session.subskills)}
    visited: set[str] = set()
    components: list[list[Subskill]] = []
    for sub in session.subskills:
        if sub.id in visited:
            continue
        comp_ids: list[str] = []
        queue = [sub.id]
        visited.add(sub.id)
        while queue:
            cur = queue.pop(0)
            comp_ids.append(cur)
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        comp_ids.sort(key=lambda sid: order_index[sid])
        components.append([by_id[sid] for sid in comp_ids])

    # Compute transitive reduction of prereqs for row-layout barycenters so redundant
    # skip-edges don't pull single-node columns off-center (full prereqs are preserved in JSON).
    ancestors_of = {sid: graph.ancestors(sid) for sid in by_id}
    direct_prereqs: dict[str, list[str]] = {}
    for sub in session.subskills:
        valid_p = [p for p in sub.prereqs if p in by_id]
        direct_prereqs[sub.id] = [
            p for p in valid_p if not any(p in ancestors_of[other] for other in valid_p if other != p)
        ]

    # Same-branch slack tightening (branched courses only): if a non-root node in a later branch
    # sits multiple columns left of its earliest consumer(s) and all of those earliest consumers
    # belong to its own branch, slide it right to sit directly before them so branches stay
    # visually grouped without pulling earlier branches into later columns.
    if len(branch_ids) > 1:
        first_branch = branch_ids[0]
        for sub in sorted(session.subskills, key=lambda x: -global_col_of.get(x.id, 0)):
            ch = graph.children(sub.id)
            if not ch or not sub.branch:
                continue
            if not sub.prereqs and sub.branch == first_branch:
                continue
            cur_col = global_col_of.get(sub.id, 0)
            min_ch_col = min(global_col_of[c] for c in ch)
            earliest_ch = [c for c in ch if global_col_of[c] == min_ch_col]
            if all(by_id[c].branch == sub.branch for c in earliest_ch) and min_ch_col > cur_col + 1:
                global_col_of[sub.id] = min_ch_col - 1

    row_of: dict[str, float] = {}
    col_of: dict[str, int] = {}
    row_offset = 0.0

    for comp in components:
        comp_layers: dict[int, list[Subskill]] = {}
        for sub in comp:
            c = global_col_of.get(sub.id, 0)
            comp_layers.setdefault(c, []).append(sub)

        comp_max_layer = max((len(nodes) for nodes in comp_layers.values()), default=1)
        comp_max_row = float(max(0, comp_max_layer - 1))
        local_row: dict[str, float] = {}

        for col_idx in sorted(comp_layers.keys()):
            layer = comp_layers[col_idx]
            has_parents = any(any(p in local_row for p in direct_prereqs[sub.id]) for sub in layer)
            if not has_parents:
                ordered = list(layer)
            else:
                def _bary(sub: Subskill) -> tuple[float, int]:
                    parent_rows = [local_row[p] for p in direct_prereqs[sub.id] if p in local_row]
                    avg = sum(parent_rows) / len(parent_rows) if parent_rows else comp_max_row / 2.0
                    return (avg, layer.index(sub))

                ordered = sorted(layer, key=_bary)

            n = len(ordered)
            if n == 1:
                only = ordered[0]
                parent_rows = [local_row[p] for p in direct_prereqs[only.id] if p in local_row]
                if not parent_rows:
                    row_val = round(comp_max_row / 2.0, 2)
                elif len(parent_rows) == 1:
                    row_val = parent_rows[0]
                else:
                    mid = (min(parent_rows) + max(parent_rows)) / 2.0
                    row_val = round(mid * 2.0) / 2.0
                rows = [row_val]
            elif comp_max_layer - n == 1:
                # Centered half-integer rails (e.g. 0.5/1.5 in 3-row, 0.5/1.5/2.5 in 4-row)
                rows = [i + 0.5 for i in range(n)]
            else:
                # Airy, balanced constellation spread across this component's height
                rows = [round((i + 0.5) * comp_max_layer / n - 0.5, 2) for i in range(n)]

            for sub, r in zip(ordered, rows):
                local_row[sub.id] = r
                row_of[sub.id] = round(row_offset + r, 2)
                col_of[sub.id] = col_idx

        row_offset += float(comp_max_layer)

    nodes_out: list[dict[str, Any]] = []
    for sub in session.subskills:
        card_lines = _card_lines(sub.short_name or sub.name)
        enc_explicit = {k: round(float(v), 2) for k, v in sub.encompasses.items() if k in by_id}
        prereqs = [p for p in sub.prereqs if p in by_id]
        node: dict[str, Any] = {
            "id": sub.id,
            "name": sub.name,
            "lines": card_lines,
            "branch": sub.branch or "_all",
            "col": col_of.get(sub.id, 0),
            "row": row_of.get(sub.id, 0.0),
        }
        if prereqs:
            node["prereqs"] = prereqs
        if enc_explicit:
            node["encompasses"] = enc_explicit
        if sub.facets:
            node["facets"] = list(sub.facets)
        nodes_out.append(node)

    return {
        "topic": session.topic,
        "num_layers": len(layers),
        "has_branches": len(branch_ids) > 1,
        "branches": branches_out,
        "nodes": nodes_out,
    }


def build_graph_state(session: Session) -> dict[str, Any]:
    """Compute ultra-compact dynamic progress payload (only what changes on level/focus/facet/FIRe updates)."""
    statuses = frontier_classification(session, scope="all")
    branch_ids = _branch_ids(session)

    default_branch = session.active_branch if (session.active_branch and len(branch_ids) > 1) else "all"
    default_pin = session.current_focus or (session.subskills[0].id if session.subskills else "")
    focus_id = session.current_focus if (session.current_focus and session.phase == "teaching") else ""

    # The level-up animation ships with its promotion time; the widget plays it only while
    # the promotion is fresh, so no host has to clear or opt into it.
    level_up_payload: list[Any] | None = None
    promoted_at: int | None = None
    lp = session.last_promotion
    if lp and lp.get("turn") == session.turn and lp.get("to", 0) > lp.get("from", 0):
        at = parse_utc_iso(lp.get("at"))
        if at is not None:
            promoted_at = int(at.timestamp())
            level_up_payload = [lp["id"], lp["from"], lp["to"]]
            if lp.get("unlocked"):
                level_up_payload.append(list(lp["unlocked"]))

    # Per skill: l=level, s=status, c=credit, p=penalty, v=speed, f=covered facets. Defaults are left out.
    defaults = {"l": 0, "s": "locked", "c": 0, "p": 0, "v": 1.0, "f": []}
    states: dict[str, dict[str, Any]] = {}
    for sub in session.subskills:
        fields = {
            "l": sub.level,
            "s": statuses.get(sub.id, "locked"),
            "c": round(sub.implicit_review_credit, 2),
            "p": round(sub.upward_penalty, 2),
            "v": topic_learning_speed(sub),
            "f": [fid for fid in sub.facets if fid in sub.covered_facets],
        }
        entry = {key: value for key, value in fields.items() if value != defaults[key]}
        if entry:
            states[sub.id] = entry

    out: dict[str, Any] = {
        "b": default_branch,
        "p": default_pin,
        "f": focus_id,
        "s": states,
    }
    if level_up_payload:
        out["u"] = level_up_payload
        out["t"] = promoted_at
    return out


def _script_json(data: dict[str, Any]) -> str:
    """Encode as a JS string literal for JSON.parse so '__proto__' stays an own property and markup cannot close <script>."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False).replace("<", r"\u003c")


def graph_output_path(path: str | Path, *, snapshot: bool = False) -> Path:
    """Validate the output file. Its folder may be a symlink, but the file itself may not."""
    requested = Path(path).expanduser()
    if requested.is_symlink():
        raise ValueError("Graph output must not be a symlink.")
    target = requested.resolve()
    extensions = {".html"} if snapshot else {".html", ".htm"}
    if any(p.suffix.lower() not in extensions for p in (requested, target)):
        raise ValueError("Use an .html file for the graph output.")
    if target.exists() and (not target.is_file() or target.stat().st_nlink > 1):
        raise ValueError("Graph output must be a regular file without hard links.")
    return target


def sync_graph_artifact(
    session: Session,
    path: str | Path | None = None,
) -> Path | None:
    """Render a linked HTML artifact again, so fixes to the page itself reach files made earlier.

    Anything edited into the file by hand is gone after the next save.
    """
    raw_target = path if path is not None else session.graph_artifact
    if not raw_target:
        return None
    target = graph_output_path(raw_target)
    if not target.exists():
        return None

    page = render_interactive_graph_html(session).encode("utf-8")
    # An app that watches the file reloads it on every write, even one that changes nothing.
    if target.read_bytes() != page:
        atomic_write(target, page)
    return target


# The Claude app's file preview supplies no theme tokens and always reports a light
# color scheme, so a Claude snapshot bundles both themes with an in-page toggle.
_CLAUDE_THEMES = {
    "dark": "--background: #0f1117; --foreground: #f1f5f9; --muted-foreground: #94a3b8; "
    "--card: #161b26; --border: #2e3a50; --secondary: #1e2636; --popover: #161b26;",
    "light": "--background: #f8fafc; --foreground: #0f172a; --muted-foreground: #64748b; "
    "--card: #ffffff; --border: #cbd5e1; --secondary: #f1f5f9; --popover: #ffffff;",
}


def _claude_page_head(theme: str, *, explicit_theme: bool = False) -> str:
    if theme not in _CLAUDE_THEMES:
        raise ValueError(f"Unknown graph theme '{theme}'. Use one of: {', '.join(_CLAUDE_THEMES)}.")
    explicit_js = "true" if explicit_theme else "false"
    return f"""<!DOCTYPE html>
<html lang="en" class="{theme}">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Knowledge Graph — __TOPIC__</title>
<style>
html.dark, html.dark body {{ color-scheme: dark; {_CLAUDE_THEMES["dark"]} --primary-foreground: #ffffff; }}
html.light, html.light body {{ color-scheme: light; {_CLAUDE_THEMES["light"]} --primary-foreground: #ffffff; }}
body {{ margin: 0; padding: 0 16px; background: var(--background); -webkit-font-smoothing: antialiased; transition: background 180ms ease; }}
#ctx-theme-val {{ color: var(--muted-foreground); }}
</style>
<script>
(() => {{
  const KEY = 'elenchus-graph-theme';
  const root = document.documentElement;
  const current = () => root.classList.contains('light') ? 'light' : 'dark';
  const apply = (next, save) => {{
    root.classList.remove('dark', 'light');
    root.classList.add(next);
    if (save) {{ try {{ localStorage.setItem(KEY, next); }} catch {{}} }}
    const val = document.getElementById('ctx-theme-val');
    if (val) val.textContent = next.toUpperCase();
  }};
  if ({explicit_js}) {{
    try {{ localStorage.setItem(KEY, current()); }} catch {{}}
  }} else {{
    try {{
      const saved = localStorage.getItem(KEY);
      if (saved === 'dark' || saved === 'light') apply(saved, false);
    }} catch {{}}
  }}
  const mount = () => {{
    const menu = document.getElementById('ctx-menu');
    if (!menu || document.getElementById('ctx-toggle-theme')) return;
    const btn = document.createElement('button');
    btn.id = 'ctx-toggle-theme';
    btn.type = 'button';
    const lbl = document.createElement('span');
    lbl.textContent = 'Theme';
    const val = document.createElement('span');
    val.id = 'ctx-theme-val';
    btn.append(lbl, val);
    btn.addEventListener('click', () => {{
      apply(current() === 'dark' ? 'light' : 'dark', true);
      menu.classList.add('hidden');
    }});
    menu.insertBefore(btn, document.getElementById('ctx-reset-pin'));
    apply(current(), false);
  }};
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', mount);
  else mount();
}})();
</script>
</head>
<body>
"""


def render_interactive_graph_html(
    session: Session,
    *,
    host: str | None = None,
    theme: str | None = None,
) -> str:
    """Use the same SVG widget for a standalone document and for Codex/Claude snapshots.

    host=None: Antigravity/browser document. host="codex": inline fragment themed by the
    Codex host. host="claude": the same fragment wrapped in a self-contained page for the
    Claude app's file preview (no CDN, no host tokens), starting in `theme` (default dark)
    with an in-page light/dark toggle.
    """
    template = Path(__file__).with_name("graph_template.html").read_text(encoding="utf-8")
    head, rest = template.split("  <!-- BEGIN WIDGET -->\n", 1)
    widget, foot = rest.split("  <!-- END WIDGET -->\n", 1)
    if host is None:
        template = f"{head}{widget}{foot}"
    elif host in ("codex", "claude"):
        template = widget
        if host == "claude":
            resolved = theme if theme is not None else "dark"
            page_head = _claude_page_head(resolved, explicit_theme=theme is not None)
            template = f"{page_head}{widget}\n</body>\n</html>\n"
    else:
        raise ValueError(f"Unknown graph host '{host}'.")

    values = {
        "__TOPIC__": html.escape(session.topic),
        "__GRAPH_JSON__": _script_json(build_graph_structure(session)),
        "__STATE_JSON__": _script_json(build_graph_state(session)),
    }
    return re.sub(r"__TOPIC__|__GRAPH_JSON__|__STATE_JSON__", lambda m: values[m[0]], template)
