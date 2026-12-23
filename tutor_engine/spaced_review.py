"""FIRe implicit repetition credit, upward failure penalties, learning speed, and due reviews."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from .graph import SkillGraph
from .models import DAY_INTERVALS, TURN_INTERVALS, Session, Subskill, next_day, parse_utc_iso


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


def is_cold(session: Session, sub: Subskill, now: datetime) -> bool:
    """True when the skill was last checked or explained on an earlier day, so an answer now tests memory."""
    touched = [parse_utc_iso(raw) for raw in (sub.last_checked_at, session.explained_at.get(sub.id))]
    return any(touched) and all(at is None or now >= next_day(at) for at in touched)


def review_day_threshold(sub: Subskill) -> float:
    """Days until this skill's next review: its interval scaled by learning speed."""
    stage = min(sub.review_stage, len(DAY_INTERVALS) - 1)
    return max(0.5, round(DAY_INTERVALS[stage] * topic_learning_speed(sub), 2))


def knockouts(graph: SkillGraph, sid: str, due_ids: set[str]) -> tuple[list[str], float]:
    """Other due skills that reviewing this one also refreshes, and their total credit."""
    flows = graph.flows(sid)
    targets = [tid for tid, w in flows.items() if tid in due_ids and w >= 0.25]
    return targets, sum(flows[tid] for tid in targets)


def frontier_compression_score(graph: SkillGraph, sub: Subskill, turn: int) -> float:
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
        stage = min(target.review_stage, len(TURN_INTERVALS) - 1)
        last_t = target.last_reviewed_turn if target.last_reviewed_turn is not None else (target.last_checked_turn or 0)
        turns_since = max(0, session.turn - last_t)
        turn_threshold = max(1, TURN_INTERVALS[stage])

        last_dt = parse_utc_iso(target.last_reviewed_at or target.last_checked_at)
        days_since = (now_dt - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = max(1, DAY_INTERVALS[stage])

        # Early-repetition discount (Math Academy Way Ch. 29): scale smoothly across turns or elapsed days.
        turn_ratio = turns_since / turn_threshold
        day_ratio = days_since / day_threshold
        progress = max(turn_ratio, day_ratio)
        discount = 1.0 if progress >= 1.0 else max(0.15, min(1.0, progress))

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
        speed = topic_learning_speed(sub)
        turn_threshold = TURN_INTERVALS[stage]
        if not ever_taught:
            turn_threshold = max(turn_threshold, 10)
        if sub.lapses > 0 and sub.review_stage <= 1:
            turn_threshold = min(turn_threshold, 6)
        if speed != 1.0:
            turn_threshold = max(3, round(turn_threshold * speed))
        if sub.upward_penalty > 0.0:
            turn_threshold = max(3, round(turn_threshold / (1.0 + 0.5 * sub.upward_penalty)))

        last_dt = parse_utc_iso(sub.last_reviewed_at or sub.last_checked_at)
        days_since = (now - last_dt).total_seconds() / 86400.0 if last_dt else 0.0
        day_threshold = review_day_threshold(sub)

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
        targets, ko_credit = knockouts(graph, item["subskill_id"], due_ids)
        item["knockout_targets"] = targets
        item["knockout_score"] = round(item["urgency"] + ko_credit * 1.5, 2)

    due.sort(key=lambda item: (item["knockout_score"], item["urgency"]), reverse=True)
    return due
