"""Curriculum, branch, prerequisite, facet, misconception, and thesis state mutations."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from .graph import SkillGraph, validate_dag
from .models import (
    INTEGRATIVE,
    VALID_THESIS_STATUSES,
    FinalAssessmentState,
    Misconception,
    Session,
    Subskill,
    Thesis,
    parse_utc_iso,
    utc_now_iso,
)
from .spaced_review import SITTING_GAP, is_cold, waits_until


def active_skill(session: Session, sid: str) -> Subskill:
    sub = session.get_subskill(sid)
    if session.active_branch and sub.branch != session.active_branch:
        raise ValueError(
            f"'{sid}' is outside the active branch '{session.active_branch}'. "
            f"Switch first: ./tutor branch {session.slug} {sub.branch}"
        )
    return sub


def unmet_prereqs(session: Session, subskill: Subskill, min_level: int = 3) -> list[Subskill]:
    """Return prerequisite subskills whose level is still below min(min_level, target_level)."""
    return SkillGraph(session).unmet_prereqs(subskill, min_level)


def only_waiting(session: Session, skills: list[Subskill], now: datetime) -> dict[str, datetime]:
    """When each skill below target can move on, if every one of them needs a later day. Otherwise empty."""
    below = [s for s in skills if s.level < session.target_level]
    waits = {s.id: at for s in below if (at := waits_until(session, s, now))}
    return waits if len(waits) == len(below) else {}


def select_default_focus(session: Session, now: Optional[datetime] = None) -> Optional[str]:
    """What to teach next: unlocked skills below 3, then ones to answer cold today, then the rest.

    Ties go to the skill that stops waiting soonest, then the lowest level, then the one most others depend on.
    """
    active = session.active_subskills()
    now = now or parse_utc_iso(utc_now_iso())
    graph = SkillGraph(session)
    active_ids = {s.id for s in active}

    def _key(sub: Subskill) -> tuple[int, datetime, int, int]:
        unmet = graph.unmet_prereqs(sub)
        waits = waits_until(session, sub, now)
        if any(p.id in active_ids for p in unmet) or waits:
            tier = 3
        elif sub.level < 3:
            tier = 2 if unmet else 0  # unmet here means a prerequisite in another branch
        else:
            tier = 1 if is_cold(session, sub, now) else 2
        return tier, waits or now, sub.level, -len(graph.descendants(sub.id))

    candidates = [s for s in active if s.level < session.target_level]
    return min(candidates, key=_key).id if candidates else None


def set_destination(session: Session, question: str) -> None:
    """Set the question the course ends on. It is fixed once the learner has answered it."""
    if not question.strip():
        raise ValueError("Pass the question the course ends on.")
    if question.strip() != session.destination.get("question"):
        if session.destination.get("first") or session.destination.get("last"):
            raise ValueError("The learner has already answered the destination question, so it cannot change.")
        session.destination = {"question": question.strip()}


def answer_destination(session: Session, answer: str) -> str:
    """Save the learner's words: the opening answer once, later ones as the latest."""
    if not session.destination.get("question"):
        raise ValueError(f"'{session.slug}' has no destination question yet.")
    if not answer.strip():
        raise ValueError("Pass what the learner said, in their words.")
    for slot in ("first", "last"):
        at = parse_utc_iso(session.destination.get(f"{slot}_at"))
        if session.destination.get(slot) == answer.strip() and at and parse_utc_iso(utc_now_iso()) - at < SITTING_GAP:
            raise ValueError(f"This answer is already saved. Run './tutor next {session.slug}' to go on.")
    slot = "last" if session.destination.get("first") or session.destination.get("last") else "first"
    session.destination[slot] = answer.strip()
    session.destination[f"{slot}_at"] = utc_now_iso()
    return slot


def other_branches(session: Session) -> list[str]:
    """Unfinished branches the learner could switch to. One with no skills yet has nothing to study."""
    with_skills = {s.branch for s in session.subskills}
    return [
        b for b in session.branches
        if b in with_skills and b not in session.completed_branches and b != session.active_branch
    ]


def closing_question(session: Session) -> str:
    """The destination question once every other branch is finished, else ""."""
    return "" if other_branches(session) else session.destination.get("question", "")


def finish_final(session: Session) -> bool:
    """Close the final once everything in it is passed. A forced early one returns to teaching: it awards no levels."""
    fa, active = session.final_assessment, session.active_subskills()
    if not fa.integrative_passed or any(s.id not in fa.passed_subskills for s in active):
        return False
    fa.active = False
    if any(s.level < session.target_level for s in active):
        session.phase = "teaching"
        session.current_focus = select_default_focus(session)
    else:
        session.phase = "completed"
        if session.active_branch and session.active_branch not in session.completed_branches:
            session.completed_branches.append(session.active_branch)
    return True


