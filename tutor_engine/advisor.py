"""Pedagogical next-action advisor, skepticism tiers, and fragility analytics."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from .assessment import missing_promotion_requirements
from .curriculum import (
    closing_question,
    facet_coverage_summary,
    only_waiting,
    other_branches,
    select_default_focus,
    unmet_prereqs,
)
from .graph import suggest_diagnostic_node, weakest_ancestor_for_remediation
from .models import LEVEL_LABELS, VALID_OPEN_FLAWS, Misconception, Session, parse_utc_iso
from .spaced_review import SITTING_GAP, due_reviews, has_cold_pass, review_follow_up

REVIEW_EVERY_TURNS = 10

# What the next reply to the learner should look like, by action.
VERDICT = (
    "Say plainly first whether they were right, half right or wrong, and what exactly was missing. "
    "Never move on without a verdict."
)
ONE_QUESTION = "Then ask one question and stop. No second question, no level or logging talk."
TEACHING_REPLY = [
    VERDICT,
    "Give background facts they cannot work out (who, when, what a thing is) as a short concrete scene. "
    "Make them work out the why. Redo any arithmetic, and do not state a tendency as a rule.",
    ONE_QUESTION,
]
REVIEW_REPLY = [VERDICT, "Ask this as part of the conversation. Do not call it a review.", ONE_QUESTION]
MIN_PROBES, MAX_PROBES = 3, 5
DIAGNOSTIC_REPLY = ["Do not teach, hint or correct anything yet.", "Ask one question, then stop."]
FINAL_REPLY = ["Give no hints.", VERDICT, ONE_QUESTION]
CLOSING_REPLY = [VERDICT, "Then tell them in plain words where they stand. No level or logging talk."]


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
        f'--question "<what you asked>" --answer "<their words>" --note "<what it shows>"{extra}{flaw}'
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
        "log_with": f'./tutor destination {session.slug} --answer "<their words>"',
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
        "reply": REVIEW_REPLY,
        "log_with": _check_command(session, sid, extra=" --review"),
        "recommendation": (
            f"Their last answer on '{sid}' was half right. Ask one narrower question aimed at what was missing, "
            "log it, then follow the next action. A miss now counts as a miss on the review."
        ),
    }


def _next_diagnostic_action(session: Session) -> dict[str, Any]:
    active_ids = {s.id for s in session.active_subskills()}
    done = sum(1 for d in session.diagnostic_log if d.get("subskill_id") in active_ids)
    if not session.diagnostic_log and (opening := _destination_action(session)):
        return opening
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
    sid = diag_pick["subskill_id"] if diag_pick else None
    band = diag_pick["suggested_band"] if diag_pick else "medium"
    common = {
        "phase": "diagnostic",
        "diagnostic_count": done,
        "suggested_subskill_id": sid,
        "goal": session.get_subskill(sid).description if sid else "",
        "diagnostic_graph": diag_pick,
        "external_prereqs": list(session.external_prereqs),
        "reply": DIAGNOSTIC_REPLY,
        "log_with": (
            f"./tutor diagnostic-q {session.slug} {sid or '<skill>'} --outcome pass|partial|fail --band {band} "
            '--question "<what you asked>" --answer "<their words>" --summary "<what it shows>"'
        ),
    }
    # Skills with no evidence at all, direct or through their prerequisites.
    unseen = diag_pick["uncertain_ids"] if diag_pick else []
    unseen_note = f" No evidence yet on: {', '.join(unseen)}." if unseen else ""
    if done < MIN_PROBES:
        return {
            "action": "DIAGNOSTIC_QUESTION",
            **common,
            "recommendation": (
                f"Ask diagnostic question #{done + 1} (difficulty: {band}) without teaching. "
                f"Aim at the main idea of the skill, not a detail.{pick_note}{unseen_note} "
                "Stay on the last skill instead if a second look would tell you more."
                f"{conflict_note} Stop immediately after the question.{ext_note}"
            ),
        }
    return {
        "action": "DIAGNOSTIC_OR_PLACE",
        **common,
        "recommendation": (
            f"{done} diagnostic questions logged. Run 'place' to assign initial 0-3 levels and show the skill map"
            + (
                f", or ask 1 more if it would change where they start.{pick_note}{conflict_note}"
                if done < MAX_PROBES
                else "."
            )
            + (f"{unseen_note} If you place now, say those levels are guesses." if unseen else "")
            + ext_note
        ),
    }


def _next_final_assessment_action(session: Session) -> dict[str, Any]:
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
            f"The earliest is {at.astimezone():%A %Y-%m-%d %H:%M}. Offer mixed review ('./tutor review').{branch_note} "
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

    top = _review_to_offer(session, now, focus_id)
    if top:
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

    sub = session.get_subskill(focus_id)
    missing = missing_promotion_requirements(sub, mode=session.mode, embodied=session.embodied)
    covered_facets, uncovered_facets = facet_coverage_summary(sub)
    weak_prereqs = unmet_prereqs(session, sub)
    sub_open_mcs = [m for m in open_mcs if m.subskill_id == sub.id]
    sub_theses = [t for t in session.theses if t.subskill_id == sub.id and t.status == "active"]
    skep_tier, skep_guidance = skepticism_tier(sub.level, session.mode, session.difficulty)

    recent_sub_checks = [c for c in session.checks if c.subskill_id == sub.id and c.mixed != "repair"][-3:]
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

    if missing and sub.level == 3 and not session.embodied and has_cold_pass(sub):
        move += (
            " They have already got this right from memory on a later day. Ask one more question on it from a different angle, "
            "then promote if it is earned."
        )

    if weak_prereqs:
        wp_str = ", ".join(f"{p.id} ({p.level}/5)" for p in weak_prereqs)
        move += f" Note: prerequisite(s) [{wp_str}] are still below 3/5 — watch for foundational gaps or offer to shore them up."

    if session.mode == "open":
        move += f" {skep_guidance}"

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

    if suggest_devil:
        if session.mode == "open":
            move += (
                " On their next right answer, consider raising ONE high-leverage counter-example (comparative, not trivia) "
                "before the verdict. Log it once, after they defend or cave."
            )
        else:
            move += (
                " On their next right answer, consider playing devil's advocate ('are you sure? what about X?') "
                "before the verdict. Log it once, after they defend or cave."
            )

    return {
        "action": "TEACH_FOCUS",
        "phase": "teaching",
        "mode": session.mode,
        "embodied": session.embodied,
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
        "goal": sub.description,
        "reply": TEACHING_REPLY,
        "log_with": _check_command(
            session, sub.id, kind=_teaching_kind(session, sub.level),
            recall="unprompted|prompted|scaffold" if sub.level <= 1 else "unprompted|prompted",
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
