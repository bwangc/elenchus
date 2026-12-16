"""Strict evaluation, spaced-review scheduling, and mastery rules from Jane Street's SKILL.md."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from .graph import (
    SkillGraph,
    suggest_diagnostic_node,
    validate_dag,
    weakest_ancestor_for_remediation,
)
from .models import (
    APPLIED_KINDS,
    DAY_INTERVALS,
    LEVEL_LABELS,
    TURN_INTERVALS,
    VALID_DEVIL_ADVOCATE,
    VALID_DIFFICULTIES,
    VALID_KINDS,
    VALID_MODES,
    VALID_OPEN_FLAWS,
    VALID_OUTCOMES,
    VALID_RECALL_MODES,
    VALID_THESIS_STATUSES,
    CheckRecord,
    FinalAssessmentState,
    Misconception,
    Session,
    Subskill,
    Thesis,
    utc_now_iso,
)


def skepticism_tier(level: int, mode: str, difficulty: str) -> tuple[str, str]:
    """Return (tier_name, mentor_guidance) calibrating skepticism to level & user goal."""
    if mode != "open":
        if level <= 1 and difficulty != "harder":
            return ("foundational", "Focus on building core mechanics before adversarial twists.")
        if level >= 4 or difficulty == "harder":
            return ("deep", "Use edge cases, subtle flaws, and occasional devil's advocate.")
        return ("standard", "Probe predictions, mechanisms, and concrete applications.")

    if level <= 2 and difficulty != "harder":
        return (
            "none",
            "Skepticism tier: NONE (L0-2). Build the factual, chronological, and basic causal map first. "
            "No adversarial nitpicking.",
        )
    if level == 3 and difficulty != "harder":
        return (
            "light",
            "Skepticism tier: LIGHT (L3). Sanity-check clear factual or causal gaps only; "
            "reward honest 'I don't know' calibration.",
        )
    if level == 4 and difficulty != "harder":
        return (
            "proportionate",
            "Skepticism tier: PROPORTIONATE (L4). Good-faith Skeptical Peer bar: raise at most 1-2 "
            "highest-leverage rival explanations (never obscure trivia or infinite nitpicks). "
            "No fake both-sidesism: if consensus is overwhelming, test what decisive evidence grounds it "
            "(source_critique) or focus debate on genuine open sub-questions. Compare alternatives rather "
            "than demanding 100% proof; reward honest uncertainty.",
        )
    return (
        "deep",
        "Skepticism tier: DEEP (L5 / harder). Full Skeptical Peer cross-examination unlocked: "
        "probe rival schools, boundary conditions, and falsifying cruxes — EXCEPT on overwhelming-consensus "
        "points, where you test decisive independent lines of evidence (source_critique) rather than "
        "manufacturing fringe counter-arguments.",
    )


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


@dataclass
class CheckResult:
    check: CheckRecord
    level_changed: bool
    old_level: int
    new_level: int
    guidance: list[str] = field(default_factory=list)
    missing_for_next_level: list[str] = field(default_factory=list)
    phase_changed: bool = False
    new_phase: str = ""


def missing_promotion_requirements(
    subskill: Subskill,
    target_level: Optional[int] = None,
    mode: str = "exact",
) -> list[str]:
    """Return exact unmet requirements to advance subskill by +1 level."""
    if subskill.level >= 5:
        return []

    next_level = subskill.level + 1
    valid_ev = [e for e in subskill.evidence_since_level if e.get("devil_advocate") != "caved"]
    missing: list[str] = []

    if len(valid_ev) < 2:
        missing.append(f"{len(valid_ev)}/2 independent passing checks since level {subskill.level}")

    unprompted_count = sum(1 for e in valid_ev if e.get("recall") == "unprompted")
    required_unprompted = 2 if next_level >= 4 else 1
    if unprompted_count < required_unprompted:
        if required_unprompted == 2:
            missing.append(
                f"{unprompted_count}/2 unprompted first-try passes required for level {next_level} "
                "(retries after nudges/explanations don't count as unprompted)"
            )
        else:
            missing.append("at least 1 unprompted recall pass (not immediately after explanation or nudge)")

    if next_level == 4:
        has_applied = any(e.get("kind") in APPLIED_KINDS for e in valid_ev)
        if not has_applied:
            if mode == "open":
                missing.append(
                    "at least 1 analytical check (explain/apply/steelman/source_critique/synthesis/flaw_find)"
                )
            else:
                missing.append("at least 1 applied check (predict/explain/apply/flaw_find/debug/exercise)")

    if next_level == 5:
        if mode == "open":
            has_counter = any(
                e.get("kind") in {"edge_case", "adversarial", "steelman", "source_critique"}
                or e.get("devil_advocate") == "held"
                for e in valid_ev
            )
            has_teach_or_crux = any(e.get("kind") in {"teach_back", "crux", "synthesis"} for e in valid_ev)
            if not has_counter:
                missing.append(
                    "1 steelman, adversarial, or source_critique (decisive evidence basis) pass for level 5"
                )
            if not has_teach_or_crux:
                missing.append("1 teach_back, crux, or synthesis pass (clear framing of evidence/views) for level 5")
        else:
            has_edge_or_adv = any(
                e.get("kind") in {"edge_case", "adversarial"} or e.get("devil_advocate") == "held"
                for e in valid_ev
            )
            has_teach = any(e.get("kind") == "teach_back" for e in valid_ev)
            if not has_edge_or_adv:
                missing.append("1 edge_case or adversarial (devil's advocate) pass for level 5")
            if not has_teach:
                missing.append("1 teach_back pass (clear explanation you'd trust them to teach) for level 5")

    return missing


def _active_skill(session: Session, sid: str) -> Subskill:
    sub = session.get_subskill(sid)
    if session.active_branch and sub.branch != session.active_branch:
        raise ValueError(f"'{sid}' is outside the active branch '{session.active_branch}'. Switch branches first.")
    return sub


def switch_branch(session: Session, branch: str) -> None:
    """Move the current assessment with its branch, including interrupted attempts."""
    if branch not in session.branches:
        raise ValueError(f"Unknown branch '{branch}'. Available: {list(session.branches)}")
    if branch == session.active_branch:
        return
    active = [s for s in session.subskills if s.branch == branch]
    if not active:
        raise ValueError(f"Branch '{branch}' has no subskills.")

    if session.active_branch and session.final_assessment.attempt_number:
        session.branch_assessments[session.active_branch] = session.final_assessment
    session.active_branch = branch
    session.final_assessment = session.branch_assessments.pop(branch, FinalAssessmentState())
    session.last_promotion = None
    session.current_focus = None
    if branch in session.completed_branches:
        session.phase = "completed"
    elif session.final_assessment.active:
        session.phase = "final_assessment"
    elif any(s.diagnostic_level is not None for s in active):
        session.phase = "teaching"
        session.current_focus = select_default_focus(session)
    else:
        session.phase = "diagnostic"


def record_diagnostic_question(
    session: Session,
    subskill_id: str,
    outcome: str,
    summary: str,
    difficulty_band: str = "medium",
) -> dict[str, Any]:
    if session.phase != "diagnostic":
        raise ValueError(f"Session is in phase '{session.phase}', not 'diagnostic'.")
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"Invalid outcome '{outcome}'. Must be one of {VALID_OUTCOMES}.")
    _active_skill(session, subskill_id)

    session.turn += 1
    entry = {
        "turn": session.turn,
        "timestamp": utc_now_iso(),
        "subskill_id": subskill_id,
        "outcome": outcome,
        "difficulty_band": difficulty_band,
        "summary": summary,
    }
    session.diagnostic_log.append(entry)
    return entry


def apply_diagnostic_placement(
    session: Session,
    placements: dict[str, int],
    focus_id: Optional[str] = None,
) -> list[str]:
    """Place initial levels 0-5 from diagnostic and move to teaching phase."""
    if session.phase != "diagnostic":
        raise ValueError("Placement is only available during the initial diagnostic for this branch.")
    active = session.active_subskills()
    if not active or any(s.diagnostic_level is not None for s in active):
        raise ValueError("Placement requires an unplaced, nonempty branch.")
    # Validate the entire batch before changing any evidence or timestamps.
    if focus_id is not None:
        _active_skill(session, focus_id)
    for sid, level in placements.items():
        _active_skill(session, sid)
        if not 0 <= level <= 5:
            raise ValueError(f"Level for '{sid}' must be 0..5, got {level}.")

    now = utc_now_iso()
    notes: list[str] = []

    for sub in active:
        if sub.id in placements:
            sub.level = placements[sub.id]
            sub.evidence_since_level = []
            sub.consecutive_failures = 0
            sub.review_stage = 1 if sub.level >= 3 else 0
        sub.diagnostic_level = sub.level
        sub.last_checked_turn = session.turn
        sub.last_checked_at = now
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now

    session.phase = "teaching"
    session.current_focus = focus_id if focus_id is not None else select_default_focus(session)

    active_ids = {s.id for s in active}
    branch_diag_count = sum(1 for d in session.diagnostic_log if d.get("subskill_id") in active_ids)
    if branch_diag_count < 3:
        notes.append(
            f"Note: only {branch_diag_count} diagnostic questions logged for the active scope "
            "(SKILL.md recommends 3-5 probing questions spanning easy to hard)."
        )

    return notes


def unmet_prereqs(session: Session, subskill: Subskill, min_level: int = 3) -> list[Subskill]:
    """Return prerequisite subskills whose level is still below min(min_level, target_level)."""
    return SkillGraph(session).unmet_prereqs(subskill, min_level)


def _frontier_compression_score(graph: SkillGraph, sub: Subskill, turn: int) -> float:
    """Measure how much aging review burden on ancestors this frontier subskill implicitly fends off."""
    score = 0.0
    for aid, w in graph.flows(sub.id).items():
        anc = graph.by_id[aid]
        if anc.level < 2:
            continue
        stage = min(anc.review_stage, len(TURN_INTERVALS) - 1)
        last_t = anc.last_reviewed_turn if anc.last_reviewed_turn is not None else (anc.last_checked_turn or 0)
        turns_since = max(0, turn - last_t)
        progress = min(1.5, turns_since / max(TURN_INTERVALS[stage], 1))
        score += w * (progress + 0.5 * anc.upward_penalty)
    return round(score, 4)


def select_default_focus(session: Session) -> Optional[str]:
    """Choose the next frontier subskill (prereqs solid first, lowest level, core fan-out, review compression)."""
    active = session.active_subskills()
    candidates = [s for s in active if s.level < session.target_level]
    if not candidates:
        return None

    graph = SkillGraph(session)
    active_ids = {s.id for s in active}
    frontier = []
    branch_frontier = []
    for sub in candidates:
        unmet = graph.unmet_prereqs(sub)
        if not unmet:
            frontier.append(sub)
        elif all(p.id not in active_ids for p in unmet):
            branch_frontier.append(sub)

    def _frontier_key(s: Subskill) -> tuple[int, int, float]:
        # Lowest level first; among ties, prioritize core trunks (most downstream dependents)
        # then highest FIRe compression score (fends off aging ancestor reviews).
        core_fanout = len(graph.descendants(s.id))
        return (s.level, -core_fanout, -_frontier_compression_score(graph, s, session.turn))

    # Relax cross-branch prerequisites only when nothing is fully unlocked.
    if frontier or branch_frontier:
        return min(frontier or branch_frontier, key=_frontier_key).id

    # Fallback: lowest level in curriculum order
    return min(candidates, key=lambda s: s.level).id


def add_subskill(
    session: Session,
    subskill_id: str,
    name: str,
    short_name: str = "",
    level: int = 0,
    branch: Optional[str] = None,
    description: str = "",
    level5_criteria: str = "",
    prereqs: Optional[list[str]] = None,
    position: str = "end",
) -> Subskill:
    """Add a new subskill mid-session cleanly."""
    if not (0 <= level <= 5):
        raise ValueError(f"Level must be 0..5, got {level}.")
    if position not in ("start", "end"):
        raise ValueError(f"Position must be 'start' or 'end', got {position!r}.")
    if any(s.id == subskill_id for s in session.subskills):
        raise ValueError(f"Subskill '{subskill_id}' already exists.")

    resolved_branch = branch
    if resolved_branch is None and session.active_branch:
        resolved_branch = session.active_branch
    if resolved_branch is not None and session.branches and resolved_branch not in session.branches:
        raise ValueError(f"Unknown branch '{resolved_branch}'. Available: {list(session.branches.keys())}")

    valid_ids = {s.id for s in session.subskills}
    clean_prereqs = list(dict.fromkeys(prereqs or []))
    for pid in clean_prereqs:
        if pid not in valid_ids:
            raise ValueError(f"Unknown prerequisite subskill '{pid}'. Available: {sorted(valid_ids)}")

    now = utc_now_iso()
    sub = Subskill(
        id=subskill_id,
        name=name.strip(),
        short_name=short_name.strip(),
        branch=resolved_branch,
        description=description.strip(),
        level=level,
        diagnostic_level=level if session.phase != "diagnostic" else None,
        last_checked_turn=session.turn if session.phase != "diagnostic" else None,
        last_checked_at=now if session.phase != "diagnostic" else None,
        last_reviewed_turn=session.turn if session.phase != "diagnostic" else None,
        last_reviewed_at=now if session.phase != "diagnostic" else None,
        review_stage=1 if level >= 3 else 0,
        level5_criteria=level5_criteria.strip(),
        prereqs=clean_prereqs,
    )
    if position == "start":
        session.subskills.insert(0, sub)
    else:
        session.subskills.append(sub)

    try:
        validate_dag(session.subskills)
    except ValueError:
        session.subskills.remove(sub)
        raise

    if session.phase == "completed" and level < session.target_level and sub.branch == session.active_branch:
        session.phase = "teaching"
        if session.active_branch and session.active_branch in session.completed_branches:
            session.completed_branches.remove(session.active_branch)
        session.current_focus = sub.id
    elif session.phase == "teaching" and session.current_focus is None:
        session.current_focus = select_default_focus(session)

    return sub


def remove_subskill(session: Session, subskill_id: str) -> Subskill:
    """Remove a subskill from a session (refusing to leave an active scope empty)."""
    target = session.get_subskill(subskill_id)
    same_scope = [s for s in session.subskills if s.branch == target.branch]
    if len(same_scope) <= 1:
        raise ValueError(f"Cannot remove '{subskill_id}' — it is the last subskill in its scope.")

    session.subskills = [s for s in session.subskills if s.id != subskill_id]
    for s in session.subskills:
        s.prereqs = [pid for pid in s.prereqs if pid != subskill_id]
        s.encompasses.pop(subskill_id, None)
    if session.current_focus == subskill_id:
        session.current_focus = select_default_focus(session)
    for assessment in [session.final_assessment, *session.branch_assessments.values()]:
        if subskill_id in assessment.passed_subskills:
            assessment.passed_subskills.remove(subskill_id)
    return target


def add_prereq(session: Session, subskill_id: str, prereq_id: str) -> tuple[str, str]:
    """Wire prereq_id as an upstream prerequisite of subskill_id, rejecting cycles."""
    sub = session.get_subskill(subskill_id)
    session.get_subskill(prereq_id)
    if prereq_id == sub.id:
        raise ValueError(f"Subskill '{sub.id}' cannot be a prerequisite of itself.")
    if prereq_id in sub.prereqs:
        return sub.id, prereq_id

    sub.prereqs.append(prereq_id)
    try:
        validate_dag(session.subskills)
    except ValueError:
        sub.prereqs.remove(prereq_id)
        raise
    return sub.id, prereq_id


def remove_prereq(session: Session, subskill_id: str, prereq_id: str) -> tuple[str, str]:
    """Remove an upstream prerequisite edge from subskill_id."""
    sub = session.get_subskill(subskill_id)
    if prereq_id not in sub.prereqs:
        raise ValueError(f"'{prereq_id}' is not a prerequisite of '{sub.id}'.")
    sub.prereqs = [pid for pid in sub.prereqs if pid != prereq_id]
    return sub.id, prereq_id


def set_encompass(session: Session, subskill_id: str, target_id: str, weight: float) -> tuple[str, str, float]:
    """Set an explicit FIRe encompassing weight (0.0-1.0) from subskill_id -> target_id."""
    sub = session.get_subskill(subskill_id)
    session.get_subskill(target_id)
    if target_id == sub.id:
        raise ValueError(f"Subskill '{sub.id}' cannot encompass itself.")
    if not (0.0 <= weight <= 1.0):
        raise ValueError(f"Encompassing weight must be in [0.0, 1.0], got {weight}.")
    sub.encompasses[target_id] = round(float(weight), 3)
    return sub.id, target_id, sub.encompasses[target_id]


def remove_encompass(session: Session, subskill_id: str, target_id: str) -> tuple[str, str]:
    """Remove an explicit encompassing weight override (reverts to default if target is a prereq)."""
    sub = session.get_subskill(subskill_id)
    if target_id not in sub.encompasses:
        raise ValueError(f"No explicit encompassing weight for '{target_id}' on '{sub.id}'.")
    del sub.encompasses[target_id]
    return sub.id, target_id


def _apply_fire_credit(session: Session, source: Subskill, now_iso: str) -> list[str]:
    """Propagate discounted fractional implicit repetition credit downward through encompassings (FIRe)."""
    graph = SkillGraph(session)
    flows = graph.flows(source.id)
    if not flows:
        return []

    now_dt = _parse_iso(now_iso) or datetime.now(timezone.utc)
    refreshed: list[str] = []

    for tid, weight in flows.items():
        target = graph.by_id[tid]
        if target.level < 2:
            continue
        stage = min(target.review_stage, len(TURN_INTERVALS) - 1)
        last_t = target.last_reviewed_turn if target.last_reviewed_turn is not None else (target.last_checked_turn or 0)
        turns_since = max(0, session.turn - last_t)
        turn_threshold = max(1, TURN_INTERVALS[stage])

        last_dt = _parse_iso(target.last_reviewed_at or target.last_checked_at)
        days_since = (now_dt - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = max(1, DAY_INTERVALS[stage])

        # Early-repetition discount (Math Academy Way Ch. 29): full credit near/past due, discounted if just reviewed
        if days_since >= day_threshold or turns_since >= turn_threshold:
            discount = 1.0
        else:
            discount = max(0.15, min(1.0, turns_since / turn_threshold))

        delta = round(weight * discount, 4)
        target.implicit_review_credit = round(target.implicit_review_credit + delta, 4)
        if target.upward_penalty > 0.0:
            target.upward_penalty = round(max(0.0, target.upward_penalty - delta), 4)

        if target.implicit_review_credit >= 1.0:
            target.last_reviewed_turn = session.turn
            target.last_reviewed_at = now_iso
            # Carry over modest remainder (never double-refresh from one pass) and preserve review_stage
            target.implicit_review_credit = round(min(0.5, target.implicit_review_credit - 1.0), 4)
            refreshed.append(target.id)

    if refreshed:
        return [f"FIRe: implicit review refreshed {', '.join(refreshed)} via '{source.id}'."]
    return []


def _apply_fire_penalty(session: Session, source: Subskill) -> list[str]:
    """Propagate upward FIRe penalty from a failed component skill to dependent skills that encompass it."""
    graph = SkillGraph(session)
    rev_flows = graph.flows(source.id, reverse=True)
    if not rev_flows:
        return []

    penalized: list[str] = []
    for dep_id, weight in rev_flows.items():
        dep = graph.by_id[dep_id]
        if dep.level < 2:
            continue
        dep.upward_penalty = round(min(2.0, dep.upward_penalty + weight), 4)
        dep.implicit_review_credit = round(max(0.0, dep.implicit_review_credit - weight), 4)
        penalized.append(f"{dep.id}(+{weight:.2f})")

    if penalized:
        return [f"FIRe: upward penalty propagated from '{source.id}' -> {', '.join(penalized)}."]
    return []


def add_facet(session: Session, subskill_id: str, facet_id: str, description: str) -> tuple[str, str]:
    """Add or update a competency facet on a subskill (judgment-based breadth checklist)."""
    sub = session.get_subskill(subskill_id)
    desc = description.strip()
    if not desc:
        raise ValueError("Facet description cannot be empty.")
    sub.facets[facet_id] = desc
    return facet_id, desc


def facet_coverage_summary(subskill: Subskill) -> tuple[list[str], list[str]]:
    """Return (covered_facet_ids, uncovered_facet_ids) in curriculum order."""
    if not subskill.facets:
        return [], []
    covered = [fid for fid in subskill.facets if fid in subskill.covered_facets]
    uncovered = [fid for fid in subskill.facets if fid not in subskill.covered_facets]
    return covered, uncovered


def record_explanation(
    session: Session,
    subskill_id: str,
    note: str = "",
    reason: str = "after_failures",
) -> dict[str, Any]:
    """Record a direct explanation ('just tell me' or after 2-3 failed attempts)."""
    sub = session.get_subskill(subskill_id)
    session.turn += 1
    sub.just_explained_turn = session.turn
    sub.consecutive_failures = 0
    if note:
        sub.notes.append(f"[turn {session.turn} explained ({reason})]: {note}")
    return {
        "turn": session.turn,
        "subskill_id": subskill_id,
        "reason": reason,
        "note": note,
        "guidance": (
            "Explanation logged. Keep it to a single underivable premise (never a multi-concept glossary), "
            "then ask a question that makes the learner derive or apply it from a fresh angle "
            "(counts as post_explanation, not unprompted recall)."
        ),
    }


def promote_subskill(session: Session, subskill_id: str, reason: str) -> dict[str, Any]:
    """Promote a subskill by +1 ONLY if the strict SKILL.md minimum floor is met AND tutor gives an explicit reason."""
    if session.phase == "diagnostic":
        raise ValueError("Cannot promote during diagnostic phase; use 'place' first.")
    if not reason or not reason.strip():
        raise ValueError(
            "Promotion requires a non-empty --reason explaining why the learner has genuinely earned "
            "this level across the subskill (no rubber-stamping)."
        )
    sub = session.get_subskill(subskill_id)
    if sub.level >= 5:
        raise ValueError(f"Subskill '{sub.id}' is already at maximum level 5/5.")

    missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
    if missing:
        raise ValueError(
            f"Cannot promote '{sub.id}' from {sub.level} -> {sub.level + 1}: "
            f"minimum floor not met ({'; '.join(missing)})."
        )

    graph = SkillGraph(session)
    previously_locked = [
        s for s in session.active_subskills()
        if s.level < session.target_level and graph.unmet_prereqs(s)
    ]

    old_level = sub.level
    sub.level += 1
    sub.evidence_since_level = []
    sub.review_stage = max(sub.review_stage, 1 if sub.level >= 3 else 0)
    note_txt = reason.strip()
    sub.notes.append(f"[turn {session.turn} promoted {old_level}->{sub.level}]: {note_txt}")

    newly_unlocked = [s.id for s in previously_locked if not graph.unmet_prereqs(s)]
    session.last_promotion = {
        "id": sub.id,
        "from": old_level,
        "to": sub.level,
        "turn": session.turn,
        "unlocked": newly_unlocked,
        "at": utc_now_iso(),
    }

    guidance = [
        f"LEVEL UP: '{sub.id}' promoted {old_level} -> {sub.level} "
        f"({LEVEL_LABELS[sub.level]}). Render updated interactive skill graph!"
    ]
    if sub.id == session.current_focus and sub.level >= session.target_level:
        next_focus = select_default_focus(session)
        session.current_focus = next_focus
        if next_focus is None:
            guidance.append(
                f"ALL ACTIVE SUBSKILLS REACHED TARGET ({session.target_level}/5)! "
                "Run 'final-start' to launch the final mixed assessment."
            )
        else:
            guidance.append(f"Auto-advanced focus to '{next_focus}'.")
    elif newly_unlocked and sub.level < session.target_level:
        guidance.append(
            f"LAYERING UNLOCKED: '{sub.id}' reached {sub.level}/5 and unlocked frontier node(s): "
            f"{', '.join(newly_unlocked)}. You may keep pushing '{sub.id}' to {session.target_level}/5 "
            f"or layer forward via './tutor focus {session.slug} {newly_unlocked[0]}' while FIRe/reviews harden '{sub.id}'."
        )

    return {
        "subskill_id": sub.id,
        "old_level": old_level,
        "new_level": sub.level,
        "newly_unlocked": newly_unlocked,
        "reason": note_txt,
        "guidance": guidance,
    }


def record_check(
    session: Session,
    subskill_id: str,
    outcome: str,
    kind: str = "apply",
    recall: str = "unprompted",
    is_review: bool = False,
    devil_advocate: str = "not_tested",
    confidence: Optional[float] = None,
    flaw: Optional[str] = None,
    facet: Optional[str] = None,
    note: str = "",
) -> CheckResult:
    """Log an evaluated user response and strictly enforce SKILL.md floor & anti-inflation guards."""
    if session.phase == "diagnostic":
        raise ValueError(
            "Session is still in 'diagnostic' phase. Log diagnostic probes with "
            "'diagnostic-q' and finish placement with 'place' before teaching checks."
        )
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"Invalid outcome '{outcome}'. Must be one of {VALID_OUTCOMES}.")
    if kind not in VALID_KINDS:
        raise ValueError(f"Invalid kind '{kind}'. Must be one of {VALID_KINDS}.")
    if recall not in VALID_RECALL_MODES:
        raise ValueError(f"Invalid recall '{recall}'. Must be one of {VALID_RECALL_MODES}.")
    if recall == "scaffold" and (session.phase == "final_assessment" or is_review):
        raise ValueError(
            "recall='scaffold' is only for teaching-phase discovery stepping stones "
            "(not spaced reviews or final assessment)."
        )
    if devil_advocate not in VALID_DEVIL_ADVOCATE:
        raise ValueError(
            f"Invalid devil_advocate '{devil_advocate}'. Must be one of {VALID_DEVIL_ADVOCATE}."
        )
    if confidence is not None and not (0.0 <= confidence <= 1.0):
        raise ValueError(f"Confidence must be in [0.0, 1.0], got {confidence}.")
    if flaw is not None and flaw not in VALID_OPEN_FLAWS:
        raise ValueError(f"Invalid flaw '{flaw}'. Must be one of {VALID_OPEN_FLAWS}.")

    # Teaching can revisit a prerequisite in another branch. Final grades and
    # review lapses must belong to the branch whose status they can change.
    if session.phase == "final_assessment" or is_review:
        sub = _active_skill(session, subskill_id)
    else:
        sub = session.get_subskill(subskill_id)
    if facet is not None and sub.facets and facet not in sub.facets:
        raise ValueError(f"Unknown facet '{facet}' for '{sub.id}'. Available: {list(sub.facets.keys())}")

    session.turn += 1
    now = utc_now_iso()
    old_level = sub.level
    guidance: list[str] = []
    auto_adjusted_recall = False
    phase_changed = False

    # Guardrail 1 (anti-parroting): cannot claim unprompted recall right after an explanation
    effective_recall = recall
    if (
        effective_recall == "unprompted"
        and sub.just_explained_turn is not None
        and (session.turn - sub.just_explained_turn) <= 2
    ):
        effective_recall = "post_explanation"
        auto_adjusted_recall = True
        guidance.append(
            "GUARDRAIL: Recall downgraded from 'unprompted' to 'post_explanation' because "
            f"'{sub.id}' was explained on turn {sub.just_explained_turn} (current turn {session.turn}). "
            "Test again after intervening turns for unprompted recall."
        )
    # Guardrail 2 (retry-after-nudge): a retry right after a partial/fail on this subskill is prompted, not unprompted
    elif (
        effective_recall == "unprompted"
        and outcome == "pass"
        and not is_review
        and sub.consecutive_failures > 0
    ):
        effective_recall = "prompted"
        auto_adjusted_recall = True
        guidance.append(
            "GUARDRAIL: Recall downgraded from 'unprompted' to 'prompted' because this pass immediately "
            f"followed a miss/partial nudge on '{sub.id}' (consecutive_failures={sub.consecutive_failures}). "
            "A clean first-try pass on a fresh problem is required for 'unprompted'."
        )

    if is_review:
        session.last_stealth_review_turn = session.turn

    if devil_advocate == "held":
        sub.devil_advocate_held += 1
    elif devil_advocate == "caved":
        sub.devil_advocate_caved += 1

    # Update tallies (scaffold discovery steps don't skew mastery error rates or floor)
    if effective_recall != "scaffold":
        if outcome == "pass":
            sub.total_passes += 1
        elif outcome == "partial":
            sub.total_partials += 1
        else:
            sub.total_fails += 1

    sub.last_checked_turn = session.turn
    sub.last_checked_at = now
    if note:
        sub.notes.append(f"[turn {session.turn} {outcome}/{kind}]: {note}")

    # Update cumulative facet coverage (only on clean unprompted passes; review lapse clears that facet)
    if facet is not None:
        if outcome == "pass" and devil_advocate != "caved" and effective_recall == "unprompted":
            if facet not in sub.covered_facets:
                sub.covered_facets.append(facet)
        elif is_review and outcome != "pass" and facet in sub.covered_facets:
            sub.covered_facets.remove(facet)

    def _eligibility_guidance(target_sub: Subskill, via_review: bool = False) -> list[str]:
        covered, uncovered = facet_coverage_summary(target_sub)
        next_lvl = target_sub.level + 1
        next_label = LEVEL_LABELS[next_lvl]
        prefix = "via spaced review " if via_review else ""
        ev_summary = ", ".join(
            f"t{e.get('turn')} {e.get('kind')}({e.get('recall')}"
            + (f", {e.get('facet')}" if e.get("facet") else "")
            + ")"
            for e in target_sub.evidence_since_level
        )
        lines_out = [
            f"PROMOTION ELIGIBLE {prefix}({target_sub.level} -> {next_lvl}, {next_label}) — DO NOT RUBBER-STAMP. "
            f"Minimum floor met ({len(target_sub.evidence_since_level)} checks since level {target_sub.level}: {ev_summary})."
        ]
        if target_sub.description:
            lines_out.append(f"Subskill scope: {target_sub.description}")
        if target_sub.facets:
            cov_str = ", ".join(covered) if covered else "(none)"
            unc_str = ", ".join(uncovered) if uncovered else "(none)"
            lines_out.append(
                f"Facet coverage ({len(covered)}/{len(target_sub.facets)} unprompted): "
                f"covered=[{cov_str}] | UNCOVERED=[{unc_str}]"
            )
        lines_out.append(
            f"PRE-PROMOTE AUDIT ({next_lvl}/5 = '{next_label}'): Across ALL checks on '{target_sub.id}' "
            f"(not just the last answer), does the learner's overall demonstrated competence genuinely match "
            f"'{next_label}'—without you filling in missing terms, glossing over 'I forget / not sure', or "
            f"rushing to advance the story? If yes, run: "
            f"./tutor promote {session.slug} {target_sub.id} --reason \"...\""
        )
        return lines_out

    # Phase-specific logic: final_assessment vs teaching
    if session.phase == "final_assessment":
        fa = session.final_assessment
        if outcome == "pass" and devil_advocate != "caved":
            sub.consecutive_failures = 0
            sub.last_reviewed_turn = session.turn
            sub.last_reviewed_at = now
            if kind == "integrative":
                fa.integrative_passed = True
            elif sub.id not in fa.passed_subskills:
                fa.passed_subskills.append(sub.id)

            # Check if final assessment is complete
            active = session.active_subskills()
            active_ids = {s.id for s in active}
            remaining = sorted(active_ids - set(fa.passed_subskills))
            finished = not remaining and fa.integrative_passed
            if finished and any(s.level < session.target_level for s in active):
                # --force permits an early attempt. It does not award missing levels.
                fa.active = False
                session.phase = "teaching"
                session.current_focus = select_default_focus(session)
                phase_changed = True
                guidance.append("Assessment passed below target. Return to teaching before the final assessment.")
            elif finished:
                fa.active = False
                session.phase = "completed"
                if session.active_branch and session.active_branch not in session.completed_branches:
                    session.completed_branches.append(session.active_branch)
                phase_changed = True
                incomplete_branches = [
                    b for b in session.branches if b not in session.completed_branches
                ]
                if incomplete_branches:
                    guidance.append(
                        f"BRANCH '{session.active_branch}' FINAL ASSESSMENT PASSED! "
                        f"Remaining branches: {', '.join(incomplete_branches)}. "
                        f"Run './tutor branch {session.slug} {incomplete_branches[0]}' when ready to continue."
                    )
                else:
                    guidance.append(
                        "FINAL ASSESSMENT PASSED! All subskills and integrative problem verified. "
                        "Show final skill map and weakest-areas summary."
                    )
            else:
                if remaining:
                    guidance.append(f"Final assessment remaining subskills: {', '.join(remaining)}")
                if not fa.integrative_passed:
                    guidance.append("Final assessment still needs 1 passing integrative problem.")
        else:
            # Failed final assessment -> drop level below target, back to teaching loop!
            if sub.id not in fa.failed_subskills:
                fa.failed_subskills.append(sub.id)
            sub.level = max(0, min(sub.level - 1, session.target_level - 1))
            sub.evidence_since_level = []
            sub.review_stage = 0
            sub.lapses += 1
            sub.consecutive_failures = 1
            session.last_promotion = None
            fa.active = False
            session.phase = "teaching"
            session.current_focus = sub.id
            phase_changed = True
            guidance.append(
                f"FINAL ASSESSMENT FAILED on '{sub.id}'. Level dropped {old_level} -> {sub.level}. "
                "Returning to teaching loop on this subskill."
            )
    else:
        # Teaching phase (or post-completion maintenance)
        if effective_recall == "scaffold":
            guidance.append(
                "SCAFFOLD step logged (discovery stepping stone — does not count toward the 2+ mastery floor "
                "or failure streaks). Keep building intuition one small step at a time, then test cold once the model clicks."
            )
        elif is_review:
            if outcome == "pass" and devil_advocate != "caved":
                sub.consecutive_failures = 0
                sub.last_reviewed_turn = session.turn
                sub.last_reviewed_at = now
                sub.review_stage = min(len(TURN_INTERVALS) - 1, sub.review_stage + 1)
                guidance.append(
                    f"Spaced review PASSED on '{sub.id}'. Next interval expanded to "
                    f"{TURN_INTERVALS[sub.review_stage]} turns / {DAY_INTERVALS[sub.review_stage]}d."
                )
                # Passing a spaced review also counts as strong unprompted recall evidence
                if sub.level < 5:
                    sub.evidence_since_level.append(
                        {
                            "turn": session.turn,
                            "kind": kind,
                            "recall": effective_recall,
                            "devil_advocate": devil_advocate,
                            "facet": facet,
                            "is_review": True,
                        }
                    )
            else:
                # Failed or partial spaced review -> lower level and revisit!
                sub.level = max(0, sub.level - 1)
                sub.evidence_since_level = []
                sub.review_stage = 0
                sub.lapses += 1
                sub.consecutive_failures += 1
                session.last_promotion = None
                sub.last_reviewed_turn = session.turn
                sub.last_reviewed_at = now
                session.current_focus = sub.id
                if session.phase == "completed" and sub.level < session.target_level:
                    session.phase = "teaching"
                    phase_changed = True
                    if session.active_branch in session.completed_branches:
                        session.completed_branches.remove(session.active_branch)
                guidance.append(
                    f"SPACED REVIEW LAPSE on '{sub.id}' ({outcome}). "
                    f"Level lowered {old_level} -> {sub.level} and focus switched to '{sub.id}' to revisit."
                )
        else:
            if outcome == "pass":
                if devil_advocate == "caved":
                    sub.consecutive_failures += 1
                    guidance.append(
                        "User got the right answer initially but CAVED under devil's advocate. "
                        "Does NOT count toward promotion — probe why they doubted it and re-test later."
                    )
                else:
                    sub.consecutive_failures = 0
                    sub.last_reviewed_turn = session.turn
                    sub.last_reviewed_at = now
                    sub.evidence_since_level.append(
                        {
                            "turn": session.turn,
                            "kind": kind,
                            "recall": effective_recall,
                            "devil_advocate": devil_advocate,
                            "facet": facet,
                            "is_review": False,
                        }
                    )
                    if sub.level < 5:
                        missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
                        if not missing:
                            guidance.extend(_eligibility_guidance(sub, via_review=False))
            elif outcome == "partial":
                sub.consecutive_failures += 1
                guidance.append(
                    "PARTIAL answer is NOT a pass (SKILL.md). Probe specifically for the missing "
                    "piece without attributing unexpressed insight."
                )
                if sub.consecutive_failures >= 2:
                    guidance.append(
                        f"Consecutive non-passes: {sub.consecutive_failures}. "
                        "If stuck after 2-3 attempts, brief explanation is now permitted via 'explain', "
                        "followed immediately by re-testing from a different angle."
                    )
            else:  # fail
                sub.consecutive_failures += 1
                if sub.consecutive_failures < 2:
                    guidance.append(
                        "WRONG answer (attempt 1). Do NOT give the answer — ask a narrower question "
                        "that exposes the contradiction in their reasoning."
                    )
                else:
                    guidance.append(
                        f"WRONG answer (attempt {sub.consecutive_failures}). "
                        "After 2-3 failed attempts you may give a brief explanation (log with 'explain'), "
                        "then immediately re-test the same idea from a different angle."
                    )

    # Also check promotion eligibility after a passing review in teaching phase if level < 5
    if (
        session.phase != "final_assessment"
        and is_review
        and outcome == "pass"
        and devil_advocate != "caved"
        and sub.level < 5
    ):
        missing_rev = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
        if not missing_rev:
            guidance.extend(_eligibility_guidance(sub, via_review=True))

    # Bidirectional FIRe propagation (Math Academy Way Ch. 29):
    # - Unprompted non-caved pass -> clear own upward_penalty & trickle discounted credit downward
    # - Fail (or spaced-review lapse), excluding scaffold -> propagate upward penalty to dependents
    if effective_recall != "scaffold":
        if outcome == "pass" and devil_advocate != "caved" and effective_recall == "unprompted":
            sub.upward_penalty = 0.0
            guidance.extend(_apply_fire_credit(session, sub, now_iso=now))
        elif outcome == "fail" or (is_review and outcome != "pass"):
            guidance.extend(_apply_fire_penalty(session, sub))

    if session.mode == "open" and effective_recall != "scaffold" and outcome in ("fail", "partial") and flaw is None:
        guidance.append(
            "ANTI-ORTHODOXY GUARD: In 'open' mode, tag non-passes with --flaw "
            f"({'|'.join(VALID_OPEN_FLAWS)}) — never fail a take merely for disagreeing with consensus."
        )

    if confidence is not None and confidence >= 0.8 and outcome != "pass":
        guidance.append(
            f"CALIBRATION ALERT: High-confidence miss ({int(confidence * 100)}% confident, outcome={outcome}). "
            "Great moment to log the underlying misconception."
        )

    check = CheckRecord(
        id=f"chk-{len(session.checks) + 1:04d}",
        turn=session.turn,
        timestamp=now,
        subskill_id=sub.id,
        phase=session.phase,
        outcome=outcome,
        kind=kind,
        recall=effective_recall,
        is_review=is_review,
        devil_advocate=devil_advocate,
        confidence=confidence,
        flaw=flaw,
        facet=facet,
        note=note,
        level_before=old_level,
        level_after=sub.level,
        auto_adjusted_recall=auto_adjusted_recall,
    )
    session.checks.append(check)

    return CheckResult(
        check=check,
        level_changed=(sub.level != old_level),
        old_level=old_level,
        new_level=sub.level,
        guidance=guidance,
        missing_for_next_level=missing_promotion_requirements(sub, session.target_level, mode=session.mode),
        phase_changed=phase_changed,
        new_phase=session.phase,
    )


def _topic_learning_speed(sub: Subskill) -> float:
    """Estimate per-topic learning speed from observed accuracy (Math Academy preventative remediation).

    Struggled topics get slower speed (< 1.0 -> shorter intervals, more frequent review);
    cleanly aced topics get slightly faster speed (> 1.0 -> wider intervals).
    """
    total = sub.total_passes + sub.total_partials + sub.total_fails
    if total < 2:
        return 1.0
    acc = (sub.total_passes + 0.5 * sub.total_partials) / total
    if acc < 0.55:
        return 0.65
    if acc < 0.75:
        return 0.85
    if acc >= 0.95 and sub.lapses == 0 and total >= 3:
        return 1.2
    return 1.0


def due_reviews(session: Session, now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """Return earlier subskills due for unannounced spaced review, ordered by knockout compression & urgency."""
    now = now or datetime.now(timezone.utc)
    due: list[dict[str, Any]] = []

    for sub in session.active_subskills():
        if sub.id == session.current_focus:
            continue
        if sub.level < 2:
            continue

        ever_taught = (sub.total_passes + sub.total_partials + sub.total_fails) > 0
        # Don't interrupt early focus with reviews of untaught diagnostic-placed L2 subskills
        if not ever_taught and sub.level < 3:
            continue

        stage = min(sub.review_stage, len(TURN_INTERVALS) - 1)
        last_turn = sub.last_reviewed_turn if sub.last_reviewed_turn is not None else (sub.last_checked_turn or 0)
        turns_since = max(0, session.turn - last_turn)
        speed = _topic_learning_speed(sub)
        turn_threshold = TURN_INTERVALS[stage]
        if not ever_taught:
            turn_threshold = max(turn_threshold, 10)
        if sub.lapses > 0:
            turn_threshold = min(turn_threshold, 6)
        if speed != 1.0:
            turn_threshold = max(3, round(turn_threshold * speed))
        if sub.upward_penalty > 0.0:
            turn_threshold = max(3, round(turn_threshold / (1.0 + 0.5 * sub.upward_penalty)))

        last_dt = _parse_iso(sub.last_reviewed_at or sub.last_checked_at)
        days_since = (now - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = max(0.5, round(DAY_INTERVALS[stage] * speed, 2))

        is_turn_due = turns_since >= turn_threshold
        is_day_due = days_since >= day_threshold
        if is_turn_due or is_day_due:
            urgency = (
                (days_since / max(day_threshold, 0.5)) * 2.0
                + (turns_since / max(turn_threshold, 1))
                + sub.lapses * 0.75
                + sub.upward_penalty * 1.25
            )
            due.append(
                {
                    "subskill_id": sub.id,
                    "name": sub.name,
                    "level": sub.level,
                    "turns_since": turns_since,
                    "turn_threshold": turn_threshold,
                    "days_since": round(days_since, 2),
                    "day_threshold": day_threshold,
                    "lapses": sub.lapses,
                    "learning_speed": speed,
                    "upward_penalty": round(sub.upward_penalty, 2),
                    "urgency": round(urgency, 2),
                }
            )

    # Spaced Repetition Compression (Math Academy Way Ch. 29):
    # Prefer overdue reviews whose encompassing flow knocks out other overdue ancestors.
    if not due:
        return []
    graph = SkillGraph(session)
    due_ids = {item["subskill_id"] for item in due}
    for item in due:
        flows = graph.flows(item["subskill_id"])
        knockouts = [tid for tid, w in flows.items() if tid in due_ids and w >= 0.25]
        ko_credit = sum(flows[tid] for tid in knockouts)
        item["knockout_targets"] = knockouts
        item["knockout_score"] = round(item["urgency"] + ko_credit * 1.5, 2)

    due.sort(key=lambda item: (item["knockout_score"], item["urgency"]), reverse=True)
    return due


def start_final_assessment(session: Session, force: bool = False) -> FinalAssessmentState:
    if session.phase == "final_assessment" and session.final_assessment.active:
        return session.final_assessment
    if session.phase != "teaching":
        raise ValueError("Start a final assessment from the teaching phase.")
    active = session.active_subskills()
    if not active:
        raise ValueError("A final assessment requires at least one active subskill.")
    below = [s for s in active if s.level < session.target_level]
    if below and not force:
        details = ", ".join(f"{s.id}={s.level}/{session.target_level}" for s in below)
        raise ValueError(
            f"Cannot start final assessment yet — subskills below target ({session.target_level}/5): {details}."
        )
    prev_attempts = session.final_assessment.attempt_number
    session.final_assessment = FinalAssessmentState(
        active=True,
        started_at=utc_now_iso(),
        attempt_number=prev_attempts + 1,
        passed_subskills=[],
        integrative_passed=False,
        failed_subskills=[],
    )
    session.phase = "final_assessment"
    return session.final_assessment


def add_misconception(session: Session, subskill_id: str, description: str) -> Misconception:
    session.get_subskill(subskill_id)
    mid = f"mc-{len(session.misconceptions) + 1:03d}"
    mc = Misconception(
        id=mid,
        subskill_id=subskill_id,
        description=description.strip(),
        detected_at=utc_now_iso(),
        detected_turn=session.turn,
    )
    session.misconceptions.append(mc)
    return mc


def resolve_misconception(session: Session, misconception_id: str, note: str = "") -> Misconception:
    for mc in session.misconceptions:
        if mc.id == misconception_id:
            mc.status = "resolved"
            mc.resolved_at = utc_now_iso()
            mc.resolved_turn = session.turn
            mc.resolution_note = note.strip()
            return mc
    raise KeyError(f"Unknown misconception '{misconception_id}'.")


def add_thesis(
    session: Session,
    subskill_id: str,
    claim: str,
    confidence: Optional[float] = None,
    crux: str = "",
) -> Thesis:
    """Record a learner's substantive take/thesis in open-ended domains."""
    session.get_subskill(subskill_id)
    if confidence is not None and not (0.0 <= confidence <= 1.0):
        raise ValueError(f"Confidence must be in [0.0, 1.0], got {confidence}.")
    now = utc_now_iso()
    tid = f"th-{len(session.theses) + 1:03d}"
    th = Thesis(
        id=tid,
        subskill_id=subskill_id,
        claim=claim.strip(),
        created_at=now,
        created_turn=session.turn,
        updated_at=now,
        confidence=confidence,
        crux=crux.strip(),
        status="active",
        history=[],
    )
    session.theses.append(th)
    return th


