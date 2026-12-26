"""What the tutor should do next, and the facts it needs to choose the question itself."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from .assessment import misses_in_a_row, missing_promotion_requirements
from .curriculum import (
    closing_question,
    facet_coverage_summary,
    only_waiting,
    other_branches,
    select_default_focus,
    unmet_prereqs,
)
from .models import INTEGRATIVE, LEVEL_LABELS, VALID_OPEN_FLAWS, Misconception, Session, clip, parse_utc_iso, to_local
from .spaced_review import SITTING_GAP, awaiting_retest, due_reviews, has_cold_pass, review_follow_up

REVIEW_EVERY_TURNS = 10

# What the next reply to the learner should look like, by action.
VERDICT = (
    "Say plainly first whether they were right, half right or wrong, and what exactly was missing. "
    "Never move on without a verdict."
)
CHECK = "Redo any arithmetic, and do not state a tendency as a rule."
ONE_QUESTION = (
    "Then ask one question and stop. It asks for one thing, about what you just covered. If you already gave its answer, "
    "cut that part of your message instead of asking something harder. "
    "Levels, grades, saving and this output stay private."
)
TEACHING_REPLY = [
    VERDICT,
    "If they asked for something, or want help with something before they answer you, start on that now. Give background facts they cannot work out (who, when, what a thing is) "
    f"as a short concrete scene, one new idea at a time. Make them work out the why: if that is what they asked for, explain most of it and ask them for the last step, in the same case. {CHECK}",
    ONE_QUESTION,
]
# After a first miss they get another try, so nothing is explained yet. After a second, one short explanation.
MISS_REPLY = [
    "Say what was right and which part is wrong or missing, without explaining that part or giving its answer: "
    "they get another try first. If they asked you something, answer it.",
    f"Ask openly about that part (\"what do you do next?\", \"what happens then?\") in the same case or a smaller one. Do not describe anyone doing it right or wrong. {CHECK}",
    ONE_QUESTION,
]
STUCK_REPLY = [
    VERDICT,
    f"Explain the one missing piece in a few plain sentences, and save that with 'explain'. {CHECK} "
    "Then test it on a case that is new but no harder.",
    ONE_QUESTION,
]
REVIEW_REPLY = [VERDICT, "Ask this as part of the conversation. Do not call it a review.", ONE_QUESTION]
MIN_PROBES, MAX_PROBES = 3, 5
DIAGNOSTIC_REPLY = [
    "Do not teach, hint or correct anything yet.",
    "React to what they said in a few natural words that give nothing away. Never say it was saved or logged.",
    "Ask one question, then stop. If their answer was about something other than what you asked, make it the same question again, "
    "after saying how you meant it.",
]
FINAL_REPLY = ["Give no hints.", VERDICT, ONE_QUESTION]
OPEN_NOTE = (
    "Judge facts, causes and evidence, never whether they agree with the consensus. Get the basic story straight before "
    "arguing with it. Later, raise the strongest rival view, but do not invent a dispute where the evidence is settled."
)
CLOSING_REPLY = [VERDICT, "Then tell them in plain words where they stand. No level or logging talk."]


def trouble_spots(session: Session) -> tuple[list[str], list[str]]:
    """What went wrong on each skill, and the skills nobody has tested. Ranking them is the tutor's call."""
    trouble: list[str] = []
    untested: list[str] = []
    for sub in session.active_subskills():
        reused = not (sub.total_passes or sub.total_partials or sub.total_fails)  # old courses could reuse an id
        checks = [] if reused else [c for c in session.checks if c.subskill_id == sub.id and c.recall != "scaffold" and c.mixed != "repair"]
        opening = [d for d in session.diagnostic_log if d.get("subskill_id") == sub.id]
        missed = [c for c in checks if c.outcome != "pass" or c.devil_advocate == "caved"]
        early = [d for d in opening if d.get("outcome") != "pass"]
        still_open = [m.description for m in session.misconceptions if m.subskill_id == sub.id and m.status == "open"]
        if not checks and not opening:
            untested.append(sub.id)
        if not (missed or early or still_open or sub.lapses):
            continue
        facts = [f"{sub.level}/5"]
        if checks:
            facts.append(f"{len(missed)} of {len(checks)} lesson answers missed or half right")
        if early:
            facts.append(f"{len(early)} of {len(opening)} opening answers missed or half right")
        if sub.lapses:
            facts.append(f"slipped {sub.lapses}x on a review or the final")
        line = f"{sub.name} ({sub.id}): {', '.join(facts)}"
        if gap := (missed[-1].note or missed[-1].question) if missed else (early[-1].get("summary", "") if early else ""):
            line += f". Last gap: {clip(gap)}"
        if still_open:
            line += f". Still believes: {'; '.join(still_open)}"
        trouble.append(line)
    return trouble, untested


