"""Self-contained HTML mastery, calibration, and spaced-review dashboard generator."""

from __future__ import annotations

import html
from pathlib import Path

from .graph import frontier_classification, topological_layers
from .models import LEVEL_LABELS, Session
from .rules import (
    calibration_stats,
    due_reviews,
    facet_coverage_summary,
    missing_promotion_requirements,
    weakest_areas,
)


def _esc(val: object) -> str:
    return html.escape(str(val), quote=True)


def generate_html_report(session: Session, output_path: Path | str) -> Path:
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    pct = session.overall_pct("active")
    cal = calibration_stats(session)
    reviews = due_reviews(session)
    weak = weakest_areas(session)

    total_checks = len(session.checks)
    total_passes = sum(1 for c in session.checks if c.outcome == "pass" and c.devil_advocate != "caved")
    pass_rate = f"{round(total_passes / total_checks * 100)}%" if total_checks else "—"
    da_held = sum(s.devil_advocate_held for s in session.subskills)
    da_caved = sum(s.devil_advocate_caved for s in session.subskills)
    da_total = da_held + da_caved
    da_rate = f"{round(da_held / da_total * 100)}% ({da_held}/{da_total})" if da_total else "—"
    open_mcs = [m for m in session.misconceptions if m.status == "open"]
    resolved_mcs = [m for m in session.misconceptions if m.status == "resolved"]

    # Subskill rows
    subskill_rows = []
    for sub in session.active_subskills():
        fill = sub.level * 20
        missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
        missing_str = "Minimum floor met (tutor judgment)" if not missing else " • ".join(missing)
        facet_html = ""
        if sub.facets:
            cov, unc = facet_coverage_summary(sub)
            facet_html = (
                f'<div class="muted">Facets {len(cov)}/{len(sub.facets)}: '
                f'✓ {_esc(", ".join(cov) or "none")}'
                + (f' • ○ {_esc(", ".join(unc))}' if unc else "")
                + "</div>"
            )
        badge = ""
        if sub.id == session.current_focus and session.phase == "teaching":
            badge = '<span class="badge focus">current focus</span>'
        elif sub.level == 5:
            badge = '<span class="badge mastery">mastery</span>'
        elif sub.level >= session.target_level:
            badge = '<span class="badge done">independent</span>'
        subskill_rows.append(
            f"""
            <tr>
              <td><strong>{_esc(sub.name)}</strong><div class="muted">{_esc(sub.id)} {badge}</div>{facet_html}</td>
              <td style="min-width:170px;">
                <div class="bar-wrap"><div class="bar-fill lvl-{sub.level}" style="width:{fill}%"></div></div>
                <div class="muted">{sub.level}/5 — {_esc(LEVEL_LABELS[sub.level])}</div>
              </td>
              <td>{sub.total_passes}P / {sub.total_partials}~ / {sub.total_fails}F</td>
              <td>{sub.lapses}</td>
              <td class="small">{_esc(missing_str)}</td>
            </tr>
            """
        )

    # Misconceptions
    mc_rows = []
    for mc in reversed(session.misconceptions):
        cls = "open" if mc.status == "open" else "resolved"
        mc_rows.append(
            f"""
            <tr>
              <td><span class="badge {cls}">{_esc(mc.status)}</span></td>
              <td><code>{_esc(mc.subskill_id)}</code></td>
              <td>{_esc(mc.description)}</td>
              <td class="muted">turn {mc.detected_turn}</td>
              <td class="small">{_esc(mc.resolution_note or '—')}</td>
            </tr>
            """
        )
    if not mc_rows:
        mc_rows.append('<tr><td colspan="5" class="muted">No misconceptions logged yet.</td></tr>')

    # Due reviews
    review_rows = []
    for r in reviews:
        review_rows.append(
            f"""
            <tr>
              <td><strong>{_esc(r['name'])}</strong> (<code>{_esc(r['subskill_id'])}</code>)</td>
              <td>L{r['level']}/5</td>
              <td>{r['turns_since']} turns / {r['days_since']}d ago</td>
              <td>{r['lapses']}</td>
              <td>{r['urgency']}</td>
            </tr>
            """
        )
    if not review_rows:
        review_rows.append('<tr><td colspan="5" class="muted">No spaced reviews currently overdue.</td></tr>')

    # Theses (for open-ended domains)
    thesis_rows = []
    for th in reversed(session.theses):
        conf = f"{int(th.confidence * 100)}%" if th.confidence is not None else "—"
        thesis_rows.append(
            f"""
            <tr>
              <td><span class="badge {_esc(th.status)}">{_esc(th.status)}</span></td>
              <td><code>{_esc(th.subskill_id)}</code></td>
              <td>{_esc(th.claim)}</td>
              <td>{conf}</td>
              <td class="small">{_esc(th.crux or '—')}</td>
            </tr>
            """
        )
    thesis_section = ""
    if session.mode == "open" or thesis_rows:
        if not thesis_rows:
            thesis_rows.append('<tr><td colspan="5" class="muted">No theses logged yet.</td></tr>')
        thesis_section = f"""
  <h2>Thesis &amp; Crux Ledger</h2>
  <table>
    <thead>
      <tr><th>Status</th><th>Subskill</th><th>Claim / Take</th><th>Conf</th><th>Falsifying Crux</th></tr>
    </thead>
    <tbody>
      {''.join(thesis_rows)}
    </tbody>
  </table>"""

    override_section = ""
    if session.overrides:
        ovr_rows = []
        for ovr in reversed(session.overrides):
            sub_txt = f"<code>{_esc(ovr['subskill_id'])}</code>" if ovr.get("subskill_id") else "—"
            detail = (
                f"L{ovr['old_level']}→{ovr['new_level']}"
                if "old_level" in ovr and "new_level" in ovr
                else _esc(ovr["action"])
            )
            ovr_rows.append(
                f"<tr><td class='muted'>#{ovr['turn']}</td><td><code>{_esc(ovr['action'])}</code></td>"
                f"<td>{sub_txt}</td><td>{detail}</td><td class='small'>{_esc(ovr['reason'])}</td></tr>"
            )
        override_section = f"""
  <h2>User-Requested Overrides</h2>
  <table>
    <thead>
      <tr><th>Turn</th><th>Action</th><th>Subskill</th><th>Effect</th><th>Reason</th></tr>
    </thead>
    <tbody>
      {''.join(ovr_rows)}
    </tbody>
  </table>"""

    # Recent checks
    check_rows = []
    for c in reversed(session.checks[-25:]):
        lvl_move = f"{c.level_before}→{c.level_after}" if c.level_before != c.level_after else f"L{c.level_after}"
        conf_str = f"{int(c.confidence * 100)}%" if c.confidence is not None else "—"
        rev_tag = ' <span class="badge rev">review</span>' if c.is_review else ""
        da_tag = (
            f' <span class="badge da-{c.devil_advocate}">DA:{c.devil_advocate}</span>'
            if c.devil_advocate != "not_tested"
            else ""
        )
        flaw_tag = f' <span class="badge open">flaw:{_esc(c.flaw)}</span>' if c.flaw else ""
        check_rows.append(
            f"""
            <tr>
              <td class="muted">#{c.turn}</td>
              <td><code>{_esc(c.subskill_id)}</code></td>
              <td><span class="badge out-{c.outcome}">{_esc(c.outcome)}</span>{rev_tag}{da_tag}{flaw_tag}</td>
              <td>{_esc(c.kind)} <span class="muted">({_esc(c.recall)})</span></td>
              <td>{conf_str}</td>
              <td>{lvl_move}</td>
              <td class="small">{_esc(c.note or '—')}</td>
            </tr>
            """
        )
    if not check_rows:
        check_rows.append('<tr><td colspan="7" class="muted">No checks recorded yet.</td></tr>')

    # Calibration card
    if cal["count"] > 0:
        brier_txt = f"{cal['brier_score']:.3f}"
        cal_sub = (
            f"Conf {int(cal['mean_confidence'] * 100)}% vs Acc {int(cal['accuracy'] * 100)}% "
            f"• {cal['overconfident_misses']} high-conf misses"
        )
    else:
        brier_txt = "—"
        cal_sub = "Log --confidence 0.0-1.0 on checks to track Brier score"

    weak_items = "".join(
        f"<li><strong>{_esc(w['name'])}</strong> (L{w['level']}/5, lapses={w['lapses']}, err={int(w['error_rate']*100)}%)</li>"
        for w in weak[:3]
    )

    # Knowledge Graph & Frontier layers
    layers = topological_layers(session, scope="active")
    frontier_map = frontier_classification(session, scope="active")
    by_id = {s.id: s for s in session.subskills}
    graph_rows = []
    for li, layer in enumerate(layers):
        layer_nodes = []
        for s in layer:
            st = frontier_map[s.id]
            st_cls = "done" if st == "mastered" else ("focus" if st == "frontier" else "abandoned")
            prereqs_txt = ""
            if s.prereqs:
                ptags = ", ".join(
                    f"{pid} (L{by_id[pid].level})" if pid in by_id else pid for pid in s.prereqs
                )
                prereqs_txt = f' <span class="muted">← {_esc(ptags)}</span>'
            layer_nodes.append(
                f'<li><span class="badge {st_cls}">{_esc(st)}</span> '
                f'<strong>{_esc(s.name)}</strong> (<code>{_esc(s.id)}</code>, L{s.level}/5){prereqs_txt}</li>'
            )
        graph_rows.append(
            f'<tr><td class="muted">Layer {li}</td><td><ul style="margin:0;">{"".join(layer_nodes)}</ul></td></tr>'
        )
    ext_prereqs_html = (
        f'<div class="muted" style="margin-bottom:8px;">External prereqs: {_esc(", ".join(session.external_prereqs))}</div>'
        if session.external_prereqs
        else ""
    )

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Socratic Tutor — {_esc(session.topic)}</title>
<style>
  :root {{
    --bg: #0c0f14;
    --panel: #141923;
    --border: #232b3a;
    --text: #e6edf3;
    --muted: #8b949e;
    --accent: #58a6ff;
    --green: #3fb950;
    --amber: #d29922;
    --red: #f85149;
    --purple: #bc8cff;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 28px;
    background: var(--bg);
    color: var(--text);
    font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  .wrap {{ max-width: 1120px; margin: 0 auto; }}
  header {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 12px;
    border-bottom: 1px solid var(--border);
    padding-bottom: 16px;
    margin-bottom: 22px;
  }}
  h1 {{ margin: 0; font-size: 22px; letter-spacing: -0.02em; }}
  h2 {{ margin: 26px 0 10px; font-size: 15px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); }}
  .meta {{ color: var(--muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; }}
  .grid {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    margin-bottom: 22px;
  }}
  .card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 14px 16px;
  }}
  .card .label {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; }}
  .card .value {{ font-size: 26px; font-weight: 600; margin: 4px 0; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }}
  .card .sub {{ color: var(--muted); font-size: 12px; }}
  table {{
    width: 100%;
    border-collapse: collapse;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
  }}
  th, td {{
    padding: 10px 12px;
    text-align: left;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }}
  th {{ color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: 0.04em; background: #10151e; }}
  tr:last-child td {{ border-bottom: none; }}
  code {{
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12px;
    background: #1b2230;
    padding: 2px 5px;
    border-radius: 4px;
  }}
  .muted {{ color: var(--muted); font-size: 12px; }}
  .small {{ font-size: 13px; }}
  .bar-wrap {{ height: 8px; background: #1e2636; border-radius: 4px; overflow: hidden; margin-bottom: 4px; }}
  .bar-fill {{ height: 100%; background: var(--accent); }}
  .lvl-0 {{ background: #30363d; }}
  .lvl-1 {{ background: var(--red); }}
  .lvl-2 {{ background: var(--amber); }}
  .lvl-3 {{ background: var(--accent); }}
  .lvl-4 {{ background: var(--green); }}
  .lvl-5 {{ background: var(--purple); }}
  .badge {{
    display: inline-block;
    padding: 1px 6px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 600;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }}
  .badge.focus {{ background: rgba(88,166,255,0.18); color: var(--accent); }}
  .badge.done {{ background: rgba(63,185,80,0.18); color: var(--green); }}
  .badge.mastery {{ background: rgba(188,140,255,0.2); color: var(--purple); }}
  .badge.open {{ background: rgba(248,81,73,0.18); color: var(--red); }}
  .badge.resolved {{ background: rgba(63,185,80,0.18); color: var(--green); }}
  .badge.active {{ background: rgba(88,166,255,0.18); color: var(--accent); }}
  .badge.revised {{ background: rgba(210,153,34,0.2); color: var(--amber); }}
  .badge.abandoned {{ background: rgba(139,148,158,0.2); color: var(--muted); }}
  .badge.out-pass {{ background: rgba(63,185,80,0.18); color: var(--green); }}
  .badge.out-partial {{ background: rgba(210,153,34,0.2); color: var(--amber); }}
  .badge.out-fail {{ background: rgba(248,81,73,0.18); color: var(--red); }}
  .badge.rev {{ background: rgba(188,140,255,0.18); color: var(--purple); }}
  .badge.da-held {{ background: rgba(63,185,80,0.15); color: var(--green); }}
  .badge.da-caved {{ background: rgba(248,81,73,0.18); color: var(--red); }}
  ul {{ margin: 6px 0 0; padding-left: 18px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>{_esc(session.topic)}</h1>
      <div class="meta">slug={_esc(session.slug)} • mode={_esc(session.mode)} • phase={_esc(session.phase)} • target={session.target_level}/5 • difficulty={_esc(session.difficulty)} • turn={session.turn}</div>
    </div>
    <div class="meta">updated {_esc(session.updated_at)}</div>
  </header>

  <div class="grid">
    <div class="card">
      <div class="label">Overall Mastery</div>
      <div class="value">{pct}%</div>
      <div class="sub">{sum(1 for s in session.active_subskills() if s.level >= session.target_level)}/{len(session.active_subskills())} subskills at target ({session.target_level}/5)</div>
    </div>
    <div class="card">
      <div class="label">Strict Pass Rate</div>
      <div class="value">{pass_rate}</div>
      <div class="sub">{total_passes} passes across {total_checks} checks</div>
    </div>
    <div class="card">
      <div class="label">Calibration (Brier)</div>
      <div class="value">{brier_txt}</div>
      <div class="sub">{_esc(cal_sub)}</div>
    </div>
    <div class="card">
      <div class="label">Devil's Advocate Defense</div>
      <div class="value">{da_rate}</div>
      <div class="sub">Misconceptions: {len(open_mcs)} open / {len(resolved_mcs)} resolved</div>
    </div>
  </div>

  <h2>Skill Map &amp; Promotion Evidence</h2>
  <table>
    <thead>
      <tr><th>Subskill</th><th>Level</th><th>Record</th><th>Lapses</th><th>Missing for Next Level</th></tr>
    </thead>
    <tbody>
      {''.join(subskill_rows)}
    </tbody>
  </table>

  <h2>Knowledge Graph &amp; Frontier</h2>
  {ext_prereqs_html}
  <table>
    <thead>
      <tr><th>Depth</th><th>Nodes &amp; Prerequisite Dependencies</th></tr>
    </thead>
    <tbody>
      {''.join(graph_rows)}
    </tbody>
  </table>

  <h2>Top Fragile / Weakest Areas</h2>
  <div class="card"><ul>{weak_items or '<li class="muted">No data yet.</li>'}</ul></div>

  <h2>Misconception Ledger</h2>
  <table>
    <thead>
      <tr><th>Status</th><th>Subskill</th><th>Misconception</th><th>Caught</th><th>Resolution</th></tr>
    </thead>
    <tbody>
      {''.join(mc_rows)}
    </tbody>
  </table>
  {thesis_section}
  {override_section}

  <h2>Spaced Review Queue (Internal Mentor View)</h2>
  <table>
    <thead>
      <tr><th>Subskill</th><th>Level</th><th>Time Since Review</th><th>Lapses</th><th>Urgency</th></tr>
    </thead>
    <tbody>
      {''.join(review_rows)}
    </tbody>
  </table>

  <h2>Recent Check History (Latest 25)</h2>
  <table>
    <thead>
      <tr><th>Turn</th><th>Subskill</th><th>Outcome</th><th>Kind / Recall</th><th>Conf</th><th>Level</th><th>Notes</th></tr>
    </thead>
    <tbody>
      {''.join(check_rows)}
    </tbody>
  </table>
</div>
</body>
</html>
"""
    out.write_text(doc, encoding="utf-8")
    return out