def update_thesis(
    session: Session,
    thesis_id: str,
    claim: Optional[str] = None,
    confidence: Optional[float] = None,
    crux: Optional[str] = None,
    status: Optional[str] = None,
    note: str = "",
) -> Thesis:
    """Update a learner's thesis/confidence/crux when evidence causes a revision."""
    if confidence is not None and not (0.0 <= confidence <= 1.0):
        raise ValueError(f"Confidence must be in [0.0, 1.0], got {confidence}.")
    if status is not None and status not in VALID_THESIS_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Must be one of {VALID_THESIS_STATUSES}.")
    for th in session.theses:
        if th.id == thesis_id:
            now = utc_now_iso()
            th.history.append(
                {
                    "turn": session.turn,
                    "timestamp": now,
                    "prev_claim": th.claim,
                    "prev_confidence": th.confidence,
                    "prev_crux": th.crux,
                    "prev_status": th.status,
                    "note": note.strip(),
                }
            )
            if claim is not None:
                th.claim = claim.strip()
            if confidence is not None:
                th.confidence = confidence
            if crux is not None:
                th.crux = crux.strip()
            if status is not None:
                th.status = status
            th.updated_at = now
            return th
    raise KeyError(f"Unknown thesis '{thesis_id}'.")


def apply_user_requested_override(
    session: Session,
    action: str,
    requested_by_user: bool,
    reason: str,
    subskill_id: Optional[str] = None,
    new_level: Optional[int] = None,
    initiated_by: str = "user",
) -> dict[str, Any]:
    """Apply an explicit judgment-call rule override ONLY with user approval (user-requested or tutor-proposed + user-approved)."""
    if not requested_by_user:
        raise ValueError(
            "Override refused: judgment-call overrides require explicit user approval "
            "(pass --approved-by-user or --requested-by-user after the user requests or approves it)."
        )
    if initiated_by not in ("user", "tutor_proposed"):
        raise ValueError("initiated_by must be 'user' or 'tutor_proposed'.")
    if not reason or not reason.strip():
        raise ValueError("Override refused: a non-empty --reason explaining the judgment call is required.")

    now = utc_now_iso()
    session.turn += 1
    entry: dict[str, Any] = {
        "id": f"ovr-{len(session.overrides) + 1:03d}",
        "turn": session.turn,
        "timestamp": now,
        "action": action,
        "requested_by_user": True,
        "approved_by_user": True,
        "initiated_by": initiated_by,
        "reason": reason.strip(),
    }

    if action == "level":
        if not subskill_id or new_level is None:
            raise ValueError("Override 'level' requires subskill_id and new_level (0..5).")
        if not (0 <= new_level <= 5):
            raise ValueError(f"Level must be 0..5, got {new_level}.")
        sub = session.get_subskill(subskill_id)
        old_level = sub.level
        sub.level = new_level
        sub.evidence_since_level = []
        sub.consecutive_failures = 0
        sub.last_checked_turn = session.turn
        sub.last_checked_at = now
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now
        if session.phase == "diagnostic":
            if sub.diagnostic_level is None:
                sub.diagnostic_level = new_level
            session.phase = "teaching"
        if sub.id == session.current_focus and sub.level >= session.target_level:
            session.current_focus = select_default_focus(session)
        elif session.current_focus is None:
            session.current_focus = select_default_focus(session)
        sub.notes.append(f"[turn {session.turn} override {old_level}->{new_level}]: {reason.strip()}")
        entry.update({"subskill_id": sub.id, "old_level": old_level, "new_level": new_level})

    elif action == "skip_review":
        if not subskill_id:
            raise ValueError("Override 'skip_review' requires subskill_id.")
        sub = session.get_subskill(subskill_id)
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now
        session.last_stealth_review_turn = session.turn
        entry["subskill_id"] = sub.id

    elif action == "pass_final":
        session.final_assessment.active = False
        session.phase = "completed"
        if session.active_branch and session.active_branch not in session.completed_branches:
            session.completed_branches.append(session.active_branch)
        entry["new_phase"] = "completed"

    elif action == "rule":
        if subskill_id:
            session.get_subskill(subskill_id)
            entry["subskill_id"] = subskill_id

    else:
        raise ValueError(f"Unknown override action '{action}'.")

    session.overrides.append(entry)
    return entry