def _teaching_kind(session: Session, level: int) -> str:
    """The kinds of check that can earn the next level."""
    if level == 4 and session.target_level == 5:
        kinds = (
            "steelman|adversarial|source_critique|teach_back|crux|synthesis"
            if session.mode == "open" else "edge_case|adversarial|teach_back"
        )
        return f"exercise|{kinds}" if session.embodied else kinds
    return "exercise" if session.embodied and level >= 2 else "explain"


def _check_command(session: Session, sid: str, kind: str = "explain", recall: str = "unprompted|prompted", extra: str = "") -> str:
    flaw = ' [--flaw ' + "|".join(VALID_OPEN_FLAWS) + "]" if session.mode == "open" else ""
    return (
        f"./tutor check {session.slug} {sid} --outcome pass|partial|fail --kind {kind} --recall {recall} "
        f"--question '<what you asked>' --answer '<their words>' --note '<what it shows>'{extra}{flaw}"
    )


def _destination_action(session: Session) -> Optional[dict[str, Any]]:
    """The question the course ends on, asked once before anything else, or on return to an older course."""
    destination = session.destination
    if not destination.get("question") or destination.get("first") or destination.get("last"):
        return None
    after = "start the probes. This one does not count as a probe" if session.phase == "diagnostic" else "go on with the lesson"
    return {
        "action": "DESTINATION_QUESTION",
        "phase": session.phase,
        "reply": DIAGNOSTIC_REPLY,
        "log_with": f"./tutor destination {session.slug} --answer '<their words>'",
        "recommendation": (
            f"Ask this first, exactly as written: \"{destination['question']}\" "
            "Tell the learner this is where the course ends and they are not expected to get it yet. "
            f"Save their words, then {after}."
        ),
    }


def _follow_up_action(session: Session, sid: str) -> dict[str, Any]:
    return {
        "action": "REVIEW_FOLLOW_UP",
        "phase": session.phase,
        "subskill_id": sid,
        "goal": session.get_subskill(sid).description,
        "reply": [*MISS_REPLY[:2], f"Do not call it a review. {ONE_QUESTION}"],
        "log_with": _check_command(session, sid, extra=" --review"),
        "recommendation": (
            f"Their last answer on '{sid}' was half right. Ask one narrower question aimed at what was missing, "
            "log it, then follow the next action. A miss now counts as a miss on the review."
        ),
    }


def _next_diagnostic_action(session: Session) -> dict[str, Any]:
    active = session.active_subskills()
    asked = [d["subskill_id"] for d in session.diagnostic_log if d.get("subskill_id") in {s.id for s in active}]
    if not session.diagnostic_log and (opening := _destination_action(session)):
        return opening
    done = len(asked)
    untouched = [s.id for s in active if s.id not in asked]
    untouched_note = f" Not asked about yet: {', '.join(untouched)}." if untouched else ""
    ext_note = (
        f" External prereqs to keep on radar: {', '.join(session.external_prereqs)}."
        if session.external_prereqs
        else ""
    )
    choose = (
        "Go by what they actually said, including what they admitted not knowing: pick the skill and difficulty "
        "that would tell you most about where to start. That can be a second look at the last skill."
    )
    if done < MIN_PROBES:
        action = "DIAGNOSTIC_QUESTION"
        move = f"Ask opening question #{done + 1} without teaching. {choose} Aim at a main idea, not a detail.{untouched_note}"
    else:
        action = "DIAGNOSTIC_OR_PLACE"
        more = f", or ask 1 more if it would change where they start. {choose}" if done < MAX_PROBES else "."
        guesses = f"{untouched_note} If you place now, say those levels are guesses." if untouched else ""
        move = f"{done} opening questions logged. Run 'place' to set levels 0-3 and show the skill map{more}{guesses}"
    return {
        "action": action,
        "phase": "diagnostic",
        "diagnostic_count": done,
        "untouched_subskills": untouched,
        "external_prereqs": list(session.external_prereqs),
        "reply": DIAGNOSTIC_REPLY,
        "log_with": (
            f"./tutor diagnostic-q {session.slug} <skill> --outcome pass|partial|fail --band easy|medium|hard "
            "--question '<what you asked>' --answer '<their words>' --summary '<what it shows>'"
        ),
        "recommendation": move + ext_note,
    }


