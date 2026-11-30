"""Unit tests verifying every SKILL.md evaluation, spaced-review, and mastery invariant."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from tutor_engine.models import Session, Subskill, utc_now_iso
from tutor_engine.renderer import export_save_block, parse_save_block, render_skill_map
from tutor_engine.rules import (
    add_misconception,
    add_thesis,
    apply_diagnostic_placement,
    apply_user_requested_override,
    calibration_stats,
    detect_mode,
    due_reviews,
    next_action,
    promote_subskill,
    record_check,
    record_diagnostic_question,
    record_explanation,
    resolve_misconception,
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

        # Two prompted passes must NOT promote even when tutor passes promote=True
        r1 = record_check(s, "s1", outcome="pass", kind="apply", recall="prompted", promote=True)
        self.assertFalse(r1.level_changed)
        r2 = record_check(s, "s1", outcome="pass", kind="apply", recall="prompted", promote=True)
        self.assertFalse(r2.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="too early")

        # Adding 1 unprompted pass WITHOUT promote=True marks eligible but does NOT auto-promote!
        r3 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertFalse(r3.level_changed)
        self.assertTrue(any("PROMOTION ELIGIBLE" in g for g in r3.guidance))
        self.assertEqual(s.get_subskill("s1").level, 2)

        # Explicit tutor judgment call now promotes 2 -> 3
        promo = promote_subskill(s, "s1", reason="Demonstrated full level-3 capability across subskill")
        self.assertEqual(promo["new_level"], 3)
        self.assertEqual(s.get_subskill("s1").level, 3)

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

        # Turn 3 after explanation -> now genuine unprompted recall allowed -> promotes when tutor judges ready!
        r3 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted", promote=True)
        self.assertFalse(r3.check.auto_adjusted_recall)
        self.assertTrue(r3.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 3)

    def test_level_5_requires_edge_or_adversarial_and_teach_back(self) -> None:
        s = make_session(target_level=5)
        apply_diagnostic_placement(s, {"s1": 4, "s2": 5, "s3": 5}, focus_id="s1")

        # Two normal apply passes must NOT reach level 5 even with promote=True
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted", promote=True)
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted", promote=True)
        self.assertEqual(s.get_subskill("s1").level, 4)

        # Edge case pass alone is still missing teach_back
        record_check(s, "s1", outcome="pass", kind="edge_case", recall="unprompted", promote=True)
        self.assertEqual(s.get_subskill("s1").level, 4)

        # Adding teach_back unlocks 5/5!
        r_teach = record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted", promote=True)
        self.assertTrue(r_teach.level_changed)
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
        record_check(s, "s3", outcome="pass", kind="apply", recall="unprompted", promote=True)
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

        # Re-earn s2 to 4
        record_check(s, "s2", outcome="pass", kind="flaw_find", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted", promote=True)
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

    def test_auto_mode_detection(self) -> None:
        self.assertEqual(detect_mode("Fall of the Roman Republic", ["Gracchi norms", "Augustus"]), "open")
        self.assertEqual(detect_mode("Cold War Diplomacy & Geopolitics"), "open")
        self.assertEqual(detect_mode("Negotiation & Management Strategy"), "open")
        self.assertEqual(detect_mode("OCaml Type System", ["GADTs", "Functors"]), "exact")
        self.assertEqual(detect_mode("Lock-Free Concurrency & Memory Ordering"), "exact")
        self.assertEqual(detect_mode("Guitar Fretboard & Music Theory"), "exact")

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
        r_l5 = record_check(s, "s1", outcome="pass", kind="crux", recall="unprompted", promote=True)
        self.assertTrue(r_l5.level_changed)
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
        r = record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted", promote=True)
        self.assertTrue(r.level_changed)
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


if __name__ == "__main__":
    unittest.main()
