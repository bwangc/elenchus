"""Exact Jane Street SKILL.md ASCII skill map renderer and portable save/resume block codec."""

from __future__ import annotations

import base64
import json
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .graph import frontier_classification, topological_layers
from .models import LEVEL_LABELS, Misconception, Session, Subskill, utc_now_iso
from .rules import (
    calibration_stats,
    due_reviews,
    facet_coverage_summary,
    missing_promotion_requirements,
    select_default_focus,
    weakest_areas,
)
from .storage import sanitize_slug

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
    if session.graph_artifact:
        gpath = Path(session.graph_artifact).expanduser().resolve()
        if gpath.exists():
            lines.append(f"View graph: {gpath.as_uri()}")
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
    lines = [render_skill_map(session)]
    lines.append(
        f"Phase: {session.phase} | Mode: {session.mode} | Target: {session.target_level}/5 | "
        f"Difficulty: {session.difficulty} | Turn: {session.turn}"
    )
    if session.external_prereqs:
        lines.append(f"External prereqs: {', '.join(session.external_prereqs)}")

    lines.append("\nSubskill Evidence & Next-Level Requirements:")
    for sub in session.active_subskills():
        missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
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

    return "\n".join(lines)


def render_knowledge_graph(session: Session, all_branches: bool = False) -> str:
    """Mentor-side topological knowledge graph showing layers, prereq edges, and frontier status."""
    scope = "all" if all_branches else "active"
    layers = topological_layers(session, scope=scope)
    statuses = frontier_classification(session, scope=scope)
    by_id = {s.id: s for s in session.subskills}
    threshold = min(3, session.target_level)

    title = session.topic
    if session.active_branch and not all_branches:
        bname = session.branches.get(session.active_branch, session.active_branch)
        title = f"{session.topic} ({bname})"

    lines = [f"Knowledge Graph — {title} (target: {session.target_level}/5, prereq unlock >= {threshold}/5)"]
    if session.external_prereqs:
        lines.append(f"External prereqs: {', '.join(session.external_prereqs)}")
    lines.append("-" * 72)

    badge_map = {
        "mastered": "MASTERED",
        "frontier": "FRONTIER",
        "locked": "LOCKED  ",
    }

    for idx, layer in enumerate(layers):
        label = "foundations" if idx == 0 else f"tier {idx}"
        lines.append(f"Layer {idx} ({label}):")
        for sub in layer:
            st = badge_map[statuses[sub.id]]
            bar = _bar_10(sub.level * 2)
            focus_mark = "  <- focus" if sub.id == session.current_focus and session.phase == "teaching" else ""
            prereq_part = ""
            if sub.prereqs:
                parts = []
                for pid in sub.prereqs:
                    p = by_id.get(pid)
                    if p is None:
                        parts.append(f"{pid}?")
                    elif p.level < threshold:
                        parts.append(f"{pid}({p.level}/5!)")
                    else:
                        parts.append(f"{pid}({p.level}/5)")
                prereq_part = f"  <- [{', '.join(parts)}]"
            branch_tag = f" ({sub.branch})" if all_branches and sub.branch else ""
            fire_bits = []
            if sub.implicit_review_credit > 0:
                fire_bits.append(f"FIRe:{sub.implicit_review_credit:.2f}")
            if sub.upward_penalty > 0:
                fire_bits.append(f"pen:{sub.upward_penalty:.2f}")
            fire_tag = f"  [{', '.join(fire_bits)}]" if fire_bits else ""
            lines.append(
                f"  [{st}] {sub.id:<26} [{bar}] {sub.level}/5{branch_tag}{prereq_part}{fire_tag}{focus_mark}"
            )

    lines.append("-" * 72)
    frontier_ids = [sid for sid, st in statuses.items() if st == "frontier"]
    locked_ids = [sid for sid, st in statuses.items() if st == "locked"]
    mastered_ids = [sid for sid, st in statuses.items() if st == "mastered"]
    lines.append(
        f"Summary: {len(mastered_ids)} mastered | {len(frontier_ids)} frontier (unlocked) | {len(locked_ids)} locked"
    )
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