def _next_final_assessment_action(session: Session) -> dict[str, Any]:
    fa = session.final_assessment
    active_ids = [s.id for s in session.active_subskills()]
    remaining = [sid for sid in active_ids if sid not in fa.passed_subskills]
    if owed := fa.follow_up:
        whole = owed == INTEGRATIVE
        return {
            "action": "FINAL_FOLLOW_UP",
            "phase": "final_assessment",
            "subskill_id": None if whole else owed,
            "goal": "" if whole else session.get_subskill(owed).description,
            "reply": FINAL_REPLY,
            "log_with": (
                _check_command(session, "<skill>", kind="integrative") if whole else _check_command(session, owed)
            ),
            "recommendation": (
                f"Their last answer on {'the integrative problem' if whole else repr(owed)} was half right. Ask one "
                "narrower question aimed at what was missing, without giving it away. A right answer passes. "
                "Anything else ends the final."
            ),
        }
    if remaining:
        return {
            "action": "FINAL_ASSESSMENT_QUESTION",
            "phase": "final_assessment",
            "subskill_id": remaining[0],
            "remaining_subskills": remaining,
            "integrative_passed": fa.integrative_passed,
            "goal": session.get_subskill(remaining[0]).description,
            "reply": FINAL_REPLY,
            "log_with": _check_command(session, remaining[0]),
            "recommendation": (
                f"Ask a mixed-assessment question testing '{remaining[0]}' "
                f"(remaining subskills: {len(remaining)}, integrative_passed={fa.integrative_passed})."
            ),
        }
    question = closing_question(session)
    problem = (
        f"Pose the question the course ends on, with its details changed so it is a new case: \"{question}\" "
        if question
        else "Pose ONE integrative problem combining 2+ subskills. "
    )
    return {
        "action": "FINAL_INTEGRATIVE_PROBLEM",
        "phase": "final_assessment",
        "integrative_passed": fa.integrative_passed,
        "reply": FINAL_REPLY,
        "log_with": _check_command(session, "<skill>", kind="integrative"),
        "recommendation": (
            f"All individual subskills passed! {problem}"
            "Log it with --kind integrative on the skill it leans on most."
        ),
    }


def _review_to_offer(session: Session, now: datetime, teaching_id: str) -> Optional[dict[str, Any]]:
    """One warm-up per sitting if something is due, then at most one review every ten turns."""
    reviews = [r for r in due_reviews(session, now=now) if r["subskill_id"] != teaching_id]
    if not reviews:
        return None
    asked = [c for c in session.checks if c.is_review or c.mixed]
    last_turn = max([session.last_stealth_review_turn, *(c.turn for c in asked[-1:])])
    this_sitting = any((at := parse_utc_iso(c.timestamp)) and now - at < SITTING_GAP for c in asked)
    if (reviews[0]["day_due"] and not this_sitting) or session.turn - last_turn >= REVIEW_EVERY_TURNS:
        return reviews[0]
    return None


def _done_for_today(session: Session, waits: dict[str, datetime], now: datetime) -> dict[str, Any]:
    at = min(waits.values())
    others = [
        b for b in other_branches(session)
        if not only_waiting(session, [s for s in session.subskills if s.branch == b], now)
    ]
    branch_note = (
        f" Or start another part of the course today ({', '.join(others)}) with './tutor branch {session.slug} <branch>'."
        if others else ""
    )
    skills = "; ".join(s.description or s.name for s in session.active_subskills() if s.id in waits)
    step, proof, extra = (
        ("doing a real rep", "a rep on a new day", "more reps today or harder questions")
        if session.embodied
        else ("answering again", "the later-day answer", "harder questions")
    )
    return {
        "action": "DONE_FOR_TODAY",
        "phase": "teaching",
        "waiting_subskills": list(waits),
        "available_at": at.isoformat(),
        "reply": CLOSING_REPLY,
        "recommendation": (
            f"Lessons are done for today. Tell the learner in plain words what they can now do ({skills}). "
            f"Say the next step is {step} on another day, because that is what proves it stuck. "
            f"The earliest is {to_local(at):%A %Y-%m-%d %H:%M}. Offer mixed review ('./tutor review').{branch_note} "
            f"If they want to keep going, offer {extra} that connect these ideas and log them as usual: "
            f"they count as practice, but not as {proof}."
        ),
    }


