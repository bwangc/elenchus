"""Unit tests verifying every SKILL.md evaluation, spaced-review, and mastery invariant."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from tutor_engine.models import Session, Subskill, utc_now_iso
from tutor_engine.renderer import export_save_block, parse_save_block, render_skill_map
from tutor_engine.rules import (
    add_facet,
    add_misconception,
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
    resolve_misconception,
    select_default_focus,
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

    def test_calibration_and_misconceptions_and_save_resume_roundtrip(self) -> None:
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

        block = export_save_block(s)
        restored = parse_save_block(block)
        self.assertEqual(restored.slug, s.slug)
        self.assertEqual(restored.turn, s.turn)
        self.assertEqual(restored.get_subskill("s2").level, 3)
        self.assertEqual(len(restored.misconceptions), 1)
        self.assertEqual(restored.misconceptions[0].status, "resolved")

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

    def test_open_mode_level5_and_thesis_stealth_review_and_roundtrip(self) -> None:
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

        # Save/resume preserves mode and theses
        restored = parse_save_block(export_save_block(s))
        self.assertEqual(restored.mode, "open")
        self.assertEqual(len(restored.theses), 1)
        self.assertEqual(restored.theses[0].id, th.id)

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

    def test_plain_text_save_block_resume_fallback(self) -> None:
        plain_block = """
Topic: Raft Consensus                          overall: ██████░░░░ 58%
-----------------------------------------------------------------
Leader election       [████████░░]  4/5  * independent
Log replication       [██████░░░░]  3/5  <- current focus
Safety & commitment   [██░░░░░░░░]  1/5
-----------------------------------------------------------------
Misconceptions:
- Thought leaders can commit entries from previous terms directly
Covered:
- Split vote timeouts and randomized election timers
"""
        restored = parse_save_block(plain_block)
        self.assertEqual(restored.topic, "Raft Consensus")
        self.assertEqual(restored.mode, "exact")
        self.assertEqual(restored.phase, "teaching")
        self.assertEqual(len(restored.subskills), 3)
        self.assertEqual(restored.get_subskill("leader-election").level, 4)
        self.assertEqual(restored.get_subskill("log-replication").level, 3)
        self.assertEqual(restored.current_focus, "log-replication")
        self.assertEqual(len(restored.misconceptions), 1)
        self.assertEqual(len(restored.covered_notes), 1)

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

        # Scaffold is disallowed on spaced reviews and final assessment
        with self.assertRaises(ValueError):
            record_check(s, "s2", outcome="pass", kind="recall", recall="scaffold", is_review=True)

        # Once subskill reaches L2+, next_action leaves Foundational Build Mode for standard testing
        sub.level = 2
        plan_l2 = next_action(s)
        self.assertNotIn("FOUNDATIONAL BUILD (L0-L1)", plan_l2["recommendation"])
        self.assertIn("predict-outcome", plan_l2["recommendation"])


if __name__ == "__main__":
    unittest.main()
