"""Interactive Antigravity-themed SVG knowledge graph widget generator for any Session DAG."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from .files import atomic_write
from .graph import (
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
    clean = " ".join(name.strip().split())
    if not clean:
        return [""]
    if len(clean) <= line1_max:
        return [clean]

    # Tokenize into (chunk, sep_after) where hyphenated pieces stay joined without spaces on the same line
    tokens: list[tuple[str, str]] = []
    words = clean.split(" ")
    for wi, w in enumerate(words):
        sep = " " if wi < len(words) - 1 else ""
        if "-" in w and len(w) > 1:
            parts = w.split("-")
            for pi, part in enumerate(parts):
                if pi < len(parts) - 1:
                    tokens.append((f"{part}-", ""))
                elif part:
                    tokens.append((part, sep))
                elif tokens:
                    # trailing hyphen (e.g. "foo-")
                    prev_txt, _ = tokens[-1]
                    tokens[-1] = (prev_txt, sep)
        else:
            tokens.append((w, sep))

    def _join(slice_tokens: list[tuple[str, str]]) -> str:
        out = ""
        for i, (txt, sep) in enumerate(slice_tokens):
            out += txt + (sep if i < len(slice_tokens) - 1 else "")
        return out

    line1_toks: list[tuple[str, str]] = []
    idx = 0
    for i, tok in enumerate(tokens):
        cand = _join(line1_toks + [tok])
        if not line1_toks or len(cand) <= line1_max:
            line1_toks.append(tok)
            idx = i + 1
        else:
            break
    line1 = _join(line1_toks)
    rem = tokens[idx:]
    if not rem:
        if len(line1) > line2_max:
            line1 = line1[: line2_max - 1].rstrip(" ,&-") + "…"
        return [line1]
    if len(line1) > line1_max:
        line1 = line1[: line1_max - 1].rstrip(" ,&-") + "…"

    line2_toks: list[tuple[str, str]] = []
    truncated = False
    for tok in rem:
        cand = _join(line2_toks + [tok])
        if not line2_toks or len(cand) <= line2_max:
            line2_toks.append(tok)
        else:
            truncated = True
            break
    line2 = _join(line2_toks)
    if len(line2) > line2_max:
        line2 = line2[: line2_max - 1].rstrip(" ,&-") + "…"
    elif truncated:
        line2 = line2.rstrip(" ,&-") + "…"
    return [line1, line2]


def _short_branch_label(index: int, branch_name: str) -> str:
    """Create a concise branch filter pill label like 'B1 Electrostatics'."""
    head = branch_name.split(",")[0].split("&")[0].strip()
    words = head.split()
    compact = " ".join(words[:2]) if words else branch_name
    if len(compact) > 16:
        compact = words[0][:15]
    return f"B{index + 1} {compact}"


def _pav_place_rows(desired: list[float], max_row: float) -> list[float]:
    """Place rows as close to desired parent barycenters as possible with >= 1.0 spacing in [0, max_row]."""
    n = len(desired)
    if n == 0:
        return []
    # Pool Adjacent Violators on z[i] = desired[i] - i so monotonicity equals y[i] - y[i-1] >= 1.0
    blocks: list[list[float]] = []  # [start, end, sum_z, count]
    for i, d in enumerate(desired):
        z = d - i
        blocks.append([float(i), float(i), z, 1.0])
        while len(blocks) >= 2 and (blocks[-2][2] / blocks[-2][3]) > (blocks[-1][2] / blocks[-1][3]):
            b2 = blocks.pop()
            b1 = blocks[-1]
            b1[1] = b2[1]
            b1[2] += b2[2]
            b1[3] += b2[3]

    y = [0.0] * n
    for start, end, sum_z, count in blocks:
        mean_z = sum_z / count
        for i in range(int(start), int(end) + 1):
            y[i] = mean_z + i

    if y[0] < 0.0:
        for i in range(n):
            low = 0.0 if i == 0 else y[i - 1] + 1.0
            if y[i] < low:
                y[i] = low
    if y[-1] > max_row:
        for i in range(n - 1, -1, -1):
            high = max_row if i == n - 1 else y[i + 1] - 1.0
            if y[i] > high:
                y[i] = high
    return [round(v, 2) for v in y]


def build_graph_structure(session: Session) -> dict[str, Any]:
    """Compute static DAG topology & layout (changes only when subskills/prereqs/encompasses change)."""
    layers = topological_layers(session, scope="all")
    by_id = {s.id: s for s in session.subskills}

    # Build branch metadata
    branch_ids = list(session.branches.keys()) if session.branches else []
    for s in session.subskills:
        if s.branch and s.branch not in branch_ids:
            branch_ids.append(s.branch)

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
    ancestors_of: dict[str, set[str]] = {}

    def _ancestors(sid: str) -> set[str]:
        if sid in ancestors_of:
            return ancestors_of[sid]
        seen: set[str] = set()
        stack = [p for p in by_id[sid].prereqs if p in by_id]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(p for p in by_id[cur].prereqs if p in by_id)
        ancestors_of[sid] = seen
        return seen

    direct_prereqs: dict[str, list[str]] = {}
    all_children: dict[str, list[str]] = {s.id: [] for s in session.subskills}
    for sub in session.subskills:
        valid_p = [p for p in sub.prereqs if p in by_id]
        for p in valid_p:
            all_children[p].append(sub.id)
        direct_prereqs[sub.id] = [
            p for p in valid_p if not any(p in _ancestors(other) for other in valid_p if other != p)
        ]

    # Same-branch slack tightening (branched courses only): if a non-root node in a later branch
    # sits multiple columns left of its earliest consumer(s) and all of those earliest consumers
    # belong to its own branch, slide it right to sit directly before them so branches stay
    # visually grouped without pulling earlier branches into later columns.
    if len(branch_ids) > 1:
        first_branch = branch_ids[0]
        for sub in sorted(session.subskills, key=lambda x: -global_col_of.get(x.id, 0)):
            ch = all_children[sub.id]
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
            elif n == comp_max_layer:
                rows = [float(i) for i in range(n)]
            elif comp_max_layer - n == 1:
                # Centered half-integer rails (e.g. 0.5/1.5 in 3-row, 0.5/1.5/2.5 in 4-row)
                rows = [i + 0.5 for i in range(n)]
            elif comp_max_layer / n <= 2.0:
                # Airy, balanced constellation spread across this component's height
                rows = [round((i + 0.5) * comp_max_layer / n - 0.5, 2) for i in range(n)]
            else:
                # Cap sibling spread in unusually tall single components via PAV near parent barycenters
                desired = [
                    (
                        sum(local_row[p] for p in direct_prereqs[sub.id] if p in local_row)
                        / sum(1 for p in direct_prereqs[sub.id] if p in local_row)
                        if any(p in local_row for p in direct_prereqs[sub.id])
                        else round((i + 0.5) * comp_max_layer / n - 0.5, 2)
                    )
                    for i, sub in enumerate(ordered)
                ]
                rows = _pav_place_rows(desired, comp_max_row)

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
    branch_ids = list(session.branches.keys()) if session.branches else []
    for s in session.subskills:
        if s.branch and s.branch not in branch_ids:
            branch_ids.append(s.branch)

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

    states: dict[str, list[Any]] = {}
    for sub in session.subskills:
        st = statuses.get(sub.id, "locked")
        lvl = sub.level
        credit = round(sub.implicit_review_credit, 2)
        penalty = round(sub.upward_penalty, 2)
        speed = topic_learning_speed(sub)
        covered = [fid for fid in sub.facets if fid in sub.covered_facets]
        if lvl == 0 and st == "locked" and credit == 0 and penalty == 0 and speed == 1.0 and not covered:
            continue
        entry: list[Any] = [lvl, st]
        if covered:
            entry.extend([credit, penalty, speed, covered])
        elif speed != 1.0:
            entry.extend([credit, penalty, speed])
        elif penalty > 0:
            entry.extend([credit, penalty])
        elif credit > 0:
            entry.append(credit)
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
    """Keep literal markup in course names from closing the script or becoming a comment."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")