def _next_teaching_action(session: Session, now: datetime, open_mcs: list[Misconception]) -> dict[str, Any]:
    if opening := _destination_action(session):
        return opening
    active = session.active_subskills()
    active_ids = {s.id for s in active}
    if active and all(s.level >= session.target_level for s in active):
        return {
            "action": "START_FINAL_ASSESSMENT",
            "phase": "teaching",
            "recommendation": (
                f"Every active subskill is at >= {session.target_level}/5! "
                "Run 'final-start' and begin the final mixed assessment."
            ),
            "reply": CLOSING_REPLY,
        }

    if waits := only_waiting(session, active, now):
        return _done_for_today(session, waits, now)

    # A pure read: never change the session here.
    focus_id = session.current_focus
    if focus_id not in active_ids or session.get_subskill(focus_id).level >= session.target_level:
        focus_id = select_default_focus(session, now)
    assert focus_id is not None

    # Finish what they just missed or had explained before bringing up an older skill.
    sub = session.get_subskill(focus_id)
    misses = misses_in_a_row(session, focus_id, now)
    if not misses and not awaiting_retest(sub) and (top := _review_to_offer(session, now, focus_id)):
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
            "goal": session.get_subskill(top["subskill_id"]).description,
            "reply": REVIEW_REPLY,
            "log_with": _check_command(session, top["subskill_id"], extra=" --review"),
            "recommendation": (
                f"UNANNOUNCED SPACED REVIEW on '{top['subskill_id']}' ({top['name']}, currently {top['level']}/5; "
                f"last checked {top['turns_since']} turns / {top['days_since']}d ago){ko_hint}. "
                "Weave in ONE recall/application question WITHOUT warning the user it's a review. "
                f"Log with --review.{thesis_hint}"
            ),
        }

    missing = missing_promotion_requirements(sub, mode=session.mode, embodied=session.embodied)
    covered_facets, uncovered_facets = facet_coverage_summary(sub)
    weak_prereqs = unmet_prereqs(session, sub)
    sub_open_mcs = [m for m in open_mcs if m.subskill_id == sub.id]
    sub_theses = [t for t in session.theses if t.subskill_id == sub.id and t.status == "active"]

    if misses >= 2:
        earlier = ", ".join(
            f"{p.id} ({p.level}/5)" for p in (session.get_subskill(pid) for pid in sub.prereqs)
        )
        move = (
            f"{misses} misses in a row on '{sub.id}'. Reread their wrong answers and work out what is "
            "really blocking them: this idea, a slip"
            + (f", or something earlier ({earlier})" if earlier else ", or something more basic")
            + ". Ask one smaller question that would tell you, or explain the single missing piece "
            f"(save it with ./tutor explain {session.slug} {sub.id} --note '<what you explained>') "
            "and test it from a different angle."
        )
    elif sub.level == 4 and session.target_level == 5:
        move = (
            f"Target is 5/5 mastery on '{sub.id}'. Missing: {'; '.join(missing)}. "
            + (f"Level-5 criterion: {sub.level5_criteria}" if sub.level5_criteria else "")
        )
    elif sub_open_mcs:
        move = (
            f"Target open misconception [{sub_open_mcs[0].id}]: {sub_open_mcs[0].description}. "
            "Ask a question they would get wrong if they still believed it."
        )
    else:
        move = f"Focus on '{sub.id}' ({sub.name}, {sub.level}/{session.target_level})."
        if not missing:
            next_level = min(5, sub.level + 1)
            move += (
                f" Floor met for level {next_level} ({LEVEL_LABELS[next_level]}): "
                "probe untested facets or run 'promote' if earned."
            )
    if sub.level <= 1:
        move += " Build new ideas in small steps (log those with --recall scaffold), then test without help."
    else:
        move += (
            " Now and then, when they are right, push back before the verdict (\"are you sure? what about X?\") "
            "and log once, after they defend or cave, with --devil-advocate held|caved. "
            "'held' takes a reason: if they only repeat the answer, ask them why."
        )
    if session.difficulty != "normal":
        move += f" They asked for {session.difficulty} questions."

    if missing and sub.level == 3 and not session.embodied and has_cold_pass(sub):
        move += (
            " They have already got this right from memory on a later day. Ask one more question on it from a different angle, "
            "then promote if it is earned."
        )

    if weak_prereqs:
        wp_str = ", ".join(f"{p.id} ({p.level}/5)" for p in weak_prereqs)
        move += f" Note: prerequisite(s) [{wp_str}] are still below 3/5 — watch for foundational gaps or offer to shore them up."

    if session.mode == "open":
        move += f" {OPEN_NOTE}"

    if session.embodied and sub.level >= 2:
        if any("distinct days" in m for m in missing):
            move += (
                " EMBODIED GATE: Today's field rep is logged — wait for a rep on a different day (>=6h later) "
                "before promoting to L4 (you can work on another frontier skill meanwhile)."
            )
        elif any("--kind exercise" in m for m in missing):
            move += (
                " EMBODIED GATE: Requires real-world field rep evidence (--kind exercise). "
                "Debrief a real rep or assign ONE concrete, low-friction rep before promoting."
            )

    return {
        "action": "TEACH_FOCUS",
        "phase": "teaching",
        "mode": session.mode,
        "embodied": session.embodied,
        "subskill_id": sub.id,
        "level": sub.level,
        "target_level": session.target_level,
        "difficulty": session.difficulty,
        "missing_for_next_level": missing,
        "covered_facets": covered_facets,
        "uncovered_facets": uncovered_facets,
        "unmet_prereqs": [{"id": p.id, "name": p.name, "level": p.level} for p in weak_prereqs],
        "open_misconceptions": [m.to_dict() for m in sub_open_mcs],
        "active_theses": [t.to_dict() for t in sub_theses],
        "goal": sub.description,
        "reply": TEACHING_REPLY if not misses else MISS_REPLY if misses == 1 else STUCK_REPLY,
        "log_with": _check_command(
            session, sub.id, kind=_teaching_kind(session, sub.level),
            recall="unprompted|prompted|scaffold" if sub.level <= 1 else "unprompted|prompted",
            extra="" if sub.level <= 1 else " [--devil-advocate held|caved]",
        ),
        "recommendation": move,
    }


