"""FIRe implicit repetition credit, upward failure penalties, learning speed, and due reviews."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .graph import SkillGraph
from .models import DAY_INTERVALS, CheckRecord, Session, Subskill, next_day, parse_utc_iso

SITTING_GAP = timedelta(hours=3)
INTERLEAVE_TURNS = 15


def topic_learning_speed(sub: Subskill) -> float:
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


def cold_at(session: Session, sub: Subskill) -> Optional[datetime]:
    """When an answer starts to test memory again, or None if the skill was never touched."""
    touched = [parse_utc_iso(raw) for raw in (sub.last_checked_at, session.explained_at.get(sub.id))]
    return max((next_day(at) for at in touched if at), default=None)


def is_cold(session: Session, sub: Subskill, now: datetime) -> bool:
    """True when the skill was last checked or explained on an earlier day, so an answer now tests memory."""
    at = cold_at(session, sub)
    return at is not None and now >= at


def rested_days(session: Session, sub: Subskill, now: datetime) -> float:
    """Days this skill was left alone before now, or 0 if it was checked or explained the same day."""
    touched = [parse_utc_iso(raw) for raw in (sub.last_checked_at, session.explained_at.get(sub.id))]
    last = max((at for at in touched if at), default=None)
    return (now - last).total_seconds() / 86400 if last and is_cold(session, sub, now) else 0.0


def has_cold_pass(sub: Subskill) -> bool:
    return any(e.get("cold") and e.get("devil_advocate") != "caved" for e in sub.evidence_since_level)


def review_follow_up(session: Session, now: datetime) -> str:
    """The skill still owed one narrower question after a half-right lesson review, else ""."""

    def half_right(check: CheckRecord, until: datetime) -> bool:
        missed = check.outcome == "partial" or (check.outcome == "pass" and check.devil_advocate == "caved")
        at = parse_utc_iso(check.timestamp)
        return check.is_review and not check.mixed and missed and at is not None and until - at < SITTING_GAP

    last = session.checks[-1] if session.checks else None
    if last is None or not half_right(last, now):
        return ""
    sub = next((s for s in session.active_subskills() if s.id == last.subskill_id), None)
    if sub is None:
        return ""
    reset_turn = max(
        [sub.just_explained_turn or 0]
        + [o.get("turn", 0) for o in session.overrides if o.get("action") == "level" and o.get("subskill_id") == sub.id]
    )
    if reset_turn > last.turn:
        return ""
    asked_at = parse_utc_iso(last.timestamp)
    asked_again = any(
        c.subskill_id == sub.id and c.turn > reset_turn and half_right(c, asked_at)
        for c in session.checks[-2:-1]
    )
    return "" if asked_again else sub.id


def awaiting_retest(sub: Subskill) -> bool:
    """True after an explanation until the learner has been tested on the skill again."""
    return (sub.just_explained_turn or 0) > (sub.last_checked_turn or 0)


def waits_until(session: Session, sub: Subskill, now: datetime) -> Optional[datetime]:
    """When a skill at 3 can move on, if only a later day will do. None if it can be taught now."""
    if sub.level != 3 or sub.consecutive_failures or awaiting_retest(sub):
        return None
    if session.embodied:
        reps = [
            at for e in sub.evidence_since_level
            if e.get("kind") == "exercise" and e.get("recall") == "unprompted"
            and e.get("devil_advocate") != "caved" and (at := parse_utc_iso(e.get("timestamp")))
        ]
        at = next_day(min(reps)) if reps else None
    else:
        at = None if has_cold_pass(sub) else cold_at(session, sub)
    return at if at and at > now else None


def review_day_threshold(sub: Subskill) -> float:
    """Days until the next review: the interval scaled by learning speed, sooner after component misses."""
    stage = min(sub.review_stage, len(DAY_INTERVALS) - 1)
    days = round(DAY_INTERVALS[stage] * topic_learning_speed(sub), 2)
    return max(0.5, days / (1.0 + 0.5 * sub.upward_penalty))


def knockouts(graph: SkillGraph, sid: str, due_ids: set[str]) -> tuple[list[str], float]:
    """Other due skills that reviewing this one also refreshes, and their total credit."""
    flows = graph.flows(sid)
    targets = [tid for tid, w in flows.items() if tid in due_ids and w >= 0.25]
    return targets, sum(flows[tid] for tid in targets)


def apply_fire_credit(session: Session, source: Subskill, now_iso: str) -> list[str]:
    """Propagate discounted fractional implicit repetition credit downward through encompassings (FIRe)."""
    graph = SkillGraph(session)
    flows = graph.flows(source.id)
    if not flows:
        return []

    now_dt = parse_utc_iso(now_iso) or datetime.now(timezone.utc)
    refreshed: list[str] = []

    for tid, weight in flows.items():
        target = graph.by_id[tid]
        if target.level < 2:
            continue
        last_dt = parse_utc_iso(target.last_reviewed_at or target.last_checked_at)
        days_since = (now_dt - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = DAY_INTERVALS[min(target.review_stage, len(DAY_INTERVALS) - 1)]

        # Early-repetition discount (Math Academy Way Ch. 29): scale smoothly across elapsed days.
        discount = max(0.15, min(1.0, days_since / day_threshold))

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


def apply_fire_penalty(session: Session, source: Subskill) -> list[str]:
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


def due_reviews(session: Session, now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """Earlier skills to weave into a lesson: those due by days, then passed ones left alone for many turns."""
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

        last_turn = max(sub.last_reviewed_turn or 0, sub.last_checked_turn or 0, sub.just_explained_turn or 0)
        turns_since = max(0, session.turn - last_turn)
        last_dt = parse_utc_iso(sub.last_reviewed_at or sub.last_checked_at)
        days_since = (now - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = review_day_threshold(sub)

        day_due = days_since >= day_threshold and is_cold(session, sub, now)
        if day_due or (sub.total_passes > 0 and turns_since >= INTERLEAVE_TURNS):
            urgency = days_since / day_threshold * 2.0 + sub.lapses * 0.75 + sub.upward_penalty * 1.25
            due.append(
                {
                    "subskill_id": sub.id,
                    "name": sub.name,
                    "level": sub.level,
                    "day_due": day_due,
                    "turns_since": turns_since,
                    "days_since": round(days_since, 2),
                    "day_threshold": round(day_threshold, 2),
                    "lapses": sub.lapses,
                    "learning_speed": topic_learning_speed(sub),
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
        targets, ko_credit = knockouts(graph, item["subskill_id"], due_ids)
        item["knockout_targets"] = targets
        item["knockout_score"] = round(item["urgency"] + ko_credit * 1.5, 2)

    due.sort(key=lambda item: (item["day_due"], item["knockout_score"], item["turns_since"]), reverse=True)
    return due