def set_focus(session: Session, subskill_id: str) -> Subskill:
    """Set focus to a subskill in the active branch, reopening a finished scope if it is below target."""
    sub = active_skill(session, subskill_id)
    if session.phase == "completed" and sub.level < session.target_level:
        session.phase = "teaching"
        if session.active_branch in session.completed_branches:
            session.completed_branches.remove(session.active_branch)
    session.current_focus = sub.id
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
        finish_final(session)  # a skill removed while this branch was parked may have been the last one owed
    elif any(s.diagnostic_level is not None for s in active):
        session.phase = "teaching"
        session.current_focus = select_default_focus(session)
    else:
        session.phase = "diagnostic"


def flatten_branches(session: Session) -> list[str]:
    """Merge all branches into one flat course. Skills nobody has placed or checked yet stay unmarked."""
    branch_ids = list(session.branches.keys())
    for sub in session.subskills:
        if sub.branch and sub.branch not in branch_ids:
            branch_ids.append(sub.branch)
    if not branch_ids and session.active_branch is None:
        raise ValueError(f"Course '{session.slug}' has no branches to flatten.")
    if session.phase == "diagnostic":
        raise ValueError("Cannot flatten branches while mid-diagnostic. Complete placement with 'place' first.")

    all_assessments = [session.final_assessment, *session.branch_assessments.values()]
    if session.phase == "final_assessment" or any(fa.active for fa in all_assessments):
        raise ValueError("Cannot flatten branches during an active final assessment.")

    finished_branches = list(session.completed_branches)
    for bid, fa in session.branch_assessments.items():
        if fa.integrative_passed and bid not in finished_branches:
            finished_branches.append(bid)
    if session.phase == "completed" or session.final_assessment.integrative_passed or finished_branches:
        names = ", ".join(finished_branches or ([session.active_branch] if session.active_branch else []))
        detail = f" ({names})" if names else ""
        raise ValueError(f"Cannot flatten branches with finished branch assessment(s){detail}.")

    for sub in session.subskills:
        sub.branch = None

    max_attempts = max((fa.attempt_number for fa in all_assessments), default=0)
    if max_attempts > session.final_assessment.attempt_number:
        session.final_assessment.attempt_number = max_attempts

    session.branches = {}
    session.branch_short_names = {}
    session.active_branch = None
    session.completed_branches = []

    valid_ids = {s.id for s in session.subskills}
    if not session.current_focus or session.current_focus not in valid_ids:
        session.current_focus = select_default_focus(session)
    return branch_ids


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
    if not subskill_id.strip() or subskill_id == INTEGRATIVE:
        raise ValueError(f"Invalid subskill id: {subskill_id!r}")
    if not name.strip():
        raise ValueError("Subskill name cannot be empty.")
    if isinstance(level, bool) or not (0 <= level <= 5):
        raise ValueError(f"Level must be 0..5, got {level}.")
    if position not in ("start", "end"):
        raise ValueError(f"Position must be 'start' or 'end', got {position!r}.")
    if any(s.id == subskill_id for s in session.subskills):
        raise ValueError(f"Subskill '{subskill_id}' already exists.")
    used = {r.subskill_id for r in (*session.checks, *session.misconceptions, *session.theses)}
    used |= {d.get("subskill_id") for d in (*session.diagnostic_log, *session.overrides)}
    if subskill_id in used | set(session.review_skips) | set(session.explained_at):
        raise ValueError(f"'{subskill_id}' belonged to a skill you removed, and its answers are still saved. Pick a new id.")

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

    if level < session.target_level and sub.branch in session.completed_branches:
        session.completed_branches.remove(sub.branch)
    if session.phase == "completed" and level < session.target_level and sub.branch == session.active_branch:
        session.phase = "teaching"
        session.current_focus = sub.id
    elif session.phase == "teaching":
        focus = next((s for s in session.subskills if s.id == session.current_focus), None)
        if focus is None or waits_until(session, focus, parse_utc_iso(now)):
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
        assessment.passed_at.pop(subskill_id, None)
        if assessment.follow_up == subskill_id:
            assessment.follow_up = ""
    if session.phase == "final_assessment":
        finish_final(session)
    session.review_skips.pop(subskill_id, None)
    session.explained_at.pop(subskill_id, None)
    if session.last_promotion:
        if session.last_promotion.get("id") == subskill_id:
            session.last_promotion = None
        elif subskill_id in session.last_promotion.get("unlocked", []):
            session.last_promotion["unlocked"] = [
                uid for uid in session.last_promotion["unlocked"] if uid != subskill_id
            ]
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


def add_misconception(session: Session, subskill_id: str, description: str) -> Misconception:
    session.get_subskill(subskill_id)
    if not description.strip():
        raise ValueError("Misconception description cannot be empty.")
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
    if not claim.strip():
        raise ValueError("Thesis claim cannot be empty.")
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
