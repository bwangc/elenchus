"""Diagnostic placement, check evaluation, promotion floors, final assessment, and overrides."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from .curriculum import active_skill, closing_question, facet_coverage_summary, other_branches, select_default_focus
from .graph import SkillGraph
from .models import (
    APPLIED_KINDS,
    DAY_INTERVALS,
    INTEGRATIVE,
    LEVEL_LABELS,
    VALID_DEVIL_ADVOCATE,
    VALID_KINDS,
    VALID_OPEN_FLAWS,
    VALID_OUTCOMES,
    VALID_RECALL_MODES,
    CheckRecord,
    FinalAssessmentState,
    Session,
    Subskill,
    clip,
    next_day,
    parse_utc_iso,
    to_local,
    utc_now_iso,
)
from .spaced_review import SITTING_GAP, apply_fire_credit, apply_fire_penalty, has_cold_pass, is_cold, rested_days, waits_until

RETAKE_DAYS = 30
EVIDENCE_BYTES = 12_000


@dataclass
class CheckResult:
    check: CheckRecord
    level_changed: bool
    old_level: int
    new_level: int
    guidance: list[str] = field(default_factory=list)
    missing_for_next_level: list[str] = field(default_factory=list)
    phase_changed: bool = False
    promotion_audit_start: Optional[int] = None


def evidence_entry(
    turn: int,
    timestamp: str,
    kind: str,
    recall: str = "unprompted",
    devil_advocate: str = "not_tested",
    facet: Optional[str] = None,
    is_review: bool = False,
    cold: bool = False,
) -> dict[str, Any]:
    """One passing answer. `cold` says whether the skill had been left alone since an earlier day."""
    return {
        "turn": turn,
        "timestamp": timestamp,
        "kind": kind,
        "recall": recall,
        "devil_advocate": devil_advocate,
        "facet": facet,
        "is_review": is_review,
        "cold": cold and recall == "unprompted",
    }


def _has_multiday_span(entries: list[dict[str, Any]], min_days: int = 2, min_hours: float = 6.0) -> bool:
    """Return True if timestamped evidence spans at least min_days local calendar dates and min_hours."""
    dts = [dt for e in entries if (dt := parse_utc_iso(e.get("timestamp"))) is not None]
    if len(dts) < 2:
        return False
    distinct_local_days = {to_local(dt).date() for dt in dts}
    span_hours = (max(dts) - min(dts)).total_seconds() / 3600.0
    return len(distinct_local_days) >= min_days and span_hours >= min_hours


def missing_promotion_requirements(
    subskill: Subskill,
    mode: str = "exact",
    embodied: bool = False,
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
    elif not embodied and valid_ev[-1].get("recall") != "unprompted":
        missing.append("the latest pass came with help, so 1 more without it")

    if embodied and next_level == 3:
        has_exercise = any(e.get("kind") == "exercise" for e in valid_ev)
        if not has_exercise:
            missing.append("at least 1 real-world field rep (--kind exercise) required for level 3 (embodied mode)")

    if next_level == 4:
        if embodied:
            unprompted_ex = [
                e for e in valid_ev if e.get("kind") == "exercise" and e.get("recall") == "unprompted"
            ]
            if len(unprompted_ex) < 2:
                missing.append(
                    f"{len(unprompted_ex)}/2 unprompted real-world field reps (--kind exercise) "
                    "required for level 4 (embodied mode)"
                )
            elif not _has_multiday_span(unprompted_ex):
                missing.append(
                    "field reps (--kind exercise) for level 4 must span >= 2 distinct days (>= 6h apart; "
                    "cannot cram embodied mastery in one sitting)"
                )
        else:
            has_applied = any(e.get("kind") in APPLIED_KINDS for e in valid_ev)
            if not has_applied:
                if mode == "open":
                    missing.append(
                        "at least 1 analytical check (explain/apply/steelman/source_critique/synthesis/flaw_find)"
                    )
                else:
                    missing.append("at least 1 applied check (predict/explain/apply/flaw_find/debug/exercise)")
            if not has_cold_pass(subskill):
                missing.append(
                    "1 unaided pass on a later day than the last practice (same-day answers do not count)"
                )

    if next_level == 5:
        if embodied:
            has_unprompted_ex = any(
                e.get("kind") == "exercise" and e.get("recall") == "unprompted" for e in valid_ev
            )
            if not has_unprompted_ex:
                missing.append(
                    "at least 1 unprompted real-world high-load/transfer rep (--kind exercise) "
                    "required for level 5 (embodied mode)"
                )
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


def refuse_repeat(
    session: Session, saved: list[dict[str, Any]], question: str, answer: str, now: Optional[datetime] = None
) -> None:
    """Saving the same answer twice in a sitting would count it twice. `saved` is what it could repeat."""
    question, answer, now = question.strip(), answer.strip(), now or parse_utc_iso(utc_now_iso())
    if not (question and answer):
        return
    for old in reversed(saved):
        at = parse_utc_iso(old.get("timestamp"))
        if (old.get("question"), old.get("answer")) == (question, answer) and at and now - at < SITTING_GAP:
            raise ValueError(
                f"This answer is already saved as '{old['outcome']}', so nothing was changed. "
                f"Run './tutor next {session.slug}' to go on. If the grade was wrong, ask a new question and save that."
            )


def record_diagnostic_question(
    session: Session,
    subskill_id: str,
    outcome: str,
    summary: str,
    difficulty_band: str = "medium",
    question: str = "",
    answer: str = "",
) -> dict[str, Any]:
    if session.phase != "diagnostic":
        raise ValueError(f"Session is in phase '{session.phase}', not 'diagnostic'.")
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"Invalid outcome '{outcome}'. Must be one of {VALID_OUTCOMES}.")
    active_skill(session, subskill_id)
    refuse_repeat(session, [d for d in session.diagnostic_log if d.get("subskill_id") == subskill_id], question, answer)

    session.turn += 1
    entry = {
        "turn": session.turn,
        "timestamp": utc_now_iso(),
        "subskill_id": subskill_id,
        "outcome": outcome,
        "difficulty_band": difficulty_band,
        "summary": summary,
        "question": question.strip(),
        "answer": answer.strip(),
    }
    session.diagnostic_log.append(entry)
    return entry


def apply_diagnostic_placement(
    session: Session,
    placements: dict[str, int],
    focus_id: Optional[str] = None,
) -> list[str]:
    """Place starting levels from the diagnostic, at most 3, and move to the teaching phase."""
    if session.phase != "diagnostic":
        raise ValueError("Placement is only available during the initial diagnostic for this branch.")
    active = session.active_subskills()
    if not active or any(s.diagnostic_level is not None for s in active):
        raise ValueError("Placement requires an unplaced, nonempty branch.")
    # Validate the entire batch before changing any evidence or timestamps.
    if focus_id is not None:
        active_skill(session, focus_id)
    for sid, level in placements.items():
        active_skill(session, sid)
        if not 0 <= level <= 5:
            raise ValueError(f"Level for '{sid}' must be 0..5, got {level}.")

    now = utc_now_iso()
    notes: list[str] = []

    for sub in active:
        if sub.id in placements:
            sub.level = min(3, placements[sub.id])
            sub.evidence_since_level = []
            sub.consecutive_failures = 0
            sub.review_stage = 0
        sub.diagnostic_level = sub.level
        sub.last_checked_turn = session.turn
        sub.last_checked_at = now
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now

    if capped := [sid for sid, level in placements.items() if level > 3]:
        notes.append(
            f"Placed at 3 for now: {', '.join(capped)}. Level 4 needs an unaided answer on a later day."
        )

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
    session.explained_at[sub.id] = utc_now_iso()  # mixed review will not count a pass today as cold
    sub.consecutive_failures = 0
    if note:
        sub.notes.append(f"[turn {session.turn} explained ({reason})]: {note}")
    return {
        "turn": session.turn,
        "subskill_id": subskill_id,
        "reason": reason,
        "note": note,
        "guidance": (
            "Explanation logged. Keep it to a single underivable premise (never a multi-concept glossary). If they asked how something works inside, "
            "show the one idea behind it with a tiny made-up version they can follow by hand, not a list of its parts. Say what the real one does in everyday words, with no names of its operations, "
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

    missing = missing_promotion_requirements(sub, mode=session.mode, embodied=session.embodied)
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
    if sub.level == 3:
        sub.review_stage = 0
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
    if sub.id == session.current_focus and sub.level >= 3:
        next_focus = session.current_focus = select_default_focus(session)
        if next_focus is None:
            guidance.append(
                f"ALL ACTIVE SUBSKILLS REACHED TARGET ({session.target_level}/5)! "
                "Run 'final-start' to launch the final mixed assessment."
            )
        elif next_focus != sub.id:
            guidance.append(f"Auto-advanced focus to '{next_focus}'.")
    if newly_unlocked:
        guidance.append(
            f"LAYERING UNLOCKED: '{sub.id}' reached {sub.level}/5 and unlocked {', '.join(newly_unlocked)}."
        )

    return {
        "subskill_id": sub.id,
        "old_level": old_level,
        "new_level": sub.level,
        "newly_unlocked": newly_unlocked,
        "reason": note_txt,
        "guidance": guidance,
    }


def _untouched_facet(session: Session, sub: Subskill, facet: Optional[str], now: datetime) -> bool:
    """True when the recent misses were all on other named facets, so a nudge on them gave nothing away here."""
    if facet is None:
        return False
    answers = [c for c in session.checks if c.subskill_id == sub.id and c.recall != "scaffold"]
    missed = [
        c.facet for c in answers[-sub.consecutive_failures:]
        if (at := parse_utc_iso(c.timestamp)) and now - at < timedelta(hours=6)
    ]
    return bool(missed) and None not in missed and facet not in missed


def _apply_recall_guardrails(
    session: Session,
    sub: Subskill,
    outcome: str,
    recall: str,
    cold: bool,
    now: datetime,
    facet: Optional[str] = None,
) -> tuple[str, bool, list[str]]:
    """Apply anti-parroting and retry-after-nudge downgrades to claimed unprompted recall."""
    if recall != "unprompted" or cold:
        return recall, False, []
    explained = parse_utc_iso(session.explained_at.get(sub.id))
    explained_today = explained is None or now < next_day(explained)
    if sub.just_explained_turn is not None and session.turn - sub.just_explained_turn <= 2 and explained_today:
        return (
            "post_explanation",
            True,
            [
                "GUARDRAIL: Recall downgraded from 'unprompted' to 'post_explanation' because "
                f"'{sub.id}' was explained on turn {sub.just_explained_turn} (current turn {session.turn}). "
                "Test again after intervening turns for unprompted recall."
            ],
        )
    # A miss ends a final assessment, so an answer inside one is never a retry. Nor is one given hours later.
    last = parse_utc_iso(sub.last_checked_at)
    fresh = last is not None and now - last >= timedelta(hours=6)
    retry = not fresh and session.phase != "final_assessment"
    if outcome == "pass" and retry and sub.consecutive_failures > 0 and not _untouched_facet(session, sub, facet, now):
        return (
            "prompted",
            True,
            [
                "GUARDRAIL: Recall downgraded from 'unprompted' to 'prompted' because this pass immediately "
                f"followed a miss/partial nudge on '{sub.id}' (consecutive_failures={sub.consecutive_failures}). "
                "A first-try pass on a facet they have not just missed (log it with --facet) counts as 'unprompted'."
            ],
        )
    return recall, False, []


def _evidence_label(entry: dict[str, Any]) -> str:
    facet = f", {entry['facet']}" if entry.get("facet") else ""
    later = ", later day" if entry.get("cold") else ""
    return f"{entry.get('kind')}({entry.get('recall')}{facet}{later})"


def _evidence_line(session: Session, sub: Subskill, entry: dict[str, Any]) -> str:
    """What was asked and answered for one piece of evidence, or its note when no answer was saved."""
    check = next(
        (
            c for c in session.checks
            if c.subskill_id == sub.id and c.turn == entry.get("turn")
            and c.timestamp == entry.get("timestamp", c.timestamp)
        ),
        None,
    )
    texts = [("Q", check.question), ("A", check.answer) if check.answer else ("Note", check.note)] if check else []
    said = " | ".join(f"{tag}: {clip(text)}" for tag, text in texts if text)
    return f"  t{entry.get('turn')} {_evidence_label(entry)}: {said or 'nothing saved'}"


def _evidence_lines(
    session: Session, sub: Subskill, budget: int = EVIDENCE_BYTES, line_overhead: int = 1
) -> list[str]:
    """The newest passes in full while they fit, and what kinds the older ones were.

    Command output that runs too long is cut off, and the next action prints after this."""
    def byte_len(line: str) -> int:
        return len(line.encode("utf-8", "replace")) + line_overhead

    evidence, lines, size = sub.evidence_since_level, [], 0
    for entry in reversed(evidence):
        line = _evidence_line(session, sub, entry)
        line_size = byte_len(line)
        if size + line_size > budget:
            break
        size += line_size
        lines.insert(0, line)
    if len(lines) == len(evidence):
        return lines
    summary_budget = max(0, budget // 3)
    recent_budget = max(0, budget - summary_budget)
    while lines and size > recent_budget:
        size -= byte_len(lines.pop(0))
    older = evidence[: len(evidence) - len(lines)]
    turns: dict[str, list[Any]] = {}
    for entry in older:
        held = " with a held challenge" if entry.get("devil_advocate") == "held" else ""
        turns.setdefault(_evidence_label(entry) + held, []).append(entry.get("turn"))
    reach = sum(c.turn >= (older[0].get("turn") or 0) for c in session.checks)
    header = (
        f"  {len(older)} older without their text. Read them, oldest first and in parts if long: "
        f"./tutor history {session.slug} --limit {reach}"
    )
    groups = [
        (f"  {len(t)} x {label}, t{t[0]}" + (f" to t{t[-1]}" if len(t) > 1 else ""), len(t))
        for label, t in turns.items()
    ]
    kept_groups: list[str] = []
    used = byte_len(header)
    for idx, (gline, _) in enumerate(groups):
        rem = groups[idx + 1 :]
        reserve = (
            byte_len(f"  ... and {sum(n for _, n in rem)} more across {len(rem)} other kinds")
            if rem
            else 0
        )
        if used + byte_len(gline) + reserve > summary_budget:
            rem_checks = sum(n for _, n in groups[idx:])
            note = f"  ... and {rem_checks} more across {len(groups) - idx} other kinds"
            if used + byte_len(note) <= summary_budget:
                kept_groups.append(note)
            break
        kept_groups.append(gline)
        used += byte_len(gline)
    return [header, *kept_groups, *lines]


def eligibility_guidance(
    session: Session,
    target_sub: Subskill,
    via_review: bool = False,
    evidence_budget: Optional[int] = EVIDENCE_BYTES,
    line_overhead: int = 1,
) -> list[str]:
    covered, uncovered = facet_coverage_summary(target_sub)
    next_lvl = target_sub.level + 1
    next_label = LEVEL_LABELS[next_lvl]
    prefix = "via spaced review " if via_review else ""
    evidence = (
        []
        if evidence_budget is None
        else _evidence_lines(session, target_sub, budget=evidence_budget, line_overhead=line_overhead)
    )
    lines_out = [
        f"PROMOTION ELIGIBLE {prefix}({target_sub.level} -> {next_lvl}, {next_label}) — DO NOT RUBBER-STAMP. "
        f"Minimum floor met ({len(target_sub.evidence_since_level)} checks since level {target_sub.level}):",
        *evidence,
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
        f"rushing to advance the story? A request to level up is not evidence. If yes, run: "
        f"./tutor promote {session.slug} {target_sub.id} --reason '...'"
    )
    return lines_out


def _final_key(subskill_id: str, kind: str) -> str:
    return INTEGRATIVE if kind == "integrative" else subskill_id


def _record_final_assessment_check(
    session: Session,
    sub: Subskill,
    outcome: str,
    kind: str,
    effective_recall: str,
    devil_advocate: str,
    old_level: int,
    now: str,
    answer: str,
) -> tuple[bool, list[str]]:
    fa = session.final_assessment
    guidance: list[str] = []
    key = _final_key(sub.id, kind)
    follow_up = fa.follow_up == key
    active_ids = {s.id for s in session.active_subskills()}
    half = next(
        (c for c in reversed(session.checks) if c.subskill_id in active_ids and _final_key(c.subskill_id, c.kind) == key), None
    ) if follow_up else None
    # They were told the answer, whatever the tutor called it, so a pass now shows nothing.
    explained = half is not None and any(
        (s.just_explained_turn or 0) > half.turn
        for s in ([sub] if kind != "integrative" else session.active_subskills())
    )
    if outcome == "pass" and devil_advocate != "caved" and not explained:
        if effective_recall != "unprompted" and not follow_up:
            guidance.append(
                f"Final assessment pass requires unprompted recall (got '{effective_recall}'). "
                f"Re-test '{sub.id}' from a fresh angle without hints or a recent explanation."
            )
            return False, guidance
        fa.follow_up = ""
        sub.consecutive_failures = 0
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now
        if kind == "integrative":
            fa.integrative_passed = True
            if answer and closing_question(session):
                # A follow-up only adds the missing piece, so keep what they said before it.
                full = f"{half.answer} … {answer}" if half and half.answer else answer
                session.destination.update(last=full, last_at=now)
        else:
            fa.passed_at[sub.id] = now
            if sub.id not in fa.passed_subskills:
                fa.passed_subskills.append(sub.id)

        active = session.active_subskills()
        active_ids = {s.id for s in active}
        remaining = sorted(active_ids - set(fa.passed_subskills))
        finished = not remaining and fa.integrative_passed
        if finished and any(s.level < session.target_level for s in active):
            # --force permits an early attempt. It does not award missing levels.
            fa.active = False
            session.phase = "teaching"
            session.current_focus = select_default_focus(session)
            guidance.append("Assessment passed below target. Return to teaching before the final assessment.")
            return True, guidance
        if finished:
            fa.active = False
            session.phase = "completed"
            if session.active_branch and session.active_branch not in session.completed_branches:
                session.completed_branches.append(session.active_branch)
            if incomplete_branches := other_branches(session):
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
            return True, guidance
        if remaining:
            guidance.append(f"Final assessment remaining subskills: {', '.join(remaining)}")
        if not fa.integrative_passed:
            guidance.append("Final assessment still needs 1 passing integrative problem.")
        return False, guidance

    if outcome != "fail" and not follow_up:
        fa.follow_up = key
        sub.consecutive_failures += 1
        guidance.append("HALF RIGHT in the final. The level stays. They get one narrower question on what was missing.")
        return False, guidance

    # Failed final assessment -> drop level below target, back to teaching loop!
    if sub.id not in fa.failed_subskills:
        fa.failed_subskills.append(sub.id)
    sub.level = max(0, min(sub.level - 1, session.target_level - 1))
    sub.evidence_since_level = []
    sub.review_stage = 0
    sub.lapses += 1
    sub.consecutive_failures += 1
    session.last_promotion = None
    fa.active = False
    fa.follow_up = ""
    session.phase = "teaching"
    session.current_focus = sub.id
    guidance.append(
        f"FINAL ASSESSMENT FAILED on '{sub.id}'. Level dropped {old_level} -> {sub.level}. "
        "Returning to teaching loop on this subskill."
    )
    return True, guidance


def apply_review_lapse(
    session: Session, sub: Subskill, facet: Optional[str], keep_level: bool = False
) -> list[str]:
    """Demote a skill missed on review. Clocks, tallies, streaks, focus and phase belong to the caller."""
    old_level = sub.level
    if not keep_level:
        sub.level = max(0, sub.level - 1)
        sub.evidence_since_level = []
    sub.review_stage = 0
    sub.lapses += 1
    sub.implicit_review_credit = 0.0
    if facet in sub.covered_facets:
        sub.covered_facets.remove(facet)
    if sub.level < old_level:
        session.last_promotion = None
    return apply_fire_penalty(session, sub)


def misses_in_a_row(session: Session, sid: str, now: datetime) -> int:
    """Wrong or half-right answers on a skill this sitting, since they last got it right or had it explained.

    Small building steps (scaffold) don't count as misses, but getting one right does end the run."""
    explained = session.get_subskill(sid).just_explained_turn or 0
    misses = 0
    for check in reversed([c for c in session.checks if c.subskill_id == sid and c.turn > explained]):
        at = parse_utc_iso(check.timestamp)
        if check.outcome == "pass" or not at or now - at >= SITTING_GAP:
            break
        misses += check.recall != "scaffold"
    return misses