def calibration_stats(session: Session) -> dict[str, Any]:
    """Compute Jane Street-style epistemic calibration metrics from confidence-tagged checks."""
    samples = [c for c in session.checks if c.confidence is not None and c.recall != "scaffold"]
    if not samples:
        return {"count": 0}

    brier_sum = 0.0
    conf_sum = 0.0
    acc_sum = 0.0
    overconfident_misses = 0
    underconfident_hits = 0

    for c in samples:
        assert c.confidence is not None
        y = 1.0 if (c.outcome == "pass" and c.devil_advocate != "caved") else 0.0
        brier_sum += (c.confidence - y) ** 2
        conf_sum += c.confidence
        acc_sum += y
        if c.confidence >= 0.8 and y == 0.0:
            overconfident_misses += 1
        if c.confidence <= 0.4 and y == 1.0:
            underconfident_hits += 1

    n = len(samples)
    mean_conf = conf_sum / n
    accuracy = acc_sum / n
    return {
        "count": n,
        "brier_score": round(brier_sum / n, 4),
        "mean_confidence": round(mean_conf, 3),
        "accuracy": round(accuracy, 3),
        "calibration_bias": round(mean_conf - accuracy, 3),  # >0 overconfident, <0 underconfident
        "overconfident_misses": overconfident_misses,
        "underconfident_hits": underconfident_hits,
    }