def parse_save_block(text: str, mode_override: Optional[str] = None) -> Session:
    """Restore a Session from either a STATE_TOKEN_V1 block or a plain-text SKILL.md save block."""
    match = re.search(r"STATE_TOKEN_V1:\s*([A-Za-z0-9_\-=]+)", text)
    if match:
        token = match.group(1).strip()
        raw = zlib.decompress(base64.urlsafe_b64decode(token.encode("ascii")))
        data = json.loads(raw.decode("utf-8"))
        session = Session.from_dict(data)
        if mode_override is not None:
            session.mode = mode_override
        return session

    return _parse_plain_text_save_block(text, mode_override=mode_override)


def _parse_plain_text_save_block(text: str, mode_override: Optional[str] = None) -> Session:
    """Fallback parser for human-readable SKILL.md save blocks (e.g. pasted from another chat)."""
    lines = [line.rstrip() for line in text.splitlines()]

    topic = ""
    slug_hint: Optional[str] = None
    mode_hint: Optional[str] = None
    target_level = 4
    difficulty = "normal"

    for line in lines:
        m_topic = re.match(r"^\s*Topic:\s*(.+)$", line, flags=re.IGNORECASE)
        if m_topic:
            raw_topic = m_topic.group(1).strip()
            # Strip trailing "overall: ######.... 58%" if copied from an ASCII skill map
            raw_topic = re.sub(r"\s+overall:\s*.*$", "", raw_topic, flags=re.IGNORECASE).strip()
            m_meta = re.search(r"\(([^)]*)\)\s*$", raw_topic)
            if m_meta:
                meta = m_meta.group(1)
                m_slug = re.search(r"slug:\s*([a-zA-Z0-9_-]+)", meta)
                m_mode = re.search(r"mode:\s*(exact|open)", meta)
                if m_slug:
                    slug_hint = m_slug.group(1)
                if m_mode:
                    mode_hint = m_mode.group(1)
                if m_slug or m_mode:
                    raw_topic = raw_topic[: m_meta.start()].strip()
            topic = raw_topic
            break

    m_target = re.search(r"Target:\s*([45])\s*/\s*5", text, flags=re.IGNORECASE)
    if m_target:
        target_level = int(m_target.group(1))
    m_diff = re.search(r"Difficulty:\s*(easier|normal|harder)", text, flags=re.IGNORECASE)
    if m_diff:
        difficulty = m_diff.group(1).lower()
    if mode_hint is None:
        m_mode_line = re.search(r"Mode:\s*(exact|open)", text, flags=re.IGNORECASE)
        if m_mode_line:
            mode_hint = m_mode_line.group(1).lower()

    subskills: list[Subskill] = []
    seen_ids: set[str] = set()
    focus_id: Optional[str] = None
    misconceptions: list[Misconception] = []
    covered_notes: list[str] = []

    now = utc_now_iso()
    section = "map"

    for line in lines:
        stripped = line.strip()
        if not stripped or set(stripped) <= {"-", "=", "*"}:
            continue
        lower = stripped.lower()
        if lower.startswith(("open misconceptions:", "misconceptions:")):
            section = "misconceptions"
            continue
        if lower.startswith(("resolved misconceptions:",)):
            section = "resolved_misconceptions"
            continue
        if lower.startswith(("covered:", "notes:", "what has been covered:")):
            section = "covered"
            continue
        if lower.startswith(("skill map:", "skills:", "subskills:")):
            section = "map"
            continue
        if lower.startswith(("topic:", "phase:", "target:", "difficulty:", "mode:", "active branch:")):
            continue

        if section == "misconceptions" and stripped.startswith(("-", "*")):
            body = stripped.lstrip("-* ").strip()
            m_tag = re.match(r"^\[([a-zA-Z0-9_-]+)\]\s*(.+)$", body)
            sub_ref = m_tag.group(1) if m_tag else (subskills[0].id if subskills else "general")
            desc = m_tag.group(2) if m_tag else body
            misconceptions.append(
                Misconception(
                    id=f"mc-{len(misconceptions) + 1:03d}",
                    subskill_id=sub_ref,
                    description=desc,
                    detected_at=now,
                    detected_turn=0,
                )
            )
            continue

        if section == "covered" and stripped.startswith(("-", "*")):
            covered_notes.append(stripped.lstrip("-* ").strip())
            continue

        if section == "map":
            parsed = _parse_plain_subskill_line(stripped)
            if parsed is None:
                continue
            sid, name, lvl, is_focus = parsed
            base_sid = sanitize_slug(sid)
            unique_sid = base_sid
            counter = 2
            while unique_sid in seen_ids:
                unique_sid = f"{base_sid}-{counter}"
                counter += 1
            seen_ids.add(unique_sid)
            subskills.append(
                Subskill(
                    id=unique_sid,
                    name=name,
                    level=lvl,
                    diagnostic_level=lvl,
                    last_checked_turn=0,
                    last_checked_at=now,
                    last_reviewed_turn=0,
                    last_reviewed_at=now,
                    review_stage=1 if lvl >= 3 else 0,
                )
            )
            if is_focus:
                focus_id = unique_sid

    if not subskills:
        raise ValueError(
            "Could not parse STATE_TOKEN_V1 or any '<subskill> ... <0-5>/5' skill lines from pasted save block."
        )

    if not topic:
        topic = "Resumed Session"
    slug = sanitize_slug(slug_hint or topic)
    resolved_mode = mode_override or mode_hint or "exact"

    # Fix any misconception subskill_id that doesn't match parsed subskills
    valid_ids = {s.id for s in subskills}
    for mc in misconceptions:
        if mc.subskill_id not in valid_ids:
            mc.subskill_id = subskills[0].id

    session = Session(
        slug=slug,
        topic=topic,
        created_at=now,
        updated_at=now,
        mode=resolved_mode,
        target_level=target_level,
        phase="teaching",
        difficulty=difficulty,
        current_focus=focus_id,
        subskills=subskills,
        misconceptions=misconceptions,
        covered_notes=covered_notes,
    )
    if session.current_focus is None:
        session.current_focus = select_default_focus(session)
    return session


