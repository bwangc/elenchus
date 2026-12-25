"""Mixed review across every course.

The sitting is never stored. Where the learner is comes from the checks already
saved on courses, so running `./tutor review` always finds the right place.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import NamedTuple, Optional

from .advisor import OPEN_NOTE, VERDICT
from .assessment import apply_review_lapse, evidence_entry, missing_promotion_requirements, refuse_repeat
from .curriculum import facet_coverage_summary
from .graph import SkillGraph
from .models import (
    DAY_INTERVALS,
    FAR_FUTURE,
    VALID_KINDS,
    VALID_OPEN_FLAWS,
    VALID_OUTCOMES,
    CheckRecord,
    Session,
    Subskill,
    next_day,
    parse_utc_iso,
)
from .spaced_review import SITTING_GAP, apply_fire_credit, is_cold, knockouts, rested_days, review_day_threshold

BLOCK = 5
SKIP_FOR = timedelta(hours=12)
EPOCH = datetime.min.replace(tzinfo=timezone.utc)


class Entry(NamedTuple):
    session: Session
    check: CheckRecord

    @property
    def key(self) -> tuple[str, str]:
        return self.session.slug, self.check.subskill_id


class Pick(NamedTuple):
    session: Session
    sub: Subskill
    days: float


# Where we are

def _now(now: Optional[datetime]) -> datetime:
    return now or datetime.now(timezone.utc)


def sitting(sessions: list[Session], now: Optional[datetime] = None) -> list[Entry]:
    """Mixed checks from the sitting in progress, oldest first. Empty once 3 hours pass."""
    stamped = [
        (at, Entry(s, c))
        for s in sorted(sessions, key=lambda s: s.slug)
        for c in s.checks
        if c.mixed and (at := parse_utc_iso(c.timestamp))
    ]
    stamped.sort(key=lambda item: item[0])
    later, live = _now(now), []
    for at, entry in reversed(stamped):
        if later - at > SITTING_GAP:
            break
        live.append(entry)
        later = at
    return live[::-1]


def _with_followups(entries: list[Entry]) -> list[tuple[Entry, Optional[CheckRecord]]]:
    """Pair each cold question with the next check on the same skill, if there is one."""
    return [
        (e, next((later.check for later in entries[i + 1 :] if later.key == e.key), None))
        for i, e in enumerate(entries)
        if e.check.mixed == "cold"
    ]


def skipped_until(session: Session, subskill_id: str, now: datetime) -> Optional[tuple[str, datetime]]:
    """Return (skip key, expiry) for the longest skip still covering this skill."""
    live = [
        (key, until)
        for key in ("*", subskill_id)
        if (until := parse_utc_iso(session.review_skips.get(key))) and until > now
    ]
    return max(live, key=lambda item: item[1], default=None)


def _in_assessment(session: Session, sub: Subskill) -> bool:
    parked = session.branch_assessments.get(sub.branch or "")
    return session.phase == "final_assessment" or bool(parked and parked.active)


def _overtaken(session: Session, sub: Subskill, cold: CheckRecord) -> bool:
    """A later lesson check, final assessment, override or replaced skill makes a follow-up moot."""
    later = session.checks[next(i for i, c in enumerate(session.checks) if c is cold) + 1 :]
    here = not sub.branch or sub.branch == session.active_branch
    final = session.final_assessment if here else session.branch_assessments.get(sub.branch)
    settled = [final.started_at if final else None] + [
        o.get("timestamp")
        for o in session.overrides
        if (o.get("action") == "pass_final" and o.get("branch") == sub.branch)
        or (o.get("action") in ("level", "skip_review") and o.get("subskill_id") == sub.id)
    ]
    asked = (parse_utc_iso(cold.timestamp) or EPOCH).replace(microsecond=0)
    return (
        _in_assessment(session, sub)
        or any(c.subskill_id == sub.id and not c.mixed for c in later)
        or any((at := parse_utc_iso(raw)) and at >= asked for raw in settled)
        or not (sub.total_partials or sub.total_fails)
    )


def pending_repairs(sessions: list[Session], now: Optional[datetime] = None) -> list[Entry]:
    """Missed questions still waiting for their one follow-up, newest first."""
    now = _now(now)
    return [
        e
        for e, followup in reversed(_with_followups(sitting(sessions, now)))
        if e.check.outcome != "pass"
        and followup is None
        and e.session.review_active
        and any(
            s.id == e.check.subskill_id and not _overtaken(e.session, s, e.check) for s in e.session.subskills
        )
        and not skipped_until(e.session, e.check.subskill_id, now)
    ]


# What to ask next

def _last_seen(sub: Subskill) -> Optional[datetime]:
    return parse_utc_iso(sub.last_reviewed_at or sub.last_checked_at)


def _explained_until(session: Session, sub: Subskill) -> datetime:
    explained = parse_utc_iso(session.explained_at.get(sub.id))
    return next_day(explained) if explained else EPOCH


def due_at(session: Session, sub: Subskill) -> Optional[datetime]:
    """When to next pick this skill, or None if it does not belong in mixed review now."""
    due = _answerable_at(session, sub)
    return max(due, _explained_until(session, sub)) if due else None


def _answerable_at(session: Session, sub: Subskill) -> Optional[datetime]:
    """Like due_at, but ignores explanations so "just tell me" can still be saved as a miss."""
    seen = _last_seen(sub)
    if (
        not session.review_active
        or session.phase == "diagnostic"
        or _in_assessment(session, sub)
        or not (sub.total_passes > 0 or (sub.diagnostic_level or 0) >= 3)
        or (sub.level < 2 and not sub.lapses)
        or seen is None
    ):
        return None
    try:
        times = [seen + timedelta(days=review_day_threshold(sub))]
    except OverflowError:
        times = [FAR_FUTURE]
    if checked := parse_utc_iso(sub.last_checked_at):
        times.append(next_day(checked))
    times += [until for key in ("*", sub.id) if (until := parse_utc_iso(session.review_skips.get(key)))]
    return max(times)


def eligible(session: Session, now: Optional[datetime] = None) -> list[Subskill]:
    now = _now(now)
    return [s for s in session.subskills if (at := due_at(session, s)) and at <= now]


def next_due(sessions: list[Session]) -> Optional[tuple[datetime, str, str]]:
    return min(((at, s.slug, sub.id) for s in sessions for sub in s.subskills if (at := due_at(s, sub))), default=None)


def pick_next(sessions: list[Session], now: Optional[datetime] = None) -> Optional[Pick]:
    """Choose the next skill, mixing courses when more than one has something due."""
    now = _now(now)
    asked = [e.session.slug for e in sitting(sessions, now) if e.check.mixed == "cold"]
    block = asked[len(asked) // BLOCK * BLOCK :]
    ranked = []
    for session in sessions:
        subs = eligible(session, now)
        if not subs:
            continue
        graph, ids = SkillGraph(session), {s.id for s in subs}
        lesson = max((parse_utc_iso(c.timestamp) or EPOCH for c in session.checks if not c.mixed), default=EPOCH)
        for sub in subs:
            days = (now - _last_seen(sub)).total_seconds() / 86400
            _, credit = knockouts(graph, sub.id, ids)
            rank = (
                block.count(session.slug) >= 2,
                asked[-1:] == [session.slug],
                -min(3.0, days / review_day_threshold(sub)) - credit * 0.5,
                EPOCH - lesson,
                session.slug,
                sub.id,
            )
            ranked.append((rank, Pick(session, sub, days)))
    return min(ranked, key=lambda item: item[0])[1] if ranked else None


# Saving answers

def _fix_command(slug: str, sid: str) -> str:
    return f"./tutor review fix {slug} {sid} --outcome pass|fail --question '...' [--gap '...']"


def _refuse_ineligible(session: Session, sub: Subskill, outcome: str, now: datetime) -> None:
    name = f"{session.slug}/{sub.id}"
    due = _answerable_at(session, sub)
    if due and due <= now:
        if outcome == "pass" and now < _explained_until(session, sub):
            raise ValueError(
                f"'{name}' was just explained, so a pass is not a cold answer. "
                "Log the unaided answer instead, or run './tutor review' for another skill."
            )
        return
    checked = parse_utc_iso(sub.last_checked_at)
    if not session.review_active:
        raise ValueError(f"Reviews are off for '{session.slug}'. Run './tutor review on {session.slug}' first.")
    if skip := skipped_until(session, sub.id, now):
        target = session.slug if skip[0] == "*" else name
        raise ValueError(f"'{name}' is skipped for now. Run './tutor review skip {target} --undo' first.")
    if checked and now < next_day(checked):
        raise ValueError(f"'{name}' was already reviewed or checked recently; run './tutor review'.")
    raise ValueError(f"'{name}' is not due for mixed review; run './tutor review' for the next question.")


def _require_texts(outcome: str, question: str, gap: str) -> None:
    if not question.strip():
        raise ValueError("Pass --question with the question you asked.")
    if outcome != "pass" and not gap.strip():
        raise ValueError("Pass --gap saying what was missing or wrong in the answer.")


def _record(session: Session, sub: Subskill, now: datetime, before: int, **fields) -> CheckRecord:
    check = CheckRecord(
        id=f"chk-{len(session.checks) + 1:04d}",
        turn=session.turn,
        timestamp=now.isoformat(),  # microseconds keep quick answers in order across courses
        subskill_id=sub.id,
        phase=session.phase,
        level_before=before,
        level_after=sub.level,
        **fields,
    )
    session.checks.append(check)
    return check


def _lapse(session: Session, sub: Subskill, facet: Optional[str]) -> None:
    # Embodied levels rest on real practice, so a missed concept question never takes one away.
    apply_review_lapse(session, sub, facet, keep_level=session.embodied)


def log_cold(
    session: Session,
    subskill_id: str,
    outcome: str,
    question: str,
    gap: str = "",
    answer: str = "",
    kind: str = "apply",
    facet: Optional[str] = None,
    flaw: Optional[str] = None,
    now: Optional[datetime] = None,
    sessions: Optional[list[Session]] = None,
) -> CheckRecord:
    """Save a first answer. `sessions` is every course (including this one), to spot a waiting follow-up."""
    now = _now(now)
    sub = session.get_subskill(subskill_id)
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"Invalid outcome '{outcome}'. Must be one of {VALID_OUTCOMES}.")
    if kind not in VALID_KINDS or kind in ("exercise", "integrative"):
        raise ValueError(f"Kind '{kind}' does not fit mixed review. Ask one conceptual question, e.g. --kind apply.")
    if flaw is not None and flaw not in VALID_OPEN_FLAWS:
        raise ValueError(f"Invalid flaw '{flaw}'. Must be one of {VALID_OPEN_FLAWS}.")
    if facet is not None and sub.facets and facet not in sub.facets:
        raise ValueError(f"Unknown facet '{facet}' for '{sub.id}'. Available: {list(sub.facets)}")
    _require_texts(outcome, question, gap)
    if waiting := pending_repairs(sessions or [session], now):
        slug, sid = waiting[0].key
        raise ValueError(f"'{slug}/{sid}' still needs its follow-up. Run: {_fix_command(slug, sid)}")
    _refuse_ineligible(session, sub, outcome, now)

    before, now_iso, cold = sub.level, now.isoformat(), is_cold(session, sub, now)
    rested = rested_days(session, sub, now)
    if outcome == "pass":
        sub.total_passes += 1
        sub.consecutive_failures = 0
        sub.review_stage = min(len(DAY_INTERVALS) - 1, sub.review_stage + 1)
        sub.upward_penalty = 0.0
        if facet is not None and facet not in sub.covered_facets:
            sub.covered_facets.append(facet)
        if sub.level < 5:
            sub.evidence_since_level.append(
                evidence_entry(session.turn, now_iso, kind, facet=facet, is_review=True, cold=cold)
            )
        apply_fire_credit(session, sub, now_iso=now_iso)
    elif outcome == "partial":
        sub.total_partials += 1
        sub.review_stage = max(0, sub.review_stage - 1)
    else:
        sub.total_fails += 1
        _lapse(session, sub, facet)
    if outcome != "pass":
        sub.consecutive_failures += 1  # the next lesson answer is a retry, as after any miss
    sub.last_checked_turn = sub.last_reviewed_turn = session.turn
    sub.last_checked_at = sub.last_reviewed_at = now_iso
    return _record(
        session, sub, now, before, outcome=outcome, kind=kind, recall="unprompted", is_review=True,
        facet=facet, flaw=flaw, mixed="cold", question=question.strip(), note=gap.strip(),
        answer=answer.strip(), rested_days=rested,
    )


def log_repair(
    session: Session,
    subskill_id: str,
    outcome: str,
    question: str,
    gap: str = "",
    answer: str = "",
    now: Optional[datetime] = None,
    sessions: Optional[list[Session]] = None,
) -> CheckRecord:
    """Save the single follow-up to a miss. Only a failed follow-up to a partial changes the skill."""
    now = _now(now)
    sub = session.get_subskill(subskill_id)
    if outcome not in ("pass", "fail"):
        raise ValueError("A follow-up is either pass or fail.")
    _require_texts(outcome, question, gap)
    waiting = pending_repairs(sessions or [session], now)
    cold = next((e.check for e in waiting if e.key == (session.slug, sub.id)), None)
    if cold is None:
        raise ValueError(f"No follow-up is waiting on '{session.slug}/{sub.id}'; run './tutor review'.")
    refuse_repeat(session, [cold.to_dict()], question, answer, now)
    before = sub.level
    if cold.outcome == "partial" and outcome == "fail":
        _lapse(session, sub, cold.facet)
    sub.last_checked_at = now.isoformat()
    return _record(
        session, sub, now, before, outcome=outcome, kind=cold.kind, recall="post_explanation",
        facet=cold.facet, mixed="repair", question=question.strip(), note=gap.strip(),
        answer=answer.strip(), rested_days=0.0,
    )


def retention(sessions: list[Session]) -> dict[str, tuple[int, int]]:
    """How cold answers went by days since the skill was last touched: {bucket: (held, asked)}."""
    counts = {"1-6 days": [0, 0], "7-29 days": [0, 0], "30+ days": [0, 0]}
    for session in sessions:
        touched: dict[str, datetime] = {}
        for check in session.checks:
            at = parse_utc_iso(check.timestamp)
            if at is None:
                continue
            before = touched.get(check.subskill_id)
            touched[check.subskill_id] = at
            days = check.rested_days
            if days is None and before is not None and at >= next_day(before):  # saved before this was recorded
                days = (at - before).total_seconds() / 86400
            if not days or check.recall != "unprompted":
                continue
            bucket = counts["30+ days" if days >= 30 else "7-29 days" if days >= 7 else "1-6 days"]
            bucket[0] += check.outcome == "pass" and check.devil_advocate != "caved"
            bucket[1] += 1
    return {name: (held, asked) for name, (held, asked) in counts.items()}


def retention_line(sessions: list[Session]) -> str:
    """One plain sentence on what has lasted, or "" before anything was asked on a later day."""
    parts = [f"{held} of {asked} after {name}" for name, (held, asked) in retention(sessions).items() if asked]
    return f"Held from memory: {', '.join(parts)}." if parts else ""


def set_skip(session: Session, key: str, undo: bool = False, now: Optional[datetime] = None) -> None:
    """Skip "*" (the course) or one skill for 12 hours, dropping skips that have run out."""
    now = _now(now)
    if key != "*":
        session.get_subskill(key)
    session.review_skips = {
        k: v for k, v in session.review_skips.items() if k != key and (until := parse_utc_iso(v)) and until > now
    }
    if not undo:
        session.review_skips[key] = (now + SKIP_FOR).replace(microsecond=0).isoformat()


# Mentor views

def _local(at: datetime) -> str:
    try:
        at = at.astimezone()
    except (OverflowError, ValueError):  # local time falls outside years 1-9999
        pass
    return at.strftime("%Y-%m-%d %H:%M")


def _recap_lines(entries: list[Entry]) -> list[str]:
    lines, floors = ["RECAP:"], []
    for (session, cold), followup in _with_followups(entries):
        repair = followup if followup and followup.mixed == "repair" else None
        if cold.outcome == "pass":
            result = "held"
        elif repair and repair.outcome == "pass":
            result = "fixed after a hint"
        else:
            result = "still shaky"
        after = (repair or cold).level_after
        level = f", level {cold.level_before} -> {after}" if after != cold.level_before else ""
        lines.append(f"  - {session.slug} / {cold.subskill_id}: {result}{level}")
        sub = next((s for s in session.subskills if s.id == cold.subskill_id), None)
        if (
            sub and cold.outcome == "pass" and sub.level < 5
            and not missing_promotion_requirements(sub, mode=session.mode, embodied=session.embodied)
        ):
            floors.append(f'  - {session.slug} / {sub.id}: ./tutor promote {session.slug} {sub.id} --reason "..."')
    if floors:
        lines += ["PROMOTION FLOOR MET (promote only if earned across all checks):", *dict.fromkeys(floors)]
    return lines


def render_recap(sessions: list[Session], now: Optional[datetime] = None) -> str:
    entries = sitting(sessions, now)
    held = [line] if (line := retention_line(sessions)) else []
    return "\n".join(_recap_lines(entries) + held) if entries else "No mixed review in the last 3 hours. Run './tutor review'."


def _repair_lines(entry: Entry) -> list[str]:
    session, cold = entry
    move = (
        "Ask ONE narrower follow-up aimed at the gap."
        if cold.outcome == "partial"
        else "Give one nudge, a short explanation if needed, then ONE new case."
    )
    return [
        f"REPAIR: {session.topic}, {session.slug} / {cold.subskill_id} ({cold.outcome})",
        f"Question asked: {cold.question}",
        f"Gap: {cold.note}",
        VERDICT,
        move,
        f"Then run: {_fix_command(*entry.key)}",
        "--gap is required on a fail. There is no second follow-up.",
    ]


def _ask_lines(pick: Pick, number: int) -> list[str]:
    session, sub, days = pick
    emb = " | embodied" if session.embodied else ""
    lines = [
        f"ASK {number}/{BLOCK}: {session.topic}, {session.slug} / {sub.id}",
        f"{sub.name} | level {sub.level}/5 | {days:.1f} days since last review | mode {session.mode}{emb}",
    ]
    if sub.description:
        lines.append(f"Scope: {sub.description}")
    if sub.facets:
        covered, _ = facet_coverage_summary(sub)
        lines.append("Facets already covered:" if covered else "Facets:")
        lines += [f"  - {fid}: {sub.facets[fid]}" for fid in covered or sub.facets]
    checks = [c for c in session.checks if c.subskill_id == sub.id]
    asked = [c.question for c in checks if c.question] or [c.note for c in checks if not c.mixed and c.note]
    if asked:
        lines += ["Already used, do not repeat:", *(f"  - {text}" for text in asked[-2:])]
    open_mcs = [m for m in session.misconceptions if m.subskill_id == sub.id and m.status == "open"]
    if open_mcs:
        lines += ["Open misconceptions:", *(f"  - [{m.id}] {m.description}" for m in open_mcs)]
    theses = [t for t in session.theses if t.subskill_id == sub.id and t.status == "active"]
    if theses:
        lines.append(f"Latest thesis: [{theses[-1].id}] {theses[-1].claim}")
    if session.mode == "open":
        lines.append(OPEN_NOTE)
    optional = (" [--facet F]" if sub.facets else "") + (" [--flaw F]" if session.mode == "open" else "")
    return lines + [
        "Rules:",
        "  1. Give enough context to answer cold, weeks after the lesson.",
        "  2. Ask for a prediction, a cause or an application, not a definition.",
        "  3. Conceptual only: no instrument, workout or audio. If nothing conceptual is left, run:",
        f"     ./tutor review skip {session.slug}/{sub.id}",
        f"Then run: ./tutor review log {session.slug} {sub.id} --outcome pass|partial|fail "
        f"--question '...' --answer '<their words>' [--gap '...'] [--kind apply]{optional}",
        "--gap is required unless the answer passed.",
    ]


def render_review(sessions: list[Session], now: Optional[datetime] = None) -> str:
    """The one view a tutor needs: the waiting follow-up, the next question, or nothing due."""
    now = _now(now)
    if waiting := pending_repairs(sessions, now):
        return "\n".join(_repair_lines(waiting[0]))
    entries = sitting(sessions, now)
    asked = sum(e.check.mixed == "cold" for e in entries)
    pick = pick_next(sessions, now)
    lines = [f"First, on their last answer: {VERDICT}", ""] if entries else []
    if asked and asked % BLOCK == 0:
        lines += [f"CHECKPOINT: {asked} questions done.", *_recap_lines(entries)]
        if pick:
            lines += ["Ask the learner: stop here or five more? Only if they continue:", ""]
    if pick:
        return "\n".join(lines + _ask_lines(pick, asked % BLOCK + 1))
    lines.append("NOTHING DUE.")
    if entries and asked % BLOCK:
        lines += _recap_lines(entries)
    if upcoming := next_due(sessions):
        at, slug, sid = upcoming
        lines.append(f"Next review: {slug} / {sid}, {_local(at)}.")
    else:
        lines.append("No review is coming up. Skills join after a passed check at level 2 or higher.")
    return "\n".join(lines)


def render_list(sessions: list[Session], now: Optional[datetime] = None) -> str:
    now = _now(now)
    lines = []
    for s in sorted(sessions, key=lambda s: s.slug):
        parts = ["active" if s.review_active else "inactive", f"{len(eligible(s, now))} due"]
        for key, raw in sorted(s.review_skips.items()):
            if (until := parse_utc_iso(raw)) and until > now:
                parts.append(f"{'course' if key == '*' else key} skipped until {_local(until)}")
        upcoming = next_due([s])
        if upcoming and upcoming[0] > now:
            parts.append(f"next due {_local(upcoming[0])}")
        lines.append(f"  {s.slug:<28} " + " | ".join(parts))
    return "\n".join(lines) or "No sessions yet."