def weakest_areas(session: Session) -> list[dict[str, Any]]:
    """Rank subskills from weakest/most-fragile to strongest for final summary."""
    rows: list[dict[str, Any]] = []
    for sub in session.active_subskills():
        total = sub.total_passes + sub.total_partials + sub.total_fails
        error_rate = ((sub.total_fails + 0.5 * sub.total_partials) / total) if total else 0.0
        open_mcs = [m for m in session.misconceptions if m.subskill_id == sub.id and m.status == "open"]
        all_mcs = [m for m in session.misconceptions if m.subskill_id == sub.id]
        fragility = (
            (5 - sub.level) * 2.0
            + sub.lapses * 2.5
            + error_rate * 3.0
            + len(open_mcs) * 2.0
            + sub.devil_advocate_caved * 1.5
        )
        rows.append(
            {
                "subskill_id": sub.id,
                "name": sub.name,
                "level": sub.level,
                "lapses": sub.lapses,
                "error_rate": round(error_rate, 2),
                "total_checks": total,
                "misconceptions_caught": len(all_mcs),
                "open_misconceptions": len(open_mcs),
                "devil_advocate_caved": sub.devil_advocate_caved,
                "fragility_score": round(fragility, 2),
            }
        )
    rows.sort(key=lambda r: r["fragility_score"], reverse=True)
    return rows