def next_action(session: Session, now: Optional[datetime] = None) -> dict[str, Any]:
    """Compute the single highest-value next pedagogical move for the tutor."""
    now = now or datetime.now(timezone.utc)
    open_mcs = [m for m in session.misconceptions if m.status == "open"]

    if session.phase == "diagnostic":
        return _next_diagnostic_action(session)

    if session.phase != "final_assessment" and (sid := review_follow_up(session, now)):
        return _follow_up_action(session, sid)

    if session.phase == "completed":
        others = other_branches(session)
        finished = {None, session.active_branch, *session.completed_branches}
        slipped = [
            s for s in session.subskills if s.lapses and s.level < session.target_level and s.branch in finished
        ]
        slipped_note = ""
        if slipped:
            first = slipped[0]
            switch = "" if first.branch == session.active_branch else f"'./tutor branch {session.slug} {first.branch}' then "
            slipped_note = (
                f" Since then these slipped below target: {', '.join(f'{s.id} ({s.level}/5)' for s in slipped)}. "
                f"If the learner wants to work on them, run {switch}'./tutor focus {session.slug} {first.id}' to reopen."
            )
        first, last = session.destination.get("first"), session.destination.get("last")
        then_and_now = (
            " Show the learner their first answer to the question the course ends on beside their latest one, "
            f"word for word. First: \"{first}\" Latest: \"{last}\""
            if first and last
            else ""
        )
        return {
            "action": "COMPLETED",
            "phase": "completed",
            "other_branches": others,
            "completed_branches": list(session.completed_branches),
            "recommendation": (
                "Active scope mastered and final mixed assessment passed! "
                + (
                    f"Remaining branches: {', '.join(others)}."
                    if others
                    else "Run 'summary' for weakest areas and spaced-review plan."
                )
                + slipped_note
                + then_and_now
            ),
            "reply": CLOSING_REPLY,
        }

    if session.phase == "final_assessment":
        return _next_final_assessment_action(session)

    return _next_teaching_action(session, now, open_mcs)