def render_graph_structure_json(session: Session) -> str:
    """Render compact static GRAPH JSON."""
    return _script_json(build_graph_structure(session))


def render_graph_state_json(session: Session) -> str:
    """Render compact dynamic STATE JSON."""
    return _script_json(build_graph_state(session))


def graph_output_path(path: str | Path, *, snapshot: bool = False) -> Path:
    """Validate both the requested file and the destination of any symlink."""
    requested = Path(path).expanduser()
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
    create_if_missing: bool = False,
) -> Path | None:
    """Update a linked interactive HTML artifact on disk with live STATE (or full HTML if topology changed)."""
    raw_target = path if path is not None else session.graph_artifact
    if not raw_target:
        return None
    target = graph_output_path(raw_target)
    if not target.exists():
        if not create_if_missing:
            return None
        atomic_write(target, render_interactive_graph_html(session).encode("utf-8"))
        return target

    existing = target.read_text(encoding="utf-8")
    graph_json = render_graph_structure_json(session)
    state_json = render_graph_state_json(session)
    graph_re = re.compile(r"^(\s*const GRAPH = )(.+?)(;\s*)$", re.M)
    state_re = re.compile(r"^(\s*const STATE = )(.+?)(;\s*)$", re.M)
    gm = graph_re.search(existing)
    sm = state_re.search(existing)
    if gm and sm and gm.group(2) == graph_json:
        updated = state_re.sub(lambda m: f"{m.group(1)}{state_json}{m.group(3)}", existing, count=1)
    else:
        updated = render_interactive_graph_html(session)

    if updated != existing:
        atomic_write(target, updated.encode("utf-8"))
    return target


def _compact_html(doc: str) -> str:
    """Strip comments, blank lines, and CSS whitespace while keeping GRAPH/STATE on clean single lines."""
    doc = re.sub(r"<!--.*?-->", "", doc, flags=re.S)

    def _min_css(m: re.Match[str]) -> str:
        css = re.sub(r"\s+", " ", m.group(1)).strip()
        css = re.sub(r"\s*([{}:;,])\s*", r"\1", css)
        return f"<style>{css}</style>"

    doc = re.sub(r"<style>(.*?)</style>", _min_css, doc, flags=re.S)
    out: list[str] = []
    for raw in doc.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        out.append(line)
    return "\n".join(out) + "\n"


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
    if host in ("codex", "claude"):
        _, widget = template.split("<!-- BEGIN WIDGET -->", 1)
        widget, _ = widget.split("<!-- END WIDGET -->", 1)
        styles = Path(__file__).with_name("graph_codex.css").read_text(encoding="utf-8")
        template = f"<style>{styles}</style>\n{widget}"
        if host == "claude":
            resolved = theme if theme is not None else "dark"
            head = _claude_page_head(resolved, explicit_theme=theme is not None)
            template = f"{head}{template}\n</body>\n</html>\n"
    elif host is not None:
        raise ValueError(f"Unknown graph host '{host}'.")

    values = {
        "__TOPIC__": html.escape(session.topic),
        "__GRAPH_JSON__": render_graph_structure_json(session),
        "__STATE_JSON__": render_graph_state_json(session),
    }
    return re.sub(r"__TOPIC__|__GRAPH_JSON__|__STATE_JSON__", lambda m: values[m[0]], _compact_html(template))