def discipline_pulse(session: Session) -> Optional[list[str]]:
    """Periodic anti-drift reminder injected on phase entry and every 3 turns/probes distilling SKILL.md."""
    if session.phase == "diagnostic":
        active_ids = {s.id for s in session.active_subskills()}
        done = sum(1 for d in session.diagnostic_log if d.get("subskill_id") in active_ids)
        if done == 0 or done % 3 == 0:
            return [
                "DIAGNOSTIC ONLY: Do not teach, hint, or explain anything until placement is done.",
                "ONE QUESTION: Ask one question at a time (don't bundle two separate tasks with 'and'); end immediately after '?'.",
                "STRICT GRADING: Vague or partial = 'partial', never 'pass'; never credit unexpressed insight.",
            ]
        return None
    if session.phase not in ("teaching", "final_assessment"):
        return None
    if len(session.checks) == 0 or (session.turn > 0 and session.turn % 3 == 0):
        return [
            "SOCRATIC METHOD: teach primarily by asking questions that force the user to reason, predict, and explain — not by lecturing.",
            "ONE QUESTION: Ask one question at a time (don't bundle two separate tasks with 'and'); end immediately after '?'.",
            "ON A MISS: Narrow with a sharper question instead of giving the answer; explain briefly only after 2-3 misses or for underivable material, then re-test fresh.",
            "STRICT GRADING: Vague or partial = 'partial', never 'pass'; never credit unexpressed insight.",
            "EARN LEVELS: Judge holistic competence, don't flatter, and occasionally play devil's advocate on right answers.",
        ]
    return None


