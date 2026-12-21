"""Unit tests verifying every SKILL.md evaluation, spaced-review, and mastery invariant."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tutor_engine.graph import (
    ancestors,
    descendants,
    encompassing_flows,
    frontier_classification,
    reverse_encompassing_flows,
    suggest_diagnostic_node,
    topological_layers,
    validate_dag,
)
from tutor_engine.models import Session, Subskill, utc_now_iso
from tutor_engine.renderer import render_skill_map
from tutor_engine.rules import (
    add_facet,
    add_misconception,
    add_prereq,
    add_thesis,
    apply_diagnostic_placement,
    apply_user_requested_override,
    calibration_stats,
    due_reviews,
    facet_coverage_summary,
    next_action,
    promote_subskill,
    record_check,
    record_diagnostic_question,
    record_explanation,
    remove_encompass,
    remove_prereq,
    remove_subskill,
    resolve_misconception,
    select_default_focus,
    set_encompass,
    set_focus,
    skepticism_tier,
    start_final_assessment,
    update_thesis,
)


def make_session(target_level: int = 4) -> Session:
    now = utc_now_iso()
    return Session(
        slug="test-topic",
        topic="Test Topic",
        created_at=now,
        updated_at=now,
        target_level=target_level,
        subskills=[
            Subskill(id="s1", name="Subskill A"),
            Subskill(id="s2", name="Subskill B"),
            Subskill(id="s3", name="Subskill C"),
        ],
    )


class TestSocraticRules(unittest.TestCase):
    def test_diagnostic_required_before_checks(self) -> None:
        s = make_session()
        with self.assertRaises(ValueError):
            record_check(s, "s1", outcome="pass")

        record_diagnostic_question(s, "s1", "pass", "knew basics", "easy")
        record_diagnostic_question(s, "s2", "partial", "shaky", "medium")
        record_diagnostic_question(s, "s3", "fail", "missed edge case", "hard")
        apply_diagnostic_placement(s, {"s1": 3, "s2": 1, "s3": 0})
        self.assertEqual(s.phase, "teaching")
        self.assertEqual(s.current_focus, "s3")  # lowest level selected first

    def test_promotion_requires_two_independent_and_one_unprompted(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 2, "s2": 4, "s3": 4}, focus_id="s1")

        # Two prompted passes must NOT satisfy the floor
        r1 = record_check(s, "s1", outcome="pass", kind="apply", recall="prompted")
        self.assertFalse(r1.level_changed)
        r2 = record_check(s, "s1", outcome="pass", kind="apply", recall="prompted")
        self.assertFalse(r2.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="too early")

        # Adding 1 unprompted pass marks eligible with DO NOT RUBBER-STAMP, does NOT auto-promote
        r3 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertFalse(r3.level_changed)
        self.assertTrue(any("DO NOT RUBBER-STAMP" in g for g in r3.guidance))
        self.assertEqual(s.get_subskill("s1").level, 2)

        # Empty reason is refused; explicit tutor judgment call promotes 2 -> 3
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="   ")
        promo = promote_subskill(s, "s1", reason="Demonstrated full level-3 capability across subskill")
        self.assertEqual(promo["new_level"], 3)
        self.assertEqual(s.get_subskill("s1").level, 3)

    def test_level4_requires_two_unprompted_and_retry_after_nudge_is_prompted(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 3, "s2": 4, "s3": 4}, focus_id="s1")

        # Partial followed immediately by pass -> auto-downgraded to 'prompted'
        record_check(s, "s1", outcome="partial", kind="apply", recall="unprompted")
        r_retry = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertTrue(r_retry.check.auto_adjusted_recall)
        self.assertEqual(r_retry.check.recall, "prompted")

        # One clean unprompted pass (now 1 prompted + 1 unprompted) is NOT enough for L4!
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="only 1 unprompted pass so far")

        # Second clean unprompted pass satisfies L4 floor
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted")
        promo = promote_subskill(s, "s1", reason="Two clean first-try unprompted solves across subskill")
        self.assertEqual(promo["new_level"], 4)

    def test_facets_tracking_and_judgment_surface(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 3, "s2": 4, "s3": 4}, focus_id="s1")
        add_facet(s, "s1", "f1", "First facet")
        add_facet(s, "s1", "f2", "Second facet")
        add_facet(s, "s1", "f3", "Third facet")

        # Prompted pass does NOT mark facet covered
        record_check(s, "s1", outcome="pass", kind="apply", recall="prompted", facet="f1")
        cov, unc = facet_coverage_summary(s.get_subskill("s1"))
        self.assertEqual(cov, [])
        self.assertEqual(unc, ["f1", "f2", "f3"])

        # Two unprompted passes on f1 -> marks f1 covered and surfaces f2, f3 as UNCOVERED in eligibility
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted", facet="f1")
        r = record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted", facet="f1")
        self.assertTrue(any("UNCOVERED=[f2, f3]" in g for g in r.guidance))

        # next_action surfaces uncovered facets cleanly
        plan = next_action(s)
        self.assertEqual(plan["covered_facets"], ["f1"])
        self.assertEqual(plan["uncovered_facets"], ["f2", "f3"])

    def test_partial_is_never_a_pass_and_caving_under_da_blocks_promotion(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 2, "s2": 4, "s3": 4}, focus_id="s1")

        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        r_partial = record_check(s, "s1", outcome="partial", kind="apply", recall="unprompted")
        self.assertFalse(r_partial.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)

        r_cave = record_check(
            s, "s1", outcome="pass", kind="apply", recall="unprompted", devil_advocate="caved"
        )
        self.assertFalse(r_cave.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)
        self.assertEqual(s.get_subskill("s1").devil_advocate_caved, 1)

    def test_anti_parroting_guard_downgrades_immediate_unprompted(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 2, "s2": 4, "s3": 4}, focus_id="s1")

        record_explanation(s, "s1", note="Explained invariant", reason="user_override")
        r1 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertTrue(r1.check.auto_adjusted_recall)
        self.assertEqual(r1.check.recall, "post_explanation")

        # Next turn still within 2 turns -> also downgraded -> still cannot promote
        r2 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertTrue(r2.check.auto_adjusted_recall)
        self.assertEqual(s.get_subskill("s1").level, 2)

        # Turn 3 after explanation -> now genuine unprompted recall allowed -> promotes via explicit promote_subskill!
        r3 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertFalse(r3.check.auto_adjusted_recall)
        self.assertFalse(r3.level_changed)
        promo = promote_subskill(s, "s1", reason="Unprompted transfer after delay")
        self.assertEqual(promo["new_level"], 3)
        self.assertEqual(s.get_subskill("s1").level, 3)

    def test_level_5_requires_edge_or_adversarial_and_teach_back(self) -> None:
        s = make_session(target_level=5)
        apply_diagnostic_placement(s, {"s1": 4, "s2": 5, "s3": 5}, focus_id="s1")

        # Two normal apply passes must NOT reach level 5
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted")
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="missing edge and teach_back")

        # Edge case pass alone is still missing teach_back
        record_check(s, "s1", outcome="pass", kind="edge_case", recall="unprompted")
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="missing teach_back")

        # Adding teach_back unlocks 5/5!
        record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted")
        promo = promote_subskill(s, "s1", reason="Handled edge case and delivered clear teach-back")
        self.assertEqual(promo["new_level"], 5)
        self.assertEqual(s.get_subskill("s1").level, 5)

    def test_spaced_review_scheduling_and_lapse_demotion(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 4, "s2": 2, "s3": 2}, focus_id="s2")

        # Untaught diagnostic-placed L2 subskill (s3) must NOT interrupt early teaching!
        for _ in range(7):
            record_check(s, "s2", outcome="fail", kind="apply", recall="unprompted")
        due_early = [d["subskill_id"] for d in due_reviews(s)]
        self.assertNotIn("s3", due_early)

        # Once s1 (L4, stage 1 -> threshold 12 turns) has >= 12 turns elapsed, it becomes due
        for _ in range(5):
            record_check(s, "s2", outcome="fail", kind="apply", recall="unprompted")

        due = due_reviews(s)
        due_ids = [d["subskill_id"] for d in due]
        self.assertIn("s1", due_ids)

        plan = next_action(s)
        self.assertEqual(plan["action"], "STEALTH_REVIEW")
        self.assertEqual(plan["subskill_id"], "s1")

        # Failing the spaced review lowers s1 from 4 -> 3 and pulls focus to s1
        res = record_check(s, "s1", outcome="fail", kind="recall", recall="unprompted", is_review=True)
        self.assertTrue(res.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 3)
        self.assertEqual(s.get_subskill("s1").lapses, 1)
        self.assertEqual(s.current_focus, "s1")

    def test_time_based_spaced_review_due_after_days(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 3, "s2": 2, "s3": 2}, focus_id="s2")
        future = datetime.now(timezone.utc) + timedelta(days=5)
        due = due_reviews(s, now=future)
        self.assertTrue(any(d["subskill_id"] == "s1" for d in due))

    def test_final_assessment_fail_returns_to_loop_and_pass_completes(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 4, "s2": 4, "s3": 3}, focus_id="s3")

        # Cannot start final assessment while s3 < 4
        with self.assertRaises(ValueError):
            start_final_assessment(s)

        # Promote s3 to 4
        record_check(s, "s3", outcome="pass", kind="predict", recall="unprompted")
        record_check(s, "s3", outcome="pass", kind="apply", recall="unprompted")
        promote_subskill(s, "s3", reason="Two clean unprompted passes on s3")
        self.assertEqual(s.get_subskill("s3").level, 4)
        self.assertEqual(next_action(s)["action"], "START_FINAL_ASSESSMENT")

        start_final_assessment(s)
        self.assertEqual(s.phase, "final_assessment")

        # Fail s2 during final -> drops s2 to 3 and returns to teaching loop!
        r_fail = record_check(s, "s2", outcome="fail", kind="apply", recall="unprompted")
        self.assertTrue(r_fail.phase_changed)
        self.assertEqual(s.phase, "teaching")
        self.assertEqual(s.get_subskill("s2").level, 3)
        self.assertEqual(s.current_focus, "s2")

        # Re-earn s2 to 4 (first pass after fail is downgraded to prompted, so needs 2 clean unprompted after!)
        record_check(s, "s2", outcome="pass", kind="flaw_find", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="predict", recall="unprompted")
        promote_subskill(s, "s2", reason="Re-earned s2 cleanly with 2 unprompted passes")
        self.assertEqual(s.get_subskill("s2").level, 4)

        # Restart final assessment and pass every subskill + integrative problem
        start_final_assessment(s)
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="predict", recall="unprompted")
        record_check(s, "s3", outcome="pass", kind="explain", recall="unprompted")
        self.assertEqual(s.phase, "final_assessment")  # still needs integrative!
        self.assertEqual(next_action(s)["action"], "FINAL_INTEGRATIVE_PROBLEM")

        r_int = record_check(s, "s1", outcome="pass", kind="integrative", recall="unprompted")
        self.assertTrue(r_int.phase_changed)
        self.assertEqual(s.phase, "completed")

    def test_failed_maintenance_reopens_only_below_target(self) -> None:
        session = make_session()
        apply_diagnostic_placement(session, {"s1": 5, "s2": 4, "s3": 4})
        start_final_assessment(session)
        for sid in ("s1", "s2", "s3"):
            record_check(session, sid, "pass")
        record_check(session, "s1", "pass", kind="integrative")
        self.assertEqual(session.phase, "completed")
        record_check(session, "s1", "fail", is_review=True)
        self.assertEqual(session.phase, "completed")
        result = record_check(session, "s1", "fail", is_review=True)
        self.assertTrue(result.phase_changed)
        self.assertEqual(session.phase, "teaching")
        self.assertEqual(session.current_focus, "s1")
        self.assertEqual(next_action(session)["action"], "TEACH_FOCUS")

    def test_early_assessment_cannot_complete_below_target(self) -> None:
        session = make_session()
        apply_diagnostic_placement(session, {"s1": 4, "s2": 4, "s3": 3})
        start_final_assessment(session, force=True)
        for sid in ("s1", "s2", "s3"):
            record_check(session, sid, "pass")
        record_check(session, "s1", "pass", kind="integrative")
        self.assertEqual(session.phase, "teaching")
        self.assertFalse(session.final_assessment.active)
        self.assertEqual(session.current_focus, "s3")

    def test_invalid_placement_batch_leaves_session_unchanged(self) -> None:
        session = make_session()
        original = session.to_dict()
        with self.assertRaises(ValueError):
            apply_diagnostic_placement(session, {"s1": 3, "s2": 8})
        self.assertEqual(session.to_dict(), original)

    def test_calibration_and_misconceptions_and_skill_map(self) -> None:
        s = make_session()
        apply_diagnostic_placement(s, {"s1": 4, "s2": 3, "s3": 1}, focus_id="s2")
        mc = add_misconception(s, "s2", "Confused variance with covariance")
        record_check(s, "s2", outcome="fail", kind="predict", confidence=0.9)
        record_check(s, "s2", outcome="pass", kind="apply", confidence=0.8)
        resolve_misconception(s, mc.id, note="Derived Cov(X,Y) correctly")

        cal = calibration_stats(s)
        self.assertEqual(cal["count"], 2)
        self.assertEqual(cal["overconfident_misses"], 1)
        self.assertAlmostEqual(cal["brier_score"], (0.9**2 + 0.2**2) / 2, places=4)

        rendered = render_skill_map(s)
        self.assertIn("████████░░", rendered)
        self.assertIn("<- current focus", rendered)
        self.assertIn("* independent", rendered)

    def test_open_mode_level_gated_skepticism_and_anti_orthodoxy(self) -> None:
        s = make_session(target_level=5)
        s.mode = "open"
        apply_diagnostic_placement(s, {"s1": 1, "s2": 3, "s3": 4}, focus_id="s1")

        # L1 -> skepticism tier must be 'none' and devil's advocate suppressed
        record_check(s, "s1", outcome="pass", kind="explain", recall="unprompted")
        plan_l1 = next_action(s)
        self.assertEqual(plan_l1["skepticism_tier"], "none")
        self.assertFalse(plan_l1["suggest_devil_advocate"])

        # Non-pass without --flaw in open mode emits anti-orthodoxy reminder
        r_no_flaw = record_check(s, "s1", outcome="partial", kind="explain")
        self.assertTrue(any("ANTI-ORTHODOXY" in g for g in r_no_flaw.guidance))

        # Non-pass WITH valid --flaw does not warn and stores flaw
        r_with_flaw = record_check(s, "s1", outcome="fail", kind="explain", flaw="factual_error")
        self.assertEqual(r_with_flaw.check.flaw, "factual_error")
        self.assertFalse(any("ANTI-ORTHODOXY" in g for g in r_with_flaw.guidance))

        # Verify skepticism tiers across levels
        self.assertEqual(skepticism_tier(2, "open", "normal")[0], "none")
        self.assertEqual(skepticism_tier(3, "open", "normal")[0], "light")
        self.assertEqual(skepticism_tier(4, "open", "normal")[0], "proportionate")
        self.assertEqual(skepticism_tier(5, "open", "normal")[0], "deep")
        self.assertEqual(skepticism_tier(2, "open", "harder")[0], "deep")

    def test_open_mode_level5_and_thesis_stealth_review(self) -> None:
        s = make_session(target_level=5)
        s.mode = "open"
        apply_diagnostic_placement(s, {"s1": 4, "s2": 2, "s3": 1}, focus_id="s1")

        th = add_thesis(
            s,
            "s1",
            "Client armies mattered more than Gracchi street violence",
            confidence=0.7,
            crux="Whether pre-Marian legions already followed generals over the Senate",
        )
        update_thesis(s, th.id, confidence=0.6, note="Updated slightly after reading Gruen")
        self.assertEqual(len(th.history), 1)
        self.assertAlmostEqual(th.confidence or 0.0, 0.6)

        # Open mode Level 5 unlocked via steelman + crux + explicit promote
        record_check(s, "s1", outcome="pass", kind="steelman", recall="unprompted")
        self.assertEqual(s.get_subskill("s1").level, 4)
        record_check(s, "s1", outcome="pass", kind="crux", recall="unprompted")
        promote_subskill(s, "s1", reason="Steelman + falsifying crux demonstrated")
        self.assertEqual(s.get_subskill("s1").level, 5)

        # Advance focus turns on s2 so s1 (taught, L5 -> stage 1, threshold 12 turns) becomes due and surfaces thesis
        s.current_focus = "s2"
        for _ in range(12):
            record_check(s, "s2", outcome="fail", kind="explain", flaw="handwavy_mechanism")
        plan = next_action(s)
        self.assertEqual(plan["action"], "STEALTH_REVIEW")
        self.assertEqual(plan["subskill_id"], "s1")
        self.assertIn("Client armies mattered", plan["recommendation"])

    def test_consensus_topic_level5_via_source_critique_and_teach_back(self) -> None:
        s = make_session(target_level=5)
        s.mode = "open"
        apply_diagnostic_placement(s, {"s1": 4, "s2": 4, "s3": 4}, focus_id="s1")

        # On overwhelming-consensus topics, source_critique + teach_back reaches L5 without fake both-sidesism
        record_check(s, "s1", outcome="pass", kind="source_critique", recall="unprompted")
        self.assertEqual(s.get_subskill("s1").level, 4)
        record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted")
        promote_subskill(s, "s1", reason="Grounded consensus in independent evidence and taught it clearly")
        self.assertEqual(s.get_subskill("s1").level, 5)

    def test_user_requested_override_requires_flag_and_logs_audit(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 1, "s2": 2, "s3": 4}, focus_id="s1")

        # Refused without requested_by_user=True
        with self.assertRaises(ValueError):
            apply_user_requested_override(
                s, action="level", requested_by_user=False, reason="tutor felt nice", subskill_id="s1", new_level=4
            )
        self.assertEqual(s.get_subskill("s1").level, 1)

        # Succeeds with requested_by_user=True, updates focus, and records audit entry
        ovr = apply_user_requested_override(
            s,
            action="level",
            requested_by_user=True,
            reason="User requested bumping s1 to 4 to skip basics",
            subskill_id="s1",
            new_level=4,
        )
        self.assertEqual(ovr["id"], "ovr-001")
        self.assertEqual(s.get_subskill("s1").level, 4)
        self.assertEqual(s.current_focus, "s2")
        self.assertEqual(len(s.overrides), 1)

    def test_prereq_dag_frontier_focus_and_unmet_warning(self) -> None:
        s = make_session(target_level=4)
        s.get_subskill("s2").prereqs = ["s1"]
        s.get_subskill("s3").prereqs = ["s2"]

        # s1=2 (root), s2=1 (depends on s1), s3=0 (depends on s2) -> frontier MUST pick s1 first, not s3!
        apply_diagnostic_placement(s, {"s1": 2, "s2": 1, "s3": 0})
        self.assertEqual(s.current_focus, "s1")

        # If learner manually overrides focus onto s3, next_action warns about unmet prereq s2
        s.current_focus = "s3"
        plan = next_action(s)
        self.assertEqual([p["id"] for p in plan["unmet_prereqs"]], ["s2"])
        self.assertIn("prerequisite(s)", plan["recommendation"])

        # Once s1 reaches 3/5, s2 unlocks on the frontier (and s3 stays behind s2)
        s.get_subskill("s1").level = 3
        self.assertEqual(select_default_focus(s), "s2")

    def test_periodic_discipline_pulse_and_holistic_pre_promote_audit(self) -> None:
        # Diagnostic phase: fires immediately at 0 probes (right after init), silent on 1-2, fires again at 3
        s_diag = make_session(target_level=4)
        diag_pulse = next_action(s_diag)["discipline_pulse"]
        self.assertIsNotNone(diag_pulse)
        self.assertTrue(any("DIAGNOSTIC ONLY" in line for line in diag_pulse))
        self.assertTrue(any("ONE QUESTION" in line for line in diag_pulse))
        record_diagnostic_question(s_diag, "s1", "pass", "solid", "easy")
        self.assertIsNone(next_action(s_diag)["discipline_pulse"])
        record_diagnostic_question(s_diag, "s2", "partial", "mixed", "medium")
        self.assertIsNone(next_action(s_diag)["discipline_pulse"])
        record_diagnostic_question(s_diag, "s3", "fail", "missed", "hard")
        self.assertIsNotNone(next_action(s_diag)["discipline_pulse"])

        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 2, "s2": 4, "s3": 4}, focus_id="s1")

        # Turn 0 with 0 checks -> fires initial teaching discipline pulse
        self.assertTrue(next_action(s)["discipline_pulse"])

        # Turn 1 -> silent (avoids banner blindness)
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertIsNone(next_action(s)["discipline_pulse"])

        # Turn 2 -> still silent, AND emits holistic PRE-PROMOTE AUDIT with evidence trail
        r2 = record_check(s, "s1", outcome="pass", kind="explain", recall="unprompted")
        self.assertIsNone(next_action(s)["discipline_pulse"])
        self.assertTrue(any("PRE-PROMOTE AUDIT" in g and "overall demonstrated competence" in g for g in r2.guidance))
        self.assertTrue(any("t1 apply(unprompted)" in g for g in r2.guidance))

        # Turn 3 (turn % 3 == 0) -> periodic anti-drift pulse fires again!
        record_check(s, "s1", outcome="partial", kind="explain", recall="unprompted")
        pulse = next_action(s)["discipline_pulse"]
        self.assertIsNotNone(pulse)
        self.assertEqual(
            pulse[0],
            "SOCRATIC METHOD: teach primarily by asking questions that force the user to reason, predict, and explain — not by lecturing.",
        )
        self.assertTrue(any("STRICT GRADING" in line for line in pulse))

    def test_scaffold_recall_and_foundational_build_mode(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 1, "s2": 4, "s3": 4}, focus_id="s1")

        # L0-L1 triggers Foundational Build Mode in next_action
        plan = next_action(s)
        self.assertIn("FOUNDATIONAL BUILD (L0-L1)", plan["recommendation"])
        self.assertIn("--recall scaffold", plan["recommendation"])

        # Scaffold stepping stones log turns without inflating evidence_since_level, tallies, or failure streaks
        r1 = record_check(s, "s1", outcome="pass", kind="predict", recall="scaffold", note="stepping stone 1")
        r2 = record_check(s, "s1", outcome="pass", kind="explain", recall="scaffold", note="stepping stone 2")
        r3 = record_check(s, "s1", outcome="fail", kind="predict", recall="scaffold", note="exploring intuition")
        self.assertEqual(s.turn, 3)
        sub = s.get_subskill("s1")
        self.assertEqual(len(sub.evidence_since_level), 0)
        self.assertEqual(sub.total_passes, 0)
        self.assertEqual(sub.total_fails, 0)
        self.assertEqual(sub.consecutive_failures, 0)
        self.assertTrue(any("SCAFFOLD step logged" in g for g in r1.guidance))
        self.assertFalse(r2.level_changed)
        self.assertFalse(r3.level_changed)
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="scaffold passes must never satisfy promotion floor")

        # Devil's advocate must NOT be suggested at L0-L1 or right after a scaffold pass (even on turn % 3 == 0)
        s.turn = 6
        record_check(s, "s1", outcome="pass", kind="predict", recall="scaffold", note="stepping stone")
        self.assertFalse(next_action(s)["suggest_devil_advocate"])
        s.turn = 8
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted", note="first cold pass at L1")
        self.assertFalse(next_action(s)["suggest_devil_advocate"])

        # Scaffold is disallowed on spaced reviews and final assessment
        with self.assertRaises(ValueError):
            record_check(s, "s2", outcome="pass", kind="recall", recall="scaffold", is_review=True)

        # Once subskill reaches L2+, next_action leaves Foundational Build Mode for standard testing
        sub.level = 2
        plan_l2 = next_action(s)
        self.assertNotIn("FOUNDATIONAL BUILD (L0-L1)", plan_l2["recommendation"])
        self.assertIn("predict-outcome", plan_l2["recommendation"])

    def test_dag_validation_cycle_guard_and_prereq_wiring(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")
        validate_dag(s.subskills)
        self.assertEqual(ancestors(s, "s3"), {"s2": 1, "s1": 2})
        self.assertEqual(descendants(s, "s1"), {"s2": 1, "s3": 2})

        # Self-cycle and transitive cycle must be rejected cleanly without mutating prereqs
        with self.assertRaises(ValueError):
            add_prereq(s, "s1", "s1")
        with self.assertRaises(ValueError):
            add_prereq(s, "s1", "s3")
        self.assertEqual(s.get_subskill("s1").prereqs, [])

        # Topological layers and frontier classification
        layers = topological_layers(s)
        self.assertEqual([[n.id for n in layer] for layer in layers], [["s1"], ["s2"], ["s3"]])
        apply_diagnostic_placement(s, {"s1": 4, "s2": 2, "s3": 0})
        self.assertEqual(
            frontier_classification(s),
            {"s1": "mastered", "s2": "frontier", "s3": "locked"},
        )

        # Removing prereq & removing subskill cleans up dangling edges
        remove_prereq(s, "s3", "s2")
        self.assertEqual(s.get_subskill("s3").prereqs, [])
        remove_subskill(s, "s1")
        self.assertEqual(s.get_subskill("s2").prereqs, [])

    def test_graph_guided_diagnostic_and_targeted_remediation(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")

        # Initial diagnostic pick should be the midpoint (s2) for minimax DAG split
        pick1 = suggest_diagnostic_node(s)
        self.assertIsNotNone(pick1)
        self.assertEqual(pick1["subskill_id"], "s2")
        plan1 = next_action(s)
        self.assertEqual(plan1["suggested_subskill_id"], "s2")

        # Passing s2 infers s1 as soft-known, so next pick steps UP to s3
        record_diagnostic_question(s, "s2", "pass", "solid on middle layer", "medium")
        pick2 = suggest_diagnostic_node(s)
        self.assertEqual(pick2["subskill_id"], "s3")
        self.assertIn("s1", pick2["inferred_known_ids"])

        # Now test fail propagation: on a fresh session, failing s2 infers s3 unknown -> steps DOWN to s1
        s2 = make_session(target_level=4)
        add_prereq(s2, "s2", "s1")
        add_prereq(s2, "s3", "s2")
        record_diagnostic_question(s2, "s2", "fail", "missed middle layer", "medium")
        pick_down = suggest_diagnostic_node(s2)
        self.assertEqual(pick_down["subskill_id"], "s1")
        self.assertIn("s3", pick_down["inferred_unknown_ids"])

        # Targeted remediation: 2 consecutive misses on s3 suggests pinpoint check on weakest ancestor (s2 at 3/5 vs s1 at 4/5)
        apply_diagnostic_placement(s, {"s1": 4, "s2": 3, "s3": 2}, focus_id="s3")
        record_check(s, "s3", outcome="fail", kind="apply", recall="unprompted")
        record_check(s, "s3", outcome="fail", kind="apply", recall="unprompted")
        plan_rem = next_action(s)
        self.assertEqual(s.current_focus, "s3")  # non-hijacking!
        self.assertIsNotNone(plan_rem["remediation_candidate"])
        self.assertEqual(plan_rem["remediation_candidate"]["subskill_id"], "s2")
        self.assertIn("Targeted remediation check", plan_rem["recommendation"])

    def test_diagnostic_plus_minus_conflict_detection(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")

        # Pass s3 (+1 to s3, s2, s1) then fail s1 (-1 to s1, s2, s3) -> s2 has +1/-1 untested conflict!
        record_diagnostic_question(s, "s3", "pass", "passed advanced node", "hard")
        record_diagnostic_question(s, "s1", "fail", "missed root prereq", "easy")
        pick = suggest_diagnostic_node(s)
        self.assertIsNotNone(pick)
        self.assertEqual(pick["subskill_id"], "s2")
        self.assertIn("s2", pick["conflicts"])
        self.assertEqual(pick["balances"]["s2"], 0)
        plan = next_action(s)
        self.assertIn("Prereq-postreq conflict", plan["recommendation"])

    def test_fire_bidirectional_encompassings_discount_and_knockout_compression(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")
        # Full trunk s3 -> s2 (1.0), partial s2 -> s1 (0.5) => s3 -> s1 flow = 0.5
        set_encompass(s, "s3", "s2", 1.0)
        self.assertEqual(encompassing_flows(s, "s3"), {"s2": 1.0, "s1": 0.5})
        self.assertEqual(reverse_encompassing_flows(s, "s1"), {"s2": 0.5, "s3": 0.5})

        # Explicit 0.0 weight blocks credit on conceptual-only prereq
        set_encompass(s, "s2", "s1", 0.0)
        self.assertEqual(encompassing_flows(s, "s2"), {})
        remove_encompass(s, "s2", "s1")  # reverts to default 0.5
        self.assertEqual(encompassing_flows(s, "s2"), {"s1": 0.5})

        apply_diagnostic_placement(s, {"s1": 4, "s2": 4, "s3": 3}, focus_id="s3")

        # Early-repetition discount: s2 was just reviewed at turn 0, so a pass on s3 at turn 1 discounts credit (< 1.0)
        r_early = record_check(s, "s3", outcome="pass", kind="apply", recall="unprompted")
        self.assertLess(s.get_subskill("s2").implicit_review_credit, 0.5)
        self.assertEqual(s.get_subskill("s2").last_reviewed_turn, 0)
        self.assertFalse(any("FIRe: implicit review refreshed" in g for g in r_early.guidance))

        # Advance turn so s2 & s1 are overdue -> Spaced Repetition Compression ranks s2 ABOVE s1 (knockout!)
        s.turn = 14
        due = due_reviews(s)
        due_ids = [d["subskill_id"] for d in due]
        self.assertEqual(due_ids[0], "s2")
        self.assertIn("s1", due[0]["knockout_targets"])

        # Passing s3 now (past due) grants full 1.0 discounted credit -> refreshes s2's timer without jumping review_stage!
        old_stage = s.get_subskill("s2").review_stage
        r_due = record_check(s, "s3", outcome="pass", kind="predict", recall="unprompted")
        self.assertTrue(any("FIRe: implicit review refreshed s2" in g for g in r_due.guidance))
        self.assertEqual(s.get_subskill("s2").last_reviewed_turn, s.turn)
        self.assertEqual(s.get_subskill("s2").review_stage, old_stage)

        # Upward FIRe penalty: failing a review on s1 pushes upward_penalty to s2 and s3
        r_fail = record_check(s, "s1", outcome="fail", kind="recall", recall="unprompted", is_review=True)
        self.assertTrue(any("FIRe: upward penalty propagated" in g for g in r_fail.guidance))
        self.assertGreater(s.get_subskill("s2").upward_penalty, 0.0)
        self.assertGreater(s.get_subskill("s3").upward_penalty, 0.0)

        # Unprompted pass on s2 clears s2's upward_penalty
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(s.get_subskill("s2").upward_penalty, 0.0)

    def test_core_fanout_layering_unlock_and_learning_speed_remediation(self) -> None:
        # s1 is a dead-end leaf, s2 is a core trunk feeding s3 -> equal level L1 must pick s2 over s1!
        s = make_session(target_level=4)
        add_prereq(s, "s3", "s2")
        apply_diagnostic_placement(s, {"s1": 1, "s2": 1, "s3": 0})
        self.assertEqual(s.current_focus, "s2")

        # Promote s2 from 2 -> 3 unlocks s3 and surfaces LAYERING UNLOCKED guidance
        s.get_subskill("s2").level = 2
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="explain", recall="unprompted")
        promo = promote_subskill(s, "s2", reason="Solid level-3 mastery on core trunk")
        self.assertEqual(promo["new_level"], 3)
        self.assertEqual(promo["newly_unlocked"], ["s3"])
        self.assertTrue(any("LAYERING UNLOCKED" in g for g in promo["guidance"]))

        # Learning speed preventative remediation: struggled topic comes due sooner than aced topic at same stage
        s2 = make_session(target_level=4)
        apply_diagnostic_placement(s2, {"s1": 3, "s2": 3, "s3": 1}, focus_id="s3")
        # s1 struggled (1 pass, 3 fails -> acc=0.25 -> speed=0.65 -> stage 1 threshold 12*0.65=8 turns)
        sub1 = s2.get_subskill("s1")
        sub1.total_passes, sub1.total_fails = 1, 3
        # s2 aced cleanly (4 passes, 0 fails -> acc=1.0 -> speed=1.2 -> stage 1 threshold 12*1.2=14 turns)
        sub2 = s2.get_subskill("s2")
        sub2.total_passes, sub2.total_fails = 4, 0

        s2.turn = 9
        due = due_reviews(s2)
        due_ids = [d["subskill_id"] for d in due]
        self.assertIn("s1", due_ids)
        self.assertNotIn("s2", due_ids)
        self.assertEqual(due[0]["learning_speed"], 0.65)

    def test_final_assessment_discipline_pulse_and_unprompted_guard(self) -> None:
        s = make_session(target_level=4)
        apply_diagnostic_placement(s, {"s1": 4, "s2": 4, "s3": 4}, focus_id="s1")
        s.turn = 3  # turn % 3 == 0 so discipline_pulse fires
        start_final_assessment(s)

        plan_q = next_action(s)
        self.assertEqual(plan_q["action"], "FINAL_ASSESSMENT_QUESTION")
        self.assertIsNotNone(plan_q["discipline_pulse"])

        # Spaced review is rejected during final_assessment
        with self.assertRaises(ValueError):
            record_check(s, "s1", outcome="pass", kind="apply", is_review=True)

        # Prompted or post-explanation passes must NOT mark subskill passed in final_assessment
        r_prompted = record_check(s, "s1", outcome="pass", kind="apply", recall="prompted")
        self.assertNotIn("s1", s.final_assessment.passed_subskills)
        self.assertTrue(any("requires unprompted recall" in g for g in r_prompted.guidance))

        record_explanation(s, "s1", note="Clarified corner case")
        r_post_exp = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(r_post_exp.check.recall, "post_explanation")
        self.assertNotIn("s1", s.final_assessment.passed_subskills)

        # Clean unprompted passes advance through remaining skills to FINAL_INTEGRATIVE_PROBLEM
        s.turn += 3
        for sid in ("s1", "s2", "s3"):
            record_check(s, sid, outcome="pass", kind="apply", recall="unprompted")
        s.turn = 12  # turn % 3 == 0
        plan_int = next_action(s)
        self.assertEqual(plan_int["action"], "FINAL_INTEGRATIVE_PROBLEM")
        self.assertIsNotNone(plan_int["discipline_pulse"])

    def test_set_focus_branch_guard_and_override_reopens_completed(self) -> None:
        s = Session(
            slug="branched",
            topic="Branched",
            created_at=utc_now_iso(),
            updated_at=utc_now_iso(),
            phase="completed",
            active_branch="b1",
            branches={"b1": "Branch 1", "b2": "Branch 2"},
            completed_branches=["b1", "b2"],
            subskills=[
                Subskill(id="a", name="A", level=4, branch="b1"),
                Subskill(id="b", name="B", level=4, branch="b2"),
            ],
        )

        # Inactive branch focus is rejected by set_focus, and stale out-of-branch focus is ignored by next_action
        with self.assertRaises(ValueError):
            set_focus(s, "b")

        # Invalid override leaves turn untouched
        prev_turn = s.turn
        with self.assertRaises(KeyError):
            apply_user_requested_override(s, action="level", requested_by_user=True, reason="bad", subskill_id="missing", new_level=2)
        self.assertEqual(s.turn, prev_turn)

        # Lowering a skill in another branch removes it from completed_branches
        apply_user_requested_override(
            s, action="level", requested_by_user=True, reason="forgot b", subskill_id="b", new_level=2
        )
        self.assertEqual(s.completed_branches, ["b1"])
        self.assertEqual(s.phase, "completed")

        # Lowering a skill in the active branch reopens completed -> teaching and focuses it
        apply_user_requested_override(
            s, action="level", requested_by_user=True, reason="forgot a", subskill_id="a", new_level=2
        )
        self.assertEqual(s.phase, "teaching")
        self.assertEqual(s.completed_branches, [])
        self.assertEqual(s.current_focus, "a")

        # Stale out-of-branch current_focus never hijacks next_action
        s.current_focus = "b"
        self.assertEqual(next_action(s)["subskill_id"], "a")

    def test_multiday_fire_credit_and_remove_subskill_cleanup(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        apply_diagnostic_placement(s, {"s1": 3, "s2": 3, "s3": 3}, focus_id="s2")
        s1 = s.get_subskill("s1")
        # 2 days elapsed against stage-1 day_threshold=3 -> 2/3 day progress > 0.15 minimum discount
        two_days_ago = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat()
        s1.last_reviewed_at = two_days_ago
        s1.last_checked_at = two_days_ago
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        self.assertGreater(s1.implicit_review_credit, 0.3)

        # remove_subskill cleans up failed_subskills and stale last_promotion
        start_final_assessment(s, force=True)
        record_check(s, "s3", outcome="fail", kind="apply", recall="unprompted")
        self.assertIn("s3", s.final_assessment.failed_subskills)
        s.last_promotion = {"id": "s1", "from": 2, "to": 3, "turn": s.turn, "unlocked": ["s3"], "at": utc_now_iso()}
        remove_subskill(s, "s3")
        self.assertNotIn("s3", s.final_assessment.failed_subskills)
        self.assertEqual(s.last_promotion["unlocked"], [])
        remove_subskill(s, "s1")
        self.assertIsNone(s.last_promotion)

    def test_embodied_mode_gates_l3_multiday_l4_and_l5_field_reps(self) -> None:
        local_tz = datetime.now().astimezone().tzinfo
        day1_noon = datetime(2026, 12, 10, 12, 0, 0, tzinfo=local_tz).astimezone(timezone.utc).isoformat()
        day1_1pm = datetime(2026, 12, 10, 13, 0, 0, tzinfo=local_tz).astimezone(timezone.utc).isoformat()
        day1_late = datetime(2026, 12, 10, 23, 50, 0, tzinfo=local_tz).astimezone(timezone.utc).isoformat()
        day2_early = datetime(2026, 12, 11, 0, 10, 0, tzinfo=local_tz).astimezone(timezone.utc).isoformat()
        day2_morning = datetime(2026, 12, 11, 8, 30, 0, tzinfo=local_tz).astimezone(timezone.utc).isoformat()

        s = make_session(target_level=5)
        s.mode = "open"
        s.embodied = True
        apply_diagnostic_placement(s, {"s1": 1, "s2": 5, "s3": 5}, focus_id="s1")

        # L1 -> L2: verbal Socratic checks still work normally in embodied mode
        record_check(s, "s1", outcome="pass", kind="explain", recall="unprompted")
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(promote_subskill(s, "s1", reason="Solid L2 mental model")["new_level"], 2)

        # L2 -> L3: pure verbal checks are blocked; needs >=1 --kind exercise field rep
        record_check(s, "s1", outcome="pass", kind="explain", recall="unprompted")
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        with self.assertRaisesRegex(ValueError, "--kind exercise"):
            promote_subskill(s, "s1", reason="verbal only")
        plan = next_action(s)
        self.assertIn("EMBODIED GATE", plan["recommendation"])

        # Caved exercise does not satisfy the L3 field-rep gate
        record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted", devil_advocate="caved")
        with self.assertRaisesRegex(ValueError, "--kind exercise"):
            promote_subskill(s, "s1", reason="caved exercise")

        # One real field rep unlocks L2 -> L3
        record_check(s, "s1", outcome="pass", kind="exercise", recall="prompted")
        self.assertEqual(promote_subskill(s, "s1", reason="Completed and debriefed first real rep")["new_level"], 3)

        # L3 -> L4: 2 unprompted exercises on the SAME local day cannot pass
        with patch("tutor_engine.assessment.utc_now_iso", return_value=day1_noon):
            record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        with patch("tutor_engine.assessment.utc_now_iso", return_value=day1_1pm):
            record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        with self.assertRaisesRegex(ValueError, "distinct days"):
            promote_subskill(s, "s1", reason="same-day cram")
        self.assertIn("different day", next_action(s)["recommendation"])

        # Midnight boundary (23:50 -> 00:10, < 6h apart) also blocked on fresh L3 evidence
        s.get_subskill("s1").evidence_since_level = []
        with patch("tutor_engine.assessment.utc_now_iso", return_value=day1_late):
            record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        with patch("tutor_engine.assessment.utc_now_iso", return_value=day2_early):
            record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        with self.assertRaisesRegex(ValueError, "distinct days"):
            promote_subskill(s, "s1", reason="20-minute midnight boundary")

        # Next morning (08:30, >= 6h later on a distinct local day) unlocks L3 -> L4
        with patch("tutor_engine.assessment.utc_now_iso", return_value=day2_morning):
            record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        self.assertEqual(promote_subskill(s, "s1", reason="Multi-day unprompted field reps")["new_level"], 4)

        # L4 -> L5: adversarial + teach_back without real-world exercise is blocked in embodied mode
        record_check(s, "s1", outcome="pass", kind="adversarial", recall="unprompted", devil_advocate="held")
        record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted")
        with self.assertRaisesRegex(ValueError, "--kind exercise"):
            promote_subskill(s, "s1", reason="verbal L5 only")

        # Adding an unprompted high-load real-world exercise unlocks L4 -> L5
        record_check(s, "s1", outcome="pass", kind="exercise", recall="unprompted")
        self.assertEqual(promote_subskill(s, "s1", reason="High-load field transfer + crucible + teach-back")["new_level"], 5)

    def test_language_strategy_pulse_and_playbook_metadata(self) -> None:
        s = make_session()
        s.strategy = "language"

        diag_plan = next_action(s)
        self.assertEqual(diag_plan["strategy"], "language")
        self.assertIn("language-learning.md", diag_plan["playbook"])
        self.assertTrue(any("LANGUAGE DIAGNOSTIC" in line for line in diag_plan["discipline_pulse"]))

        apply_diagnostic_placement(s, {"s1": 1, "s2": 0, "s3": 0}, focus_id="s1")
        teach_plan = next_action(s)
        self.assertEqual(teach_plan["strategy"], "language")
        self.assertTrue(any("LANGUAGE LOOP" in line for line in teach_plan["discipline_pulse"]))
        self.assertTrue(any("AUDIO & ACCURACY" in line for line in teach_plan["discipline_pulse"]))

        # Plain sessions without a strategy do not receive language pulse lines
        plain = make_session()
        apply_diagnostic_placement(plain, {"s1": 1, "s2": 0, "s3": 0}, focus_id="s1")
        plain_plan = next_action(plain)
        self.assertNotIn("strategy", plain_plan)
        self.assertFalse(any("LANGUAGE" in line for line in plain_plan["discipline_pulse"]))


if __name__ == "__main__":
    unittest.main()
