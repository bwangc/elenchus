"""Exact Jane Street SKILL.md ASCII skill map renderer and portable save/resume block codec."""

from __future__ import annotations

import base64
import json
import re
import zlib
from typing import Optional

from .models import LEVEL_LABELS, Session, Subskill
from .rules import calibration_stats, due_reviews, missing_promotion_requirements, weakest_areas

SOLID = "\u2588"  # █
LIGHT = "\u2591"  # ░
RULE_WIDTH = 65


def _bar_10(filled: int) -> str:
    filled = max(0, min(10, filled))
    return (SOLID * filled) + (LIGHT * (10 - filled))


def render_skill_map(session: Session, include_legend: bool = False, all_branches: bool = False) -> str:
    """Render the exact ASCII skill map specified by Jane Street's SKILL.md."""
    items = session.subskills if all_branches else session.active_subskills()
    pct = session.overall_pct(scope="all" if all_branches else "active")
    overall_blocks = round(pct / 10)

    title = session.topic
    if session.active_branch and not all_branches:
        branch_name = session.branches.get(session.active_branch, session.active_branch)
        title = f"{session.topic} ({branch_name})"

    left_header = f"Topic: {title}"
    right_header = f"overall: {_bar_10(overall_blocks)} {pct}%"
    width = max(RULE_WIDTH, len(left_header) + len(right_header) + 2)
    spacer = " " * max(2, width - len(left_header) - len(right_header))

    name_width = max([20] + [len(s.name) for s in items])
    lines = [
        f"{left_header}{spacer}{right_header}",
        "-" * max(width, name_width + 38),
    ]

    last_branch: Optional[str] = None
    for sub in items:
        if all_branches and sub.branch and sub.branch != last_branch:
            bname = session.branches.get(sub.branch, sub.branch)
            marker = " [active]" if sub.branch == session.active_branch else ""
            lines.append(f"[{bname}]{marker}")
            last_branch = sub.branch

        bar = _bar_10(sub.level * 2)
        tag = _status_tag(session, sub)
        suffix = f"  {tag}" if tag else ""
        lines.append(f"{sub.name:<{name_width}}  [{bar}]  {sub.level}/5{suffix}")

    lines.append("-" * max(width, name_width + 38))

    if include_legend:
        lines.append("0 unaware . 1 heard of it . 2 can follow along . 3 can do with help")
        lines.append("4 can do independently . 5 can teach it / handle edge cases")

    return "\n".join(lines)


def _status_tag(session: Session, sub: Subskill) -> str:
    if session.phase == "final_assessment":
        if sub.id in session.final_assessment.passed_subskills:
            return "* final passed"
        return "<- final pending"
    if sub.id == session.current_focus and session.phase == "teaching":
        return "<- current focus"
    if sub.level == 5:
        return "* mastery"
    if sub.level >= session.target_level:
        return "* independent"
    return ""


def render_verbose_status(session: Session) -> str:
    """Mentor-side status view showing evidence progress, open misconceptions, theses, reviews, and calibration."""
    lines = [render_skill_map(session, include_legend=True)]
    lines.append(
        f"Phase: {session.phase} | Mode: {session.mode} | Target: {session.target_level}/5 | "
        f"Difficulty: {session.difficulty} | Turn: {session.turn}"
    )

    lines.append("\nSubskill Evidence & Next-Level Requirements:")
    for sub in session.active_subskills():
        missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
        missing_txt = "ready/max" if not missing else "; ".join(missing)
        lines.append(
            f"  - {sub.id} ({sub.level}/5, passes={sub.total_passes}, "
            f"fails={sub.total_fails}, lapses={sub.lapses}): {missing_txt}"
        )

    open_mcs = [m for m in session.misconceptions if m.status == "open"]
    if open_mcs:
        lines.append("\nOpen Misconceptions:")
        for mc in open_mcs:
            lines.append(f"  - [{mc.id}] ({mc.subskill_id}, turn {mc.detected_turn}): {mc.description}")

    active_theses = [t for t in session.theses if t.status == "active"]
    if active_theses:
        lines.append("\nActive Theses / Takes:")
        for th in active_theses:
            conf = f" ({int(th.confidence * 100)}%)" if th.confidence is not None else ""
            crux = f" | crux: {th.crux}" if th.crux else ""
            lines.append(f"  - [{th.id}] ({th.subskill_id}){conf}: {th.claim}{crux}")

    reviews = due_reviews(session)
    if reviews:
        lines.append("\nDue Stealth Reviews (do NOT announce to learner):")
        for r in reviews:
            lines.append(
                f"  - {r['subskill_id']} (L{r['level']}, {r['turns_since']}t / {r['days_since']}d ago, "
                f"lapses={r['lapses']})"
            )

    cal = calibration_stats(session)
    if cal["count"] > 0:
        bias = cal["calibration_bias"]
        bias_label = "overconfident" if bias > 0.05 else ("underconfident" if bias < -0.05 else "well-calibrated")
        lines.append(
            f"\nCalibration ({cal['count']} checks): Brier={cal['brier_score']} | "
            f"Conf={int(cal['mean_confidence'] * 100)}% vs Acc={int(cal['accuracy'] * 100)}% ({bias_label}) | "
            f"High-conf misses={cal['overconfident_misses']}"
        )

    if session.overrides:
        lines.append(f"\nUser-Requested Overrides ({len(session.overrides)}):")
        for ovr in session.overrides[-5:]:
            sub_txt = f" ({ovr['subskill_id']})" if ovr.get("subskill_id") else ""
            lines.append(f"  - [{ovr['id']}] t{ovr['turn']} {ovr['action']}{sub_txt}: {ovr['reason']}")

    return "\n".join(lines)