def next_action(session: Session, now: Optional[datetime] = None) -> dict[str, Any]:
    """Compute the single highest-value next pedagogical move for the tutor."""
    now = now or datetime.now(timezone.utc)
    open_mcs = [m for m in session.misconceptions if m.status == "open"]

    if session.phase == "diagnostic":
        active_ids = {s.id for s in session.active_subskills()}
        done = sum(1 for d in session.diagnostic_log if d.get("subskill_id") in active_ids)
        ext_note = (
            f" External prereqs to keep on radar: {', '.join(session.external_prereqs)}."
            if session.external_prereqs
            else ""
        )
        diag_pick = suggest_diagnostic_node(session)
        pick_note = ""
        conflict_note = ""
        if diag_pick:
            pick_note = (
                f" Suggested node: '{diag_pick['subskill_id']}' ({diag_pick['name']}, "
                f"band: {diag_pick['suggested_band']} — {diag_pick['reason']})."
            )
            if diag_pick.get("conflicts"):
                conflict_note = f" Prereq-postreq conflict(s): {', '.join(diag_pick['conflicts'])}."
        if done < 3:
            bands = ["easy", "medium", "hard", "edge-case", "transfer"]
            next_band = diag_pick["suggested_band"] if diag_pick else bands[min(done, len(bands) - 1)]
            return {
                "action": "DIAGNOSTIC_QUESTION",
                "phase": "diagnostic",
                "diagnostic_count": done,
                "suggested_subskill_id": diag_pick["subskill_id"] if diag_pick else None,
                "diagnostic_graph": diag_pick,
                "external_prereqs": list(session.external_prereqs),
                "discipline_pulse": discipline_pulse(session),
                "recommendation": (
                    f"Ask diagnostic question #{done + 1} (difficulty: {next_band}) without teaching.{pick_note}"
                    f"{conflict_note} Stop immediately after the question.{ext_note}"
                ),
            }
        return {
            "action": "DIAGNOSTIC_OR_PLACE",
            "phase": "diagnostic",
            "diagnostic_count": done,
            "suggested_subskill_id": diag_pick["subskill_id"] if diag_pick else None,
            "diagnostic_graph": diag_pick,
            "external_prereqs": list(session.external_prereqs),
            "discipline_pulse": discipline_pulse(session),
            "recommendation": (
                f"{done} diagnostic questions logged. Either ask 1 more probe (up to 5 total){pick_note}"
                f"{conflict_note} or run 'place' to assign initial 0-5 levels and display the initial ASCII skill map.{ext_note}"
            ),
        }

    if session.phase == "completed":
        other_branches = [
            bid for bid in session.branches if bid not in session.completed_branches and bid != session.active_branch
        ]
        return {
            "action": "COMPLETED",
            "phase": "completed",
            "other_branches": other_branches,
            "completed_branches": list(session.completed_branches),
            "recommendation": (
                "Active scope mastered and final mixed assessment passed! "
                + (
                    f"Remaining branches: {', '.join(other_branches)}."
                    if other_branches
                    else "Run 'summary' for weakest areas and spaced-review plan."
                )
            ),
        }

    if session.phase == "final_assessment":
        fa = session.final_assessment
        active_ids = [s.id for s in session.active_subskills()]
        remaining = [sid for sid in active_ids if sid not in fa.passed_subskills]
        if remaining:
            return {
                "action": "FINAL_ASSESSMENT_QUESTION",
                "phase": "final_assessment",
                "subskill_id": remaining[0],
                "remaining_subskills": remaining,
                "integrative_passed": fa.integrative_passed,
                "recommendation": (
                    f"Ask a mixed-assessment question testing '{remaining[0]}' "
                    f"(remaining subskills: {len(remaining)}, integrative_passed={fa.integrative_passed})."
                ),
            }
        return {
            "action": "FINAL_INTEGRATIVE_PROBLEM",
            "phase": "final_assessment",
            "integrative_passed": fa.integrative_passed,
            "recommendation": (
                "All individual subskills passed! Pose ONE integrative problem combining 2+ subskills "
                "(log with --kind integrative)."
            ),
        }

    # Teaching phase: check if all active subskills reached target
    active = session.active_subskills()
    if active and all(s.level >= session.target_level for s in active):
        return {
            "action": "START_FINAL_ASSESSMENT",
            "phase": "teaching",
            "recommendation": (
                f"Every active subskill is at >= {session.target_level}/5! "
                "Run 'final-start' and begin the final mixed assessment."
            ),
        }

    # Check if an unannounced stealth review is due (periodic, not disruptive)
    reviews = due_reviews(session, now=now)
    turns_since_stealth = session.turn - session.last_stealth_review_turn
    if reviews and (turns_since_stealth >= 6 or reviews[0]["days_since"] >= 1.0):
        top = reviews[0]
        active_theses = [
            t for t in session.theses if t.subskill_id == top["subskill_id"] and t.status == "active"
        ]
        thesis_hint = ""
        if active_theses:
            th = active_theses[-1]
            conf_str = f" ({int(th.confidence * 100)}%)" if th.confidence is not None else ""
            thesis_hint = (
                f" Learner's prior thesis [{th.id}]{conf_str}: \"{th.claim}\". "
                "Test whether their model stays coherent on a fresh case or high-leverage counter-example."
            )
        ko_hint = ""
        if top.get("knockout_targets"):
            ko_hint = f" (knockout review — implicitly covers: {', '.join(top['knockout_targets'])})"
        return {
            "action": "STEALTH_REVIEW",
            "phase": "teaching",
            "mode": session.mode,
            "subskill_id": top["subskill_id"],
            "review_info": top,
            "active_theses": [t.to_dict() for t in active_theses],
            "discipline_pulse": discipline_pulse(session),
            "recommendation": (
                f"UNANNOUNCED SPACED REVIEW on '{top['subskill_id']}' ({top['name']}, currently {top['level']}/5; "
                f"last checked {top['turns_since']} turns / {top['days_since']}d ago){ko_hint}. "
                "Weave in ONE recall/application question WITHOUT warning the user it's a review. "
                f"Log with --review.{thesis_hint}"
            ),
        }

    # Otherwise teach current focus (pure read — never mutate session state here)
    focus_id = session.current_focus
    if not focus_id or session.get_subskill(focus_id).level >= session.target_level:
        focus_id = select_default_focus(session)
    assert focus_id is not None
    sub = session.get_subskill(focus_id)
    missing = missing_promotion_requirements(sub, session.target_level, mode=session.mode)
    covered_facets, uncovered_facets = facet_coverage_summary(sub)
    weak_prereqs = unmet_prereqs(session, sub)
    sub_open_mcs = [m for m in open_mcs if m.subskill_id == sub.id]
    sub_theses = [t for t in session.theses if t.subskill_id == sub.id and t.status == "active"]
    skep_tier, skep_guidance = skepticism_tier(sub.level, session.mode, session.difficulty)

    # Suggest question style based on level, missing evidence, difficulty, and devil's advocate pacing
    recent_sub_checks = [c for c in session.checks if c.subskill_id == sub.id][-3:]
    just_passed = bool(
        recent_sub_checks
        and recent_sub_checks[-1].outcome == "pass"
        and recent_sub_checks[-1].recall != "scaffold"
    )
    allow_devil = (
        not (session.mode == "open" and skep_tier == "none")
        and not (sub.level <= 1 and session.difficulty != "harder")
    )
    suggest_devil = (
        allow_devil
        and just_passed
        and recent_sub_checks[-1].devil_advocate == "not_tested"
        and (session.difficulty == "harder" or (session.turn % 3 == 0))
    )

    remediation_candidate: Optional[dict[str, Any]] = None
    if sub.consecutive_failures >= 2:
        remediation_candidate = weakest_ancestor_for_remediation(session, sub.id)
        if sub.level <= 1:
            move = (
                f"User has {sub.consecutive_failures} consecutive misses on '{sub.id}' ({sub.level}/5). "
                "Drop to a smaller stepping-stone question anchored to something they already know "
                "(log discovery steps with --recall scaffold), or state at most ONE underivable premise "
                "via 'explain' before asking them to derive what follows."
            )
        else:
            move = (
                f"User has {sub.consecutive_failures} consecutive misses on '{sub.id}'. "
                "You may give a concise explanation of the single missing piece (log via 'explain'), "
                "then ask a question that tests it from a different angle."
            )
        if remediation_candidate:
            move += (
                f" Targeted remediation check: consider 1 pinpoint probe on upstream prereq "
                f"'{remediation_candidate['subskill_id']}' ({remediation_candidate['level']}/5, "
                f"checked {remediation_candidate['turns_since_checked']}t ago) to verify it isn't the real blocker "
                "(only pull focus back if that check fails)."
            )
    elif sub.level == 4 and session.target_level == 5:
        move = (
            f"Target is 5/5 mastery on '{sub.id}'. Missing: {'; '.join(missing)}. "
            + (f"Level-5 criterion: {sub.level5_criteria}" if sub.level5_criteria else "")
        )
    elif sub_open_mcs:
        move = (
            f"Target open misconception [{sub_open_mcs[0].id}]: {sub_open_mcs[0].description}. "
            "Ask a concrete prediction or flaw-finding question that tests whether it's truly resolved."
        )
    else:
        if sub.level <= 1 and session.difficulty != "harder":
            style_hint = (
                "FOUNDATIONAL BUILD (L0-L1): Build one atomic idea via small stepping stones "
                "(--recall scaffold), then test cold."
            )
        elif session.mode == "open":
            style_hint = {
                "easier": "Ask a concrete chronological, actor-incentive, or cause-and-effect question.",
                "normal": "Probe causal mechanisms, competing explanations, or concrete cases (audit facts/mechanism/calibration, not orthodoxy).",
                "harder": "Probe rival schools, boundary conditions, source limits, or falsifying cruxes.",
            }[session.difficulty]
        else:
            style_hint = {
                "easier": "Use a concrete, small-scale example or prediction question.",
                "normal": "Prefer predict-outcome, explain-why, flaw-finding, or a runnable exercise.",
                "harder": "Use an edge-case, adversarial, transfer, or runnable code/math exercise.",
            }[session.difficulty]
        floor_txt = (
            ""
            if missing
            else (
                f" Floor met for level {min(5, sub.level + 1)} ({LEVEL_LABELS[min(5, sub.level + 1)]}) — "
                "probe untested facets or run 'promote' if earned."
            )
        )
        move = f"Focus on '{sub.id}' ({sub.name}, {sub.level}/{session.target_level}).{floor_txt} {style_hint}"

    if weak_prereqs:
        wp_str = ", ".join(f"{p.id} ({p.level}/5)" for p in weak_prereqs)
        move += f" Note: prerequisite(s) [{wp_str}] are still below 3/5 — watch for foundational gaps or offer to shore them up."

    if session.mode == "open":
        move += f" {skep_guidance}"

    if suggest_devil:
        if session.mode == "open":
            move += " Consider raising ONE high-leverage counter-example (comparative, not trivia) to test conviction."
        else:
            move += " Consider playing devil's advocate ('are you sure? what about X?') to test conviction."

    return {
        "action": "TEACH_FOCUS",
        "phase": "teaching",
        "mode": session.mode,
        "skepticism_tier": skep_tier,
        "subskill_id": sub.id,
        "level": sub.level,
        "target_level": session.target_level,
        "difficulty": session.difficulty,
        "missing_for_next_level": missing,
        "covered_facets": covered_facets,
        "uncovered_facets": uncovered_facets,
        "unmet_prereqs": [{"id": p.id, "name": p.name, "level": p.level} for p in weak_prereqs],
        "remediation_candidate": remediation_candidate,
        "open_misconceptions": [m.to_dict() for m in sub_open_mcs],
        "active_theses": [t.to_dict() for t in sub_theses],
        "suggest_devil_advocate": suggest_devil,
        "discipline_pulse": discipline_pulse(session),
        "recommendation": move,
    }