def _parse_plain_subskill_line(line: str) -> Optional[tuple[str, str, int, bool]]:
    """Parse a single plain-text skill line into (id_hint, name, level, is_focus)."""
    cleaned = re.sub(r"^[-*•]\s+", "", line).strip()
    is_focus = bool(re.search(r"<-\s*(current\s+)?focus", cleaned, flags=re.IGNORECASE))

    # Format 1: "subskill A   [████████░░]  4/5  * independent" (or [#.] ASCII bars)
    m_bar = re.match(r"^(.+?)\s+\[[█░#.\-\s]{4,12}\]\s+([0-5])\s*/\s*5\b", cleaned)
    if m_bar:
        name = m_bar.group(1).strip()
        return name, name, int(m_bar.group(2)), is_focus

    # Format 2: "subskill_id: Subskill Name = 3/5 (...)"
    m_id_eq = re.match(r"^([a-zA-Z0-9_-]+)\s*:\s*(.+?)\s*=\s*([0-5])\s*/\s*5\b", cleaned)
    if m_id_eq:
        return m_id_eq.group(1).strip(), m_id_eq.group(2).strip(), int(m_id_eq.group(3)), is_focus

    # Format 3: "Subskill Name: 3/5" or "Subskill Name (3/5)" or "Subskill Name - 3/5" or "Subskill Name = 3/5"
    m_simple = re.match(r"^(.+?)\s*(?::|=|—|–|-|\()\s*([0-5])\s*/\s*5\)?", cleaned)
    if m_simple:
        name = m_simple.group(1).strip()
        return name, name, int(m_simple.group(2)), is_focus

    return None


def _days_since(iso_ts: Optional[str], now: datetime) -> Optional[int]:
    if not iso_ts:
        return None
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0, (now - dt).days)
    except ValueError:
        return None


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
) -> str:
    """Render a compact mentor-side cross-session learner profile."""
    prof = build_learner_profile(sessions, exclude_slugs=exclude_slugs, include_zero=include_zero)
    if not prof["courses"]:
        return "No prior sessions found."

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
