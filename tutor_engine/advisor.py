"""Pedagogical next-action advisor, skepticism calibration, and fragility analytics."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .assessment import missing_promotion_requirements
from .cards.audio import tts_status
from .cards.signals import course_card_signals, triage_card_ids
from .curriculum import facet_coverage_summary, select_default_focus, unmet_prereqs
from .graph import suggest_diagnostic_node, weakest_ancestor_for_remediation
from .language_plan import plan_summary, resolve_course_lang
from .models import LEVEL_LABELS, STRATEGY_PLAYBOOKS, Misconception, Session
from .spaced_review import due_reviews


INTERRUPT_PRIORITY = (
    "TTS_SETUP_REQUIRED",
    "CARD_TRIAGE",
    "LISTEN_DUE",
    "PLAN_MISSING",
    "SCENE_DUE",
    "PHASE_GATE_READY",
    "LADDERING_ALERT",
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
            pulse = [
                "DIAGNOSTIC ONLY: Do not teach, hint, or explain anything until placement is done.",
                "ONE QUESTION: Ask one question at a time (don't bundle two separate tasks with 'and'); end immediately after '?'.",
                "STRICT GRADING: Vague or partial = 'partial', never 'pass'; never credit unexpressed insight.",
            ]
            if session.strategy == "language":
                pulse.append(
                    "LANGUAGE DIAGNOSTIC: Test listening (blind audio if available) and cold production separately; "
                    "passive text recognition is L1-L2, not L3-L4."
                )
            return pulse
        return None
    if session.phase not in ("teaching", "final_assessment"):
        return None
    if len(session.checks) == 0 or (session.turn > 0 and session.turn % 3 == 0):
        pulse = [
            "SOCRATIC METHOD: teach primarily by asking questions that force the user to reason, predict, and explain — not by lecturing.",
            "ONE QUESTION: Ask one question at a time (don't bundle two separate tasks with 'and'); end immediately after '?'.",
            "ON A MISS: Narrow with a sharper question instead of giving the answer; explain briefly only after 2-3 misses or for underivable material, then re-test fresh.",
            "STRICT GRADING: Vague or partial = 'partial', never 'pass'; never credit unexpressed insight.",
            "EARN LEVELS: Judge holistic competence, don't flatter, and occasionally play devil's advocate on right answers.",
        ]
        if session.strategy == "language":
            pulse.extend([
                "LANGUAGE LOOP: Match target-language floor to stage (A0 >=30%, A1 >=50%, A2+ >=70%); micro-seed at most 3-5 items, test novel recombination, and cap card minting at <=3 per sitting.",
                "AUDIO & ACCURACY: Use `./tutor cards speak` for blind audio before text spoilers; require explicit tone/phonetic markers on typed output; grade L1 calques or missing tones as partial/fail.",
            ])
        return pulse
    return None


def _next_diagnostic_action(session: Session) -> dict[str, Any]:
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
            "discipline_pulse": discipline_pulse(session),
            "recommendation": (
                f"Ask a mixed-assessment question testing '{remaining[0]}' "
                f"(remaining subskills: {len(remaining)}, integrative_passed={fa.integrative_passed})."
            ),
        }
    return {
        "action": "FINAL_INTEGRATIVE_PROBLEM",
        "phase": "final_assessment",
        "integrative_passed": fa.integrative_passed,
        "discipline_pulse": discipline_pulse(session),
        "recommendation": (
            "All individual subskills passed! Pose ONE integrative problem combining 2+ subskills "
            "(log with --kind integrative)."
        ),
    }


def _next_teaching_action(session: Session, now: datetime, open_mcs: list[Misconception]) -> dict[str, Any]:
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
    if not focus_id or focus_id not in active_ids or session.get_subskill(focus_id).level >= session.target_level:
        focus_id = select_default_focus(session)
    assert focus_id is not None
    sub = session.get_subskill(focus_id)
    missing = missing_promotion_requirements(
        sub, mode=session.mode, embodied=session.embodied, strategy=session.strategy
    )
    covered_facets, uncovered_facets = facet_coverage_summary(sub)
    weak_prereqs = unmet_prereqs(session, sub)
    sub_open_mcs = [m for m in open_mcs if m.subskill_id == sub.id]
    sub_theses = [t for t in session.theses if t.subskill_id == sub.id and t.status == "active"]
    skep_tier, skep_guidance = skepticism_tier(sub.level, session.mode, session.difficulty)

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
        if session.strategy == "language":
            move += " Consider minting 1 targeted contrast/audio card (`./tutor cards add --misconception ... --origin-wrong ...`) if this error recurs."
        elif session.embodied:
            move += " If a recurring behavioral/technique trigger keeps firing, consider minting 1 Trigger -> Micro-Protocol card (`./tutor cards add --tag cue`)."
        elif session.mode == "open":
            move += " If a key causal mechanism or rival crux keeps slipping, consider minting 1 `contrast` card (`./tutor cards add --kind contrast`)."
        else:
            move += " If this flaw keeps recurring, consider minting 1 targeted boundary-case or `contrast` card (`./tutor cards add --misconception ... --origin-wrong ...`)."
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
            move += " Consider raising ONE high-leverage counter-example (comparative, not trivia) to test conviction."
        else:
            move += " Consider playing devil's advocate ('are you sure? what about X?') to test conviction."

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
        "discipline_pulse": discipline_pulse(session),
        "recommendation": move,
    }


def next_action(
    session: Session,
    now: Optional[datetime] = None,
    *,
    state_dir: Optional[Path | str] = None,
) -> dict[str, Any]:
    """Compute the single highest-value next pedagogical move for the tutor."""
    now = now or datetime.now(timezone.utc)
    open_mcs = [m for m in session.misconceptions if m.status == "open"]

    if session.phase == "diagnostic":
        plan = _next_diagnostic_action(session)
    elif session.phase == "completed":
        other_branches = [
            bid for bid in session.branches if bid not in session.completed_branches and bid != session.active_branch
        ]
        plan = {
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
    elif session.phase == "final_assessment":
        plan = _next_final_assessment_action(session)
    else:
        plan = _next_teaching_action(session, now, open_mcs)

    if session.strategy:
        plan["strategy"] = session.strategy
        playbook = STRATEGY_PLAYBOOKS.get(session.strategy)
        if playbook:
            plan["playbook"] = playbook

    # At most one interrupt banner reaches the recommendation; structured keys always carry every signal.
    interrupts: dict[str, str] = {}

    # Read-only flashcard triage, known-chunk, and language audio-receipt signals (NEVER mutates Session levels)
    card_signals = course_card_signals(state_dir, session, now=now) if state_dir is not None else None
    if card_signals:
        plan["cards"] = card_signals
        if session.phase == "teaching" and card_signals["triage_recommended"]:
            ids = triage_card_ids(card_signals)
            plan["card_triage"] = ids
            unreadable = [c for c in card_signals.get("incomplete", []) if "unreadable_front" in c.get("missing", [])]
            counts = ", ".join(
                f"{len(items)} {label}"
                for items, label in (
                    (card_signals["flagged"], "flagged"),
                    (card_signals["leeches"], "leech(es)"),
                    (card_signals["intraday_stuck"], "stuck today"),
                    (unreadable, "unreadable front(s)"),
                )
                if items
            )
            interrupts["CARD_TRIAGE"] = (
                f"CARD_TRIAGE: {counts} "
                f"({', '.join(ids)}) — run './tutor cards inbox {session.slug}' to diagnose/edit/split."
            )
        if session.phase == "teaching" and (card_signals["scene"] or {}).get("due"):
            interrupts["SCENE_DUE"] = (
                "SCENE_DUE: no unheard conversation is waiting — write one from KNOWN CHUNKS with "
                f"'./tutor cards scene {session.slug} --file -' to follow their next review."
            )
    if session.language_plan:
        lp = plan_summary(session, card_signals=card_signals, now=now)
        if lp:
            plan["language_plan"] = lp
            gate = lp.get("gate")
            if gate and gate.get("ready") and gate.get("next_phase"):
                interrupts["PHASE_GATE_READY"] = (
                    f"PHASE_GATE_READY: {gate['phase']} -> {gate['next_phase']} criteria met — "
                    f"run './tutor plan {session.slug} --advance-phase'."
                )
            if lp.get("laddering_alert"):
                interrupts["LADDERING_ALERT"] = lp["laddering_alert"]
    if state_dir is not None:
        if session.strategy == "language":
            lang = resolve_course_lang(session)
            tinfo = tts_status(state_dir, lang=lang)
            if tinfo["needs_onboarding"]:
                plan["tts_setup_required"] = tinfo
                interrupts["TTS_SETUP_REQUIRED"] = tinfo["onboarding_guidance"]
        if session.strategy == "language" and session.phase == "teaching" and not session.language_plan:
            interrupts["PLAN_MISSING"] = (
                "PLAN_MISSING: no study plan, so card pace and phases are off. Ask for a goal and minutes a day, then run "
                f"'./tutor plan {session.slug} --goal full_plan|tutor|deadline|maintain --minutes 15|30|60'."
            )
        if session.strategy == "language" and session.phase == "teaching" and session.turn >= 4:
            last_speak = (card_signals or {}).get("last_speak_turn")
            turns_without_audio = session.turn if last_speak is None else max(0, session.turn - int(last_speak))
            if turns_without_audio >= 4:
                plan["listen_due"] = True
                interrupts["LISTEN_DUE"] = (
                    f"LISTEN_DUE: {turns_without_audio} turns without a blind audio clip — "
                    f"generate one now via './tutor cards speak {session.slug} --text \"...\" --lang {lang}' before showing text."
                )
    top = next((interrupts[k] for k in INTERRUPT_PRIORITY if k in interrupts), None)
    if top:
        plan["recommendation"] += f" {top}"
    return plan