def render_summary(session: Session) -> str:
    """Post-session or post-mastery summary highlighting weakest areas & conquered misconceptions."""
    lines = [render_skill_map(session, include_legend=False)]
    lines.append(f"\nSession Summary — {session.topic} (phase: {session.phase}, turns: {session.turn})")

    weak = weakest_areas(session)
    lines.append("\nWeakest / Most Fragile Areas (prioritize for future review):")
    for row in weak[:5]:
        lines.append(
            f"  - {row['name']} ({row['subskill_id']}): L{row['level']}/5 | "
            f"lapses={row['lapses']} | err={int(row['error_rate'] * 100)}% | "
            f"open_mc={row['open_misconceptions']} | da_caved={row['devil_advocate_caved']}"
        )

    resolved = [m for m in session.misconceptions if m.status == "resolved"]
    still_open = [m for m in session.misconceptions if m.status == "open"]
    if resolved:
        lines.append(f"\nConquered Misconceptions ({len(resolved)}):")
        for mc in resolved:
            lines.append(f"  - [{mc.id}] ({mc.subskill_id}): {mc.description}")
    if still_open:
        lines.append(f"\nStill Open Misconceptions ({len(still_open)}):")
        for mc in still_open:
            lines.append(f"  - [{mc.id}] ({mc.subskill_id}): {mc.description}")

    if session.theses:
        lines.append(f"\nRecorded Theses / Positions ({len(session.theses)}):")
        for th in session.theses:
            conf = f" [{int(th.confidence * 100)}%]" if th.confidence is not None else ""
            crux = f" — crux: {th.crux}" if th.crux else ""
            lines.append(f"  - [{th.id}] ({th.subskill_id}, {th.status}){conf}: {th.claim}{crux}")

    cal = calibration_stats(session)
    if cal["count"] > 0:
        lines.append(
            f"\nEpistemic Calibration: Brier={cal['brier_score']} over {cal['count']} estimates "
            f"(mean conf {int(cal['mean_confidence'] * 100)}%, accuracy {int(cal['accuracy'] * 100)}%, "
            f"high-conf misses={cal['overconfident_misses']})."
        )

    if session.overrides:
        lines.append(f"\nUser-Requested Overrides ({len(session.overrides)}):")
        for ovr in session.overrides:
            sub_txt = f" ({ovr['subskill_id']})" if ovr.get("subskill_id") else ""
            lines.append(f"  - [{ovr['id']}] {ovr['action']}{sub_txt}: {ovr['reason']}")

    return "\n".join(lines)


def export_save_block(session: Session) -> str:
    """Emit a compact, human-readable AND machine-resumable SKILL.md 'save state' block."""
    raw = json.dumps(session.to_dict(), separators=(",", ":")).encode("utf-8")
    token = base64.urlsafe_b64encode(zlib.compress(raw, level=9)).decode("ascii")

    open_mcs = [m for m in session.misconceptions if m.status == "open"]
    resolved_mcs = [m for m in session.misconceptions if m.status == "resolved"]

    lines = [
        "=== SOCRATIC TUTOR SAVED STATE ===",
        f"Topic: {session.topic} (slug: {session.slug}, mode: {session.mode})",
        f"Phase: {session.phase} | Target: {session.target_level}/5 | Difficulty: {session.difficulty} | Turn: {session.turn}",
    ]
    if session.active_branch:
        lines.append(f"Active branch: {session.active_branch} ({session.branches.get(session.active_branch, '')})")
    lines.append("Skill map:")
    for sub in session.subskills:
        focus = " <- focus" if sub.id == session.current_focus else ""
        lines.append(
            f"  - {sub.id}: {sub.name} = {sub.level}/5 ({LEVEL_LABELS[sub.level]}){focus}"
        )
    if open_mcs:
        lines.append("Open misconceptions:")
        for mc in open_mcs:
            lines.append(f"  - [{mc.subskill_id}] {mc.description}")
    if resolved_mcs:
        lines.append("Resolved misconceptions:")
        for mc in resolved_mcs[-5:]:
            lines.append(f"  - [{mc.subskill_id}] {mc.description}")
    active_theses = [t for t in session.theses if t.status == "active"]
    if active_theses:
        lines.append("Active theses:")
        for th in active_theses[-5:]:
            conf = f" ({int(th.confidence * 100)}%)" if th.confidence is not None else ""
            lines.append(f"  - [{th.subskill_id}]{conf} {th.claim}")
    if session.covered_notes:
        lines.append("Covered:")
        for note in session.covered_notes[-6:]:
            lines.append(f"  - {note}")
    lines.append(f"STATE_TOKEN_V1: {token}")
    lines.append("=== END SAVED STATE ===")
    return "\n".join(lines)


def parse_save_block(text: str) -> Session:
    """Restore a Session from an exported 'save state' block."""
    match = re.search(r"STATE_TOKEN_V1:\s*([A-Za-z0-9_\-=]+)", text)
    if not match:
        raise ValueError("Could not find STATE_TOKEN_V1 in pasted save block.")
    token = match.group(1).strip()
    raw = zlib.decompress(base64.urlsafe_b64decode(token.encode("ascii")))
    data = json.loads(raw.decode("utf-8"))
    return Session.from_dict(data)
