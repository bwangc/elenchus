"""Exact Jane Street SKILL.md ASCII skill map, status, and summary renderers."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .cards.signals import course_card_signals, format_signals_line
from .language_plan import format_plan_line, plan_summary
from .models import STRATEGY_PLAYBOOKS, CheckRecord, Session, Subskill, parse_utc_iso
from .rules import (
    calibration_stats,
    due_reviews,
    facet_coverage_summary,
    missing_promotion_requirements,
    weakest_areas,
)

SOLID = "\u2588"  # █
LIGHT = "\u2591"  # ░
RULE_WIDTH = 65


def _bar_10(filled: int) -> str:
    filled = max(0, min(10, filled))
    return (SOLID * filled) + (LIGHT * (10 - filled))


def render_skill_map(session: Session, all_branches: bool = False) -> str:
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
            tags: list[str] = []
            if sub.branch in session.completed_branches:
                tags.append("completed")
            if sub.branch == session.active_branch:
                tags.append("active")
            marker = f" [{', '.join(tags)}]" if tags else ""
            lines.append(f"[{bname}]{marker}")
            last_branch = sub.branch

        bar = _bar_10(sub.level * 2)
        tag = _status_tag(session, sub)
        suffix = f"  {tag}" if tag else ""
        lines.append(f"{sub.name:<{name_width}}  [{bar}]  {sub.level}/5{suffix}")

    lines.append("-" * max(width, name_width + 38))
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


def _check_line(check: CheckRecord) -> str:
    review = " [REVIEW]" if check.is_review else ""
    facet = f" facet={check.facet}" if check.facet else ""
    flaw = f" flaw={check.flaw}" if check.flaw else ""
    note = f" — {check.note}" if check.note else ""
    return (
        f"  - t{check.turn} {check.subskill_id} {check.outcome} "
        f"({check.kind}/{check.recall}{facet}{flaw}){review}{note}"
    )


def _diagnostic_lines(session: Session) -> list[str]:
    active_ids = {s.id for s in session.active_subskills()}
    return [
        f"  - {q['subskill_id']} {q['outcome']} {q.get('difficulty_band', '')} — {q.get('summary', '')}"
        for q in session.diagnostic_log if q.get("subskill_id") in active_ids
    ]


def render_resume(session: Session, *, state_dir: Optional[Path | str] = None) -> str:
    """Return recent context for the active branch, to accompany the next action."""
    active = session.active_subskills()
    ids = {s.id for s in active}
    branch = f" / {session.branches.get(session.active_branch, session.active_branch)}" if session.active_branch else ""
    emb = " | embodied" if session.embodied else ""
    strat = f" | strategy={session.strategy}" if session.strategy else ""
    lines = [
        f"{session.topic}{branch} | turn {session.turn} | target {session.target_level}/5 | {session.difficulty}{emb}{strat}",
    ]
    if session.strategy and session.strategy in STRATEGY_PLAYBOOKS:
        lines.append(f"Playbook: read {STRATEGY_PLAYBOOKS[session.strategy]}")
    sig = course_card_signals(state_dir, session) if state_dir is not None else None
    if session.language_plan:
        pline = format_plan_line(plan_summary(session, card_signals=sig))
        if pline:
            lines.append(pline)
    if sig is not None:
        sig_line = format_signals_line(sig)
        if sig_line:
            lines.append(sig_line)
        if session.strategy == "language" and sig.get("known_chunks"):
            lines.append("Known chunks: " + ", ".join(sig["known_chunks"][:15]))
    if session.phase == "diagnostic":
        lines.append("Skills: " + ", ".join(f"{s.id} ({s.name})" for s in active))
        lines.extend(_diagnostic_lines(session)[-5:])
    else:
        lines.append("Levels: " + ", ".join(f"{s.id}={s.level}" for s in active))
        if session.phase == "teaching" and session.current_focus in ids:
            focus = session.get_subskill(session.current_focus)
            lines.append(f"Focus: {focus.id} | passes since level change: {len(focus.evidence_since_level)}")
            if focus.covered_facets:
                lines.append("Covered: " + ", ".join(focus.covered_facets))
            if focus.just_explained_turn is not None and session.turn - focus.just_explained_turn < 2:
                lines.append(f"Explained t{focus.just_explained_turn}. Re-test from a fresh angle.")
        recent = [c for c in session.checks if c.subskill_id in ids][-4:]
        lines.extend(_check_line(c) for c in recent)
    for entry in session.overrides:
        if entry["action"] == "rule" and (not entry.get("subskill_id") or entry["subskill_id"] in ids):
            lines.append(f"Approved rule ({entry.get('subskill_id', 'course')}): {entry['reason']}")
    return "\n".join(lines)


def render_verbose_status(session: Session, *, state_dir: Optional[Path | str] = None) -> str:
    """Mentor-side status view showing evidence progress, open misconceptions, theses, reviews, and calibration."""
    lines = [render_skill_map(session)]
    emb = " | Embodied: on" if session.embodied else ""
    strat = f" | Strategy: {session.strategy}" if session.strategy else ""
    lines.append(
        f"Phase: {session.phase} | Mode: {session.mode}{emb}{strat} | Target: {session.target_level}/5 | "
        f"Difficulty: {session.difficulty} | Turn: {session.turn}"
    )
    if session.strategy and session.strategy in STRATEGY_PLAYBOOKS:
        lines.append(f"Playbook: read {STRATEGY_PLAYBOOKS[session.strategy]}")
    sig = course_card_signals(state_dir, session) if state_dir is not None else None
    if session.language_plan:
        pline = format_plan_line(plan_summary(session, card_signals=sig))
        if pline:
            lines.append(pline)
    if sig is not None:
        sig_line = format_signals_line(sig)
        if sig_line:
            lines.append(sig_line)
        if session.strategy == "language" and sig.get("known_chunks"):
            lines.append("Known chunks: " + ", ".join(sig["known_chunks"][:20]))
    if session.external_prereqs:
        lines.append(f"External prereqs: {', '.join(session.external_prereqs)}")

    if session.phase == "diagnostic":
        probes = _diagnostic_lines(session)
        if probes:
            lines.append("\nDiagnostic probes in this branch:")
            lines.extend(probes)

    lines.append("\nSubskill Evidence & Next-Level Requirements:")
    for sub in session.active_subskills():
        missing = missing_promotion_requirements(
            sub, mode=session.mode, embodied=session.embodied, strategy=session.strategy
        )
        missing_txt = "minimum floor met (tutor judgment to promote)" if not missing else "; ".join(missing)
        prereq_txt = f" [prereqs: {', '.join(sub.prereqs)}]" if sub.prereqs else ""
        lines.append(
            f"  - {sub.id} ({sub.level}/5, passes={sub.total_passes}, "
            f"fails={sub.total_fails}, lapses={sub.lapses}){prereq_txt}: {missing_txt}"
        )
        if sub.facets:
            cov, unc = facet_coverage_summary(sub)
            lines.append(
                f"      facets ({len(cov)}/{len(sub.facets)} unprompted): "
                f"covered=[{', '.join(cov) or 'none'}] | uncovered=[{', '.join(unc) or 'none'}]"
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
            ko_txt = f", knockouts=[{', '.join(r['knockout_targets'])}]" if r.get("knockout_targets") else ""
            pen_txt = f", penalty={r['upward_penalty']}" if r.get("upward_penalty") else ""
            lines.append(
                f"  - {r['subskill_id']} (L{r['level']}, {r['turns_since']}t / {r['days_since']}d ago, "
                f"lapses={r['lapses']}{pen_txt}{ko_txt})"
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

    if session.checks:
        recent = session.checks[-8:]
        lines.append(f"\nRecent Checks (last {len(recent)}):")
        lines.extend(_check_line(c) for c in recent)

    return "\n".join(lines)


def render_summary(session: Session) -> str:
    """Post-session or post-mastery summary highlighting weakest areas & conquered misconceptions."""
    lines = [render_skill_map(session)]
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


def _days_since(iso_ts: Optional[str], now: datetime) -> Optional[int]:
    dt = parse_utc_iso(iso_ts)
    if dt is None:
        return None
    return max(0, (now - dt).days)


def build_learner_profile(
    sessions: list[Session],
    exclude_slugs: set[str] | None = None,
    include_zero: bool = False,
) -> dict[str, Any]:
    """Build a compact cross-session learner memory digest for knowledge transfer."""
    excluded = exclude_slugs or set()
    now = datetime.now(timezone.utc)
    courses: list[dict[str, Any]] = []

    for s in sessions:
        if s.slug in excluded:
            continue
        strong: list[dict[str, Any]] = []
        building: list[dict[str, Any]] = []
        untouched: list[dict[str, Any]] = []

        for sub in s.subskills:
            age_days = _days_since(sub.last_checked_at or s.updated_at, now)
            covered_facets, _ = facet_coverage_summary(sub)
            entry = {
                "id": sub.id,
                "name": sub.name,
                "level": sub.level,
                "days_since_checked": age_days,
                "stale": bool(age_days is not None and age_days >= 14),
                "covered_facets": covered_facets,
            }
            if sub.level >= 3:
                strong.append(entry)
            elif sub.level > 0:
                building.append(entry)
            elif include_zero:
                untouched.append(entry)

        theses = [
            {"id": t.id, "subskill_id": t.subskill_id, "claim": t.claim, "crux": t.crux}
            for t in s.theses
            if t.status == "active"
        ]
        open_mcs = [
            {"id": m.id, "subskill_id": m.subskill_id, "description": m.description}
            for m in s.misconceptions
            if m.status == "open"
        ]
        courses.append(
            {
                "slug": s.slug,
                "topic": s.topic,
                "mode": s.mode,
                "phase": s.phase,
                "overall_pct": s.overall_pct(scope="all"),
                "updated_at": s.updated_at,
                "strong_skills": strong,
                "building_skills": building,
                "untouched_skills": untouched,
                "active_theses": theses,
                "open_misconceptions": open_mcs,
            }
        )

    return {"course_count": len(courses), "courses": courses}


def render_learner_profile(
    sessions: list[Session],
    exclude_slugs: set[str] | None = None,
    include_zero: bool = False,
    brief: bool = False,
) -> str:
    """Render a compact mentor-side cross-session learner profile."""
    prof = build_learner_profile(sessions, exclude_slugs=exclude_slugs, include_zero=include_zero)
    if not prof["courses"]:
        return "No prior sessions found."

    if brief:
        lines = []
        for course in prof["courses"]:
            lines.append(f"{course['slug']} — {course['topic']} [{course['phase']}]")
            if course["strong_skills"]:
                lines.append("  " + ", ".join(
                    f"{sk['name']} L{sk['level']}" + (" (stale)" if sk["stale"] else "")
                    for sk in course["strong_skills"]
                ))
            for thesis in course["active_theses"]:
                lines.append(f"  Thesis ({thesis['subskill_id']}): {thesis['claim']}")
            for mc in course["open_misconceptions"]:
                lines.append(f"  Misconception ({mc['subskill_id']}): {mc['description']}")
        return "\n".join(lines)

    lines = [f"Learner Cross-Session Profile ({prof['course_count']} courses):"]
    lines.append("=" * 80)
    for c in prof["courses"]:
        updated = (c["updated_at"] or "")[:10]
        lines.append(
            f"{c['slug']} — {c['topic']}  "
            f"[{c['overall_pct']}% | {c['mode']} | {c['phase']} | {updated}]"
        )
        if c["strong_skills"]:
            lines.append("  Strong / working (3+/5):")
            for sk in c["strong_skills"]:
                stale_tag = f", stale {sk['days_since_checked']}d" if sk["stale"] else ""
                facets = f" | facets: {', '.join(sk['covered_facets'])}" if sk["covered_facets"] else ""
                lines.append(f"    - {sk['id']} ({sk['name']}) [{sk['level']}/5{stale_tag}]{facets}")
        if c["building_skills"]:
            b_txt = ", ".join(f"{sk['id']} ({sk['level']}/5)" for sk in c["building_skills"])
            lines.append(f"  Building (1-2/5): {b_txt}")
        if include_zero and c["untouched_skills"]:
            u_txt = ", ".join(sk["id"] for sk in c["untouched_skills"])
            lines.append(f"  Untouched (0/5): {u_txt}")
        if c["active_theses"]:
            lines.append("  Personal frameworks / theses:")
            for th in c["active_theses"]:
                lines.append(f"    - [{th['subskill_id']}] {th['claim']}")
        if c["open_misconceptions"]:
            lines.append("  Open misconceptions to watch:")
            for mc in c["open_misconceptions"]:
                lines.append(f"    - [{mc['subskill_id']}] {mc['description']}")
        if not (c["strong_skills"] or c["building_skills"] or c["active_theses"] or c["open_misconceptions"]):
            lines.append("  (No placed or checked skills yet)")
    return "\n".join(lines)