def _record_teaching_check(
    session: Session,
    sub: Subskill,
    outcome: str,
    kind: str,
    effective_recall: str,
    is_review: bool,
    devil_advocate: str,
    facet: Optional[str],
    old_level: int,
    now: str,
    cold: bool,
) -> tuple[bool, list[str]]:
    guidance: list[str] = []
    phase_changed = False

    if effective_recall == "scaffold":
        guidance.append(
            "SCAFFOLD step logged (discovery stepping stone — does not count toward the 2+ mastery floor "
            "or failure streaks). Keep building intuition one small step at a time, then test cold once the model clicks."
        )
        return phase_changed, guidance

    if outcome == "pass" and devil_advocate != "caved":
        sub.consecutive_failures = 0
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now
        if sub.level < 5:
            sub.evidence_since_level.append(
                evidence_entry(session.turn, now, kind, effective_recall, devil_advocate, facet, is_review, cold)
            )
        if is_review:
            if cold and effective_recall == "unprompted":
                sub.review_stage = min(len(DAY_INTERVALS) - 1, sub.review_stage + 1)
            wait = f"in about {DAY_INTERVALS[sub.review_stage]} days" if sub.review_stage else "tomorrow"
            guidance.append(f"Spaced review PASSED on '{sub.id}'. Next one {wait}.")
        if session.phase == "teaching" and sub in session.active_subskills():
            if sub.level == 3 and cold and effective_recall == "unprompted" and not session.embodied:
                session.current_focus = sub.id  # one more question from here can finish the level
            elif sub.id == session.current_focus and waits_until(session, sub, parse_utc_iso(now)):
                session.current_focus = select_default_focus(session)
        return phase_changed, guidance

    if is_review:
        sub.consecutive_failures += 1
        sub.last_reviewed_turn = session.turn
        sub.last_reviewed_at = now
        if outcome == "partial":
            sub.review_stage = 0
            guidance.append(f"PARTIAL on the review of '{sub.id}'. The level stays at {sub.level}.")
            return phase_changed, guidance
        fire_guidance = apply_review_lapse(session, sub, facet)
        # A finished course that still meets its target has nothing to revisit.
        revisit = session.phase != "completed" or sub.level < session.target_level
        if revisit:
            session.current_focus = sub.id
        if session.phase == "completed" and sub.level < session.target_level:
            session.phase = "teaching"
            phase_changed = True
            if session.active_branch in session.completed_branches:
                session.completed_branches.remove(session.active_branch)
        guidance.append(
            f"SPACED REVIEW LAPSE on '{sub.id}'. Level lowered {old_level} -> {sub.level}"
            + (f" and focus switched to '{sub.id}' to revisit." if revisit else ". The course stays completed.")
        )
        guidance.extend(fire_guidance)
        return phase_changed, guidance

    misses = 1 + misses_in_a_row(session, sub.id, parse_utc_iso(now))
    sub.consecutive_failures += 1
    if outcome == "pass":
        guidance.append("They were right but CAVED when pushed. Does not count toward the level. Find out why they doubted it.")
    elif misses < 2:
        guidance.append(
            "Not a pass. Do not give the answer: ask a narrower question about what was missing"
            + (", or one that shows them the contradiction." if outcome == "fail" else ".")
        )
    else:
        guidance.append(
            f"{misses} misses in a row. A short explanation is allowed now "
            f"(save it with ./tutor explain {session.slug} {sub.id} --note '<what you explained>'), "
            "then test the same idea from a different angle."
        )
    return phase_changed, guidance


def record_check(
    session: Session,
    subskill_id: str,
    outcome: str,
    kind: str = "apply",
    recall: str = "unprompted",
    is_review: bool = False,
    devil_advocate: str = "not_tested",
    flaw: Optional[str] = None,
    facet: Optional[str] = None,
    note: str = "",
    question: str = "",
    answer: str = "",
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
    if session.phase == "final_assessment" and is_review:
        raise ValueError("Cannot log a spaced review during final_assessment.")
    if recall == "scaffold" and (session.phase == "final_assessment" or is_review):
        raise ValueError(
            "recall='scaffold' is only for teaching-phase discovery stepping stones "
            "(not spaced reviews or final assessment)."
        )
    if devil_advocate not in VALID_DEVIL_ADVOCATE:
        raise ValueError(
            f"Invalid devil_advocate '{devil_advocate}'. Must be one of {VALID_DEVIL_ADVOCATE}."
        )
    if flaw is not None and flaw not in VALID_OPEN_FLAWS:
        raise ValueError(f"Invalid flaw '{flaw}'. Must be one of {VALID_OPEN_FLAWS}.")

    # Teaching can revisit a prerequisite in another branch. Final grades and
    # review lapses must belong to the branch whose status they can change.
    if session.phase == "final_assessment" or is_review:
        sub = active_skill(session, subskill_id)
    else:
        sub = session.get_subskill(subskill_id)
    if facet is not None and sub.facets and facet not in sub.facets:
        raise ValueError(f"Unknown facet '{facet}' for '{sub.id}'. Available: {list(sub.facets.keys())}")
    # One integrative answer is one answer, whichever skill it is saved on.
    repeats = [
        c.to_dict() for c in session.checks
        if c.subskill_id == sub.id or (kind == "integrative" and c.kind == "integrative")
    ]
    repeats += [d for d in session.diagnostic_log if d.get("subskill_id") == sub.id]
    refuse_repeat(session, repeats, question, answer)
    owed = session.final_assessment.follow_up if session.phase == "final_assessment" else ""
    if owed and owed != _final_key(sub.id, kind):
        what = "The integrative problem" if owed == INTEGRATIVE else f"'{owed}'"
        raise ValueError(f"{what} still needs its follow-up question. Run './tutor next {session.slug}'.")

    session.turn += 1
    now = utc_now_iso()
    old_level = sub.level
    cold = is_cold(session, sub, parse_utc_iso(now))
    rested = rested_days(session, sub, parse_utc_iso(now))
    effective_recall, auto_adjusted_recall, guidance = _apply_recall_guardrails(
        session, sub, outcome, recall, cold, parse_utc_iso(now), facet
    )

    if is_review:
        session.last_stealth_review_turn = session.turn

    if devil_advocate == "held":
        sub.devil_advocate_held += 1
    elif devil_advocate == "caved":
        sub.devil_advocate_caved += 1

    # Caving on a review is a partial, not a pass. The saved check keeps the original outcome.
    graded = "partial" if is_review and outcome == "pass" and devil_advocate == "caved" else outcome

    # Update tallies (scaffold discovery steps don't skew mastery error rates or floor)
    if effective_recall != "scaffold":
        if graded == "pass":
            sub.total_passes += 1
        elif graded == "partial":
            sub.total_partials += 1
        else:
            sub.total_fails += 1

    sub.last_checked_turn = session.turn
    sub.last_checked_at = now
    if note:
        sub.notes.append(f"[turn {session.turn} {outcome}/{kind}]: {note}")

    # Update cumulative facet coverage (only on clean unprompted passes)
    if facet is not None:
        if outcome == "pass" and devil_advocate != "caved" and effective_recall == "unprompted":
            if facet not in sub.covered_facets:
                sub.covered_facets.append(facet)

    if session.phase == "final_assessment":
        phase_changed, phase_guidance = _record_final_assessment_check(
            session, sub, outcome, kind, effective_recall, devil_advocate, old_level, now, answer.strip()
        )
    else:
        phase_changed, phase_guidance = _record_teaching_check(
            session, sub, graded, kind, effective_recall, is_review, devil_advocate, facet, old_level, now, cold
        )
    guidance.extend(phase_guidance)

    # Bidirectional FIRe propagation (Math Academy Way Ch. 29):
    # - Unprompted non-caved pass -> clear own upward_penalty & trickle discounted credit downward
    # - Fail, excluding scaffold -> propagate upward penalty to dependents (a review lapse already has)
    if effective_recall != "scaffold":
        if outcome == "pass" and devil_advocate != "caved" and effective_recall == "unprompted":
            sub.upward_penalty = 0.0
            guidance.extend(apply_fire_credit(session, sub, now_iso=now))
        elif outcome == "fail" and not is_review:
            guidance.extend(apply_fire_penalty(session, sub))

    if session.mode == "open" and effective_recall != "scaffold" and outcome in ("fail", "partial") and flaw is None:
        guidance.append(
            "ANTI-ORTHODOXY GUARD: In 'open' mode, tag non-passes with --flaw "
            f"({'|'.join(VALID_OPEN_FLAWS)}) — never fail a take merely for disagreeing with consensus."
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
        flaw=flaw,
        facet=facet,
        note=note,
        level_before=old_level,
        level_after=sub.level,
        auto_adjusted_recall=auto_adjusted_recall,
        question=question.strip(),
        answer=answer.strip(),
        rested_days=rested,
    )
    session.checks.append(check)
    missing = missing_promotion_requirements(sub, mode=session.mode, embodied=session.embodied)
    earned_now = any(e.get("turn") == session.turn for e in sub.evidence_since_level[-1:])
    audit_start: Optional[int] = None
    if earned_now and sub.level < 5 and not missing:
        audit_start = len(guidance)
        guidance.extend(eligibility_guidance(session, sub, via_review=is_review))

    return CheckResult(
        check=check,
        level_changed=(sub.level != old_level),
        old_level=old_level,
        new_level=sub.level,
        guidance=guidance,
        missing_for_next_level=missing,
        phase_changed=phase_changed,
        promotion_audit_start=audit_start,
    )


def _still_passed(session: Session, now: str) -> dict[str, str]:
    """Skills a retake need not ask again, and when each was answered in a final: lately, and not missed since."""
    previous, oldest = session.final_assessment, parse_utc_iso(now) - timedelta(days=RETAKE_DAYS)
    kept: dict[str, str] = {}
    for sub in session.active_subskills():
        answered = previous.passed_at.get(sub.id, previous.started_at) if sub.id in previous.passed_subskills else None
        at = parse_utc_iso(answered)
        if not at or at < oldest or sub.level < session.target_level:
            continue
        missed = any(
            c.subskill_id == sub.id and (c.outcome == "fail" or c.level_after < c.level_before)
            and (when := parse_utc_iso(c.timestamp)) and when >= at
            for c in session.checks
        )
        if not missed:
            kept[sub.id] = answered
    return kept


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
    now = utc_now_iso()
    kept = _still_passed(session, now)
    session.final_assessment = FinalAssessmentState(
        active=True,
        started_at=now,
        attempt_number=session.final_assessment.attempt_number + 1,
        passed_subskills=list(kept),
        passed_at=kept,
    )
    session.phase = "final_assessment"
    return session.final_assessment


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

    # Validate arguments and target subskill before mutating session.turn or any state.
    target_sub: Optional[Subskill] = None
    if action == "level":
        if not subskill_id or new_level is None:
            raise ValueError("Override 'level' requires subskill_id and new_level (0..5).")
        if isinstance(new_level, bool) or not (0 <= new_level <= 5):
            raise ValueError(f"Level must be 0..5, got {new_level}.")
        target_sub = session.get_subskill(subskill_id)
    elif action == "skip_review":
        if not subskill_id:
            raise ValueError("Override 'skip_review' requires subskill_id.")
        target_sub = session.get_subskill(subskill_id)
    elif action == "pass_final":
        pass
    elif action == "rule":
        if subskill_id:
            target_sub = session.get_subskill(subskill_id)
    else:
        raise ValueError(f"Unknown override action '{action}'.")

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
        assert target_sub is not None and new_level is not None
        old_level = target_sub.level
        target_sub.level = new_level
        target_sub.evidence_since_level = []
        target_sub.consecutive_failures = 0
        target_sub.review_stage = 0
        target_sub.last_checked_turn = session.turn
        target_sub.last_checked_at = now
        target_sub.last_reviewed_turn = session.turn
        target_sub.last_reviewed_at = now
        if session.phase == "diagnostic":
            if target_sub.diagnostic_level is None:
                target_sub.diagnostic_level = new_level
            session.phase = "teaching"
        if target_sub.level < session.target_level:
            if target_sub.branch and target_sub.branch in session.completed_branches:
                session.completed_branches.remove(target_sub.branch)
            if session.phase == "completed" and (
                not session.active_branch or target_sub.branch == session.active_branch
            ):
                session.phase = "teaching"
                session.current_focus = target_sub.id
        if session.current_focus is None or (target_sub.id == session.current_focus and target_sub.level >= 3):
            session.current_focus = select_default_focus(session)
        target_sub.notes.append(f"[turn {session.turn} override {old_level}->{new_level}]: {reason.strip()}")
        entry.update({"subskill_id": target_sub.id, "old_level": old_level, "new_level": new_level})

    elif action == "skip_review":
        assert target_sub is not None
        target_sub.last_reviewed_turn = session.turn
        target_sub.last_reviewed_at = now
        session.last_stealth_review_turn = session.turn
        entry["subskill_id"] = target_sub.id

    elif action == "pass_final":
        session.final_assessment.active = False
        session.phase = "completed"
        if session.active_branch and session.active_branch not in session.completed_branches:
            session.completed_branches.append(session.active_branch)
        entry.update({"new_phase": "completed", "branch": session.active_branch})

    elif action == "rule" and target_sub is not None:
        entry["subskill_id"] = target_sub.id

    session.overrides.append(entry)
    return entry
