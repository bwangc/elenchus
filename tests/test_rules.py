"""Unit tests verifying every SKILL.md evaluation, spaced-review, and mastery invariant."""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from unittest.mock import patch

from tutor_engine.advisor import next_action, trouble_spots
from tutor_engine.assessment import (
    apply_diagnostic_placement,
    apply_user_requested_override,
    misses_in_a_row,
    missing_promotion_requirements,
    promote_subskill,
    record_check,
    record_diagnostic_question,
    record_explanation,
    start_final_assessment,
)
from tutor_engine.curriculum import (
    add_facet,
    add_misconception,
    add_prereq,
    add_subskill,
    add_thesis,
    answer_destination,
    closing_question,
    facet_coverage_summary,
    remove_encompass,
    remove_prereq,
    remove_subskill,
    resolve_misconception,
    select_default_focus,
    set_destination,
    set_encompass,
    set_focus,
    switch_branch,
    update_thesis,
)
from tutor_engine.graph import SkillGraph, frontier_classification, topological_layers, validate_dag
from tutor_engine.models import INTEGRATIVE, Session, Subskill, utc_now_iso
from tutor_engine.renderer import render_resume, render_skill_map, render_summary
from tutor_engine.spaced_review import due_reviews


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


def day(number: int, hour: int = 12) -> datetime:
    """A fixed local time, so no test depends on when it runs."""
    return (datetime(2026, 3, 9, hour) + timedelta(days=number)).astimezone()


@contextmanager
def clock(at: datetime) -> Iterator[None]:
    iso = at.astimezone(timezone.utc).isoformat()
    with (
        patch("tutor_engine.assessment.utc_now_iso", return_value=iso),
        patch("tutor_engine.curriculum.utc_now_iso", return_value=iso),
    ):
        yield


def placed(target_level: int = 4, focus: str | None = None, at: datetime | None = None, **levels: int) -> Session:
    """A course in its teaching phase with exact levels, including the 4s and 5s a diagnostic cannot give."""
    session = make_session(target_level)
    with clock(at or datetime.now(timezone.utc)):
        apply_diagnostic_placement(session, {sid: min(3, level) for sid, level in levels.items()}, focus_id=focus)
        for sid, level in levels.items():
            session.get_subskill(sid).level = level
        session.current_focus = focus or select_default_focus(session)
    return session


def rest(session: Session, *sids: str, days: float = 3) -> None:
    """Pretend these skills were last touched days ago."""
    then = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    for sid in sids:
        sub = session.get_subskill(sid)
        sub.last_checked_at = sub.last_reviewed_at = then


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
        s = placed(focus="s1", s1=2, s2=4, s3=4)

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

    def test_a_long_audit_shows_the_newest_passes_and_names_every_older_one(self) -> None:
        s = placed(target_level=5, focus="s1", s1=4, s2=5, s3=5)
        add_facet(s, "s1", "apply", "A facet named like a kind")
        rest(s, "s1")
        for number in range(1, 13):
            kind = {1: "teach_back", 2: "edge_case"}.get(number, "apply")
            res = record_check(
                s, "s1", "pass", kind=kind, facet="apply" if number == 3 else None,
                devil_advocate="held" if number == 5 else "not_tested",
                question=f"Question {number}? " + "x" * 200, answer=f"Answer {number}. " + "x" * 200,
            )
        audit = "\n".join(res.guidance)
        self.assertEqual(audit.count("| A: Answer"), 12)
        self.assertNotIn("older without", audit)

        record_check(s, "s2", "pass", question="Another skill?", answer="Yes.")
        for number in range(13, 81):
            res = record_check(
                s, "s1", "pass", kind="apply",
                question=f"Question {number}? " + "x" * 200, answer=f"Answer {number}. " + "x" * 200,
            )
        audit = "\n".join(res.guidance)
        self.assertIn("(80 checks since level 4)", audit)
        shown = [n for n in range(1, 81) if f"| A: Answer {n}." in audit]
        self.assertEqual(shown, list(range(shown[0], 81)))
        for label in (
            "1 x teach_back(unprompted, later day), t", "1 x edge_case(unprompted), t",
            "1 x apply(unprompted, apply), t", "1 x apply(unprompted) with a held challenge, t",
            f"{shown[0] - 5} x apply(unprompted), t",
        ):
            self.assertIn(label, audit)
        self.assertIn(f"./tutor history test-topic --limit {len(s.checks)}", audit)
        self.assertIn("PRE-PROMOTE AUDIT", res.guidance[-1])

    def test_a_long_audit_fits_when_every_pass_is_of_a_new_sort(self) -> None:
        for letter in ("x", "电", "\U0001d54f"):  # one, three and four bytes each
            s = placed(focus="s1", s1=2, s2=4, s3=4)
            for number in range(40):
                add_facet(s, "s1", f"f{number}", "One of many")
                res = record_check(s, "s1", "pass", facet=f"f{number}", question=letter * 400, answer=f"{number}" + letter * 400)
            self.assertLess(len("\n".join(res.guidance).encode()), 20_000)

        # Even 600 distinct older labels stay bounded well below the 30 KB CLI output cap.
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        for number in range(600):
            add_facet(s, "s1", f"f{number}", "One of many")
            res = record_check(s, "s1", "pass", facet=f"f{number}", question="q" * 160, answer=f"{number} " + "a" * 160)
        audit = "\n".join(res.guidance)
        self.assertLess(len(audit.encode()), 20_000)
        self.assertIn("other kinds", audit)
        self.assertIn("PRE-PROMOTE AUDIT", res.guidance[-1])

    def test_a_helped_answer_cannot_be_the_one_that_raises_the_level(self) -> None:
        s = placed(focus="s1", s1=1)
        record_check(s, "s1", "pass", recall="unprompted")
        res = record_check(s, "s1", "pass", recall="prompted")
        self.assertIn("came with help", " ".join(res.missing_for_next_level))
        with self.assertRaisesRegex(ValueError, "came with help"):
            promote_subskill(s, "s1", reason="two passes, the last one after a nudge")
        record_check(s, "s1", "pass", recall="unprompted")
        self.assertEqual(promote_subskill(s, "s1", reason="right again without help")["new_level"], 2)

    def test_level4_requires_two_unprompted_and_retry_after_nudge_is_prompted(self) -> None:
        s = placed(focus="s1", s1=3, s2=4, s3=4)

        rest(s, "s1")
        # Partial followed immediately by pass -> auto-downgraded to 'prompted'
        record_check(s, "s1", outcome="partial", kind="apply", recall="unprompted")
        r_retry = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(r_retry.check.recall, "prompted")

        # One clean unprompted pass (now 1 prompted + 1 unprompted) is NOT enough for L4!
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        with self.assertRaises(ValueError):
            promote_subskill(s, "s1", reason="only 1 unprompted pass so far")

        # A second one the same day is still not enough. An unaided pass on a later day is.
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted")
        with self.assertRaisesRegex(ValueError, "later day"):
            promote_subskill(s, "s1", reason="crammed in one sitting")
        rest(s, "s1")
        record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted")
        promo = promote_subskill(s, "s1", reason="Held on a later day")
        self.assertEqual(promo["new_level"], 4)

    def test_facets_tracking_and_judgment_surface(self) -> None:
        s = placed(focus="s1", s1=3, s2=4, s3=4)
        add_facet(s, "s1", "f1", "First facet")
        add_facet(s, "s1", "f2", "Second facet")
        add_facet(s, "s1", "f3", "Third facet")

        rest(s, "s1")
        # Prompted pass does NOT mark facet covered
        record_check(s, "s1", outcome="pass", kind="apply", recall="prompted", facet="f1")
        cov, unc = facet_coverage_summary(s.get_subskill("s1"))
        self.assertEqual(cov, [])
        self.assertEqual(unc, ["f1", "f2", "f3"])

        # Two unprompted passes on f1 -> marks f1 covered and surfaces f2, f3 as UNCOVERED in eligibility
        rest(s, "s1")
        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted", facet="f1")
        r = record_check(s, "s1", outcome="pass", kind="predict", recall="unprompted", facet="f1")
        self.assertTrue(any("UNCOVERED=[f2, f3]" in g for g in r.guidance))

        # next_action surfaces uncovered facets cleanly
        plan = next_action(s)
        self.assertEqual(plan["covered_facets"], ["f1"])
        self.assertEqual(plan["uncovered_facets"], ["f2", "f3"])

    def test_partial_is_never_a_pass_and_caving_under_da_blocks_promotion(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)

        record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        r_partial = record_check(s, "s1", outcome="partial", kind="apply", recall="unprompted")
        self.assertFalse(r_partial.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)

        r_cave = record_check(
            s, "s1", outcome="pass", kind="apply", recall="unprompted", devil_advocate="caved"
        )
        self.assertFalse(r_cave.level_changed)
        self.assertEqual(s.get_subskill("s1").level, 2)

    def test_anti_parroting_guard_downgrades_immediate_unprompted(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)

        record_explanation(s, "s1", note="Explained invariant", reason="user_override")
        r1 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(r1.check.recall, "post_explanation")

        # Next turn still within 2 turns -> also downgraded -> still cannot promote
        r2 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(r2.check.recall, "post_explanation")
        self.assertEqual(s.get_subskill("s1").level, 2)

        # Turn 3 after explanation -> now genuine unprompted recall allowed -> promotes via explicit promote_subskill!
        r3 = record_check(s, "s1", outcome="pass", kind="apply", recall="unprompted")
        self.assertEqual(r3.check.recall, "unprompted")
        self.assertFalse(r3.level_changed)
        promo = promote_subskill(s, "s1", reason="Unprompted transfer after delay")
        self.assertEqual(promo["new_level"], 3)
        self.assertEqual(s.get_subskill("s1").level, 3)

    def test_level_5_requires_edge_or_adversarial_and_teach_back(self) -> None:
        s = placed(target_level=5, focus="s1", s1=4, s2=5, s3=5)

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
        s = placed(focus="s2", s1=4, s2=2, s3=2)
        rest(s, "s1", "s3", days=2)
        # A level 2 skill nobody has taught yet never interrupts a lesson
        self.assertEqual([d["subskill_id"] for d in due_reviews(s)], ["s1"])

        plan = next_action(s)
        self.assertEqual((plan["action"], plan["subskill_id"]), ("STEALTH_REVIEW", "s1"))

        # Failing the review lowers s1 from 4 -> 3 and pulls focus to s1
        res = record_check(s, "s1", outcome="fail", kind="recall", recall="unprompted", is_review=True)
        self.assertTrue(res.level_changed)
        self.assertEqual((s.get_subskill("s1").level, s.get_subskill("s1").lapses, s.current_focus), (3, 1, "s1"))

    def test_final_assessment_fail_returns_to_loop_and_pass_completes(self) -> None:
        s = placed(focus="s3", s1=4, s2=4, s3=3)

        # Cannot start final assessment while s3 < 4
        with self.assertRaises(ValueError):
            start_final_assessment(s)

        # Promote s3 to 4
        rest(s, "s3")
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

        # Re-earn s2 to 4 (the first pass is a retry, so it needs 2 clean ones after, one on a later day)
        record_check(s, "s2", outcome="pass", kind="flaw_find", recall="unprompted")
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        rest(s, "s2")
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
        session = placed(s1=5, s2=4, s3=4)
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
        session = placed(s1=4, s2=4, s3=3)
        start_final_assessment(session, force=True)
        for sid in ("s1", "s2", "s3"):
            record_check(session, sid, "pass")
        record_check(session, "s1", "pass", kind="integrative")
        self.assertEqual(session.phase, "teaching")
        self.assertFalse(session.final_assessment.active)
        self.assertEqual(session.current_focus, "s3")

    def test_misconceptions_and_skill_map(self) -> None:
        s = placed(focus="s2", s1=4, s2=3, s3=1)
        mc = add_misconception(s, "s2", "Confused variance with covariance")
        record_check(s, "s2", outcome="fail", kind="predict")
        record_check(s, "s2", outcome="pass", kind="apply")
        resolve_misconception(s, mc.id)

        rendered = render_skill_map(s)
        self.assertIn("████████░░", rendered)
        self.assertIn("<- current focus", rendered)
        self.assertIn("* independent", rendered)

    def test_open_mode_asks_for_a_flaw_and_never_grades_agreement(self) -> None:
        s = placed(target_level=5, focus="s1", s1=1, s2=3, s3=4)
        s.mode = "open"

        record_check(s, "s1", outcome="pass", kind="explain", recall="unprompted")
        self.assertIn("never whether they agree with the consensus", next_action(s)["recommendation"])
        self.assertIn("Get the basic story straight before arguing", next_action(s)["recommendation"])
        s.difficulty = "harder"
        self.assertIn("They asked for harder questions", next_action(s)["recommendation"])

        # Non-pass without --flaw in open mode emits anti-orthodoxy reminder
        r_no_flaw = record_check(s, "s1", outcome="partial", kind="explain")
        self.assertTrue(any("ANTI-ORTHODOXY" in g for g in r_no_flaw.guidance))

        # Non-pass WITH valid --flaw does not warn and stores flaw
        r_with_flaw = record_check(s, "s1", outcome="fail", kind="explain", flaw="factual_error")
        self.assertEqual(r_with_flaw.check.flaw, "factual_error")
        self.assertFalse(any("ANTI-ORTHODOXY" in g for g in r_with_flaw.guidance))

    def test_open_mode_level5_and_thesis_stealth_review(self) -> None:
        s = placed(target_level=5, focus="s1", s1=4, s2=2, s3=1)
        s.mode = "open"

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

        # Days later s1 is due, and its review brings the thesis back up
        s.current_focus = "s2"
        rest(s, "s1")
        plan = next_action(s)
        self.assertEqual(plan["action"], "STEALTH_REVIEW")
        self.assertEqual(plan["subskill_id"], "s1")
        self.assertIn("Client armies mattered", plan["recommendation"])

    def test_consensus_topic_level5_via_source_critique_and_teach_back(self) -> None:
        s = placed(target_level=5, focus="s1", s1=4, s2=4, s3=4)
        s.mode = "open"

        # On overwhelming-consensus topics, source_critique + teach_back reaches L5 without fake both-sidesism
        record_check(s, "s1", outcome="pass", kind="source_critique", recall="unprompted")
        self.assertEqual(s.get_subskill("s1").level, 4)
        record_check(s, "s1", outcome="pass", kind="teach_back", recall="unprompted")
        promote_subskill(s, "s1", reason="Grounded consensus in independent evidence and taught it clearly")
        self.assertEqual(s.get_subskill("s1").level, 5)

    def test_user_requested_override_requires_flag_and_logs_audit(self) -> None:
        s = placed(focus="s1", s1=1, s2=2, s3=4)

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

    def test_opening_questions_show_untouched_skills_but_leave_the_choice_open(self) -> None:
        s = make_session()
        s.subskills = [Subskill(id=f"s{i}", name=f"Skill {i}") for i in range(7)]
        for done in range(5):
            plan = next_action(s)
            self.assertEqual(plan["action"], "DIAGNOSTIC_QUESTION" if done < 3 else "DIAGNOSTIC_OR_PLACE")
            if done >= 3:
                self.assertIn("ask 1 more", plan["recommendation"])
            # Asking about the same skill twice is allowed, and the rest stay listed.
            record_diagnostic_question(s, "s0" if done < 2 else f"s{done}", "partial", "noted")
        plan = next_action(s)
        self.assertNotIn("ask 1 more", plan["recommendation"])
        self.assertIn("Not asked about yet: s1, s5, s6. If you place now, say those levels are guesses.", plan["recommendation"])

    def test_every_action_says_how_to_reply_and_how_to_log(self) -> None:
        s = make_session()
        for sub in s.subskills:
            sub.description = "Say why it holds"
        plans = [next_action(s)]
        for sid in ("s1", "s2", "s3"):
            record_diagnostic_question(s, sid, "partial", "shaky")
        plans.append(next_action(s))
        for plan in plans:
            self.assertIn("./tutor diagnostic-q test-topic ", plan["log_with"])
            self.assertIn("--band ", plan["log_with"])
            self.assertIn("Do not teach", plan["reply"][0])

        s = placed(focus="s2", s1=4, s2=2, s3=4)
        s.get_subskill("s2").description = "Say why it holds"
        teach = next_action(s)
        self.assertEqual(teach["goal"], "Say why it holds")
        self.assertIn("right, half right or wrong", teach["reply"][0])
        self.assertIn("./tutor check test-topic s2 --outcome pass|partial|fail --kind explain", teach["log_with"])
        self.assertNotIn("--flaw", teach["log_with"])
        s.mode = "open"
        self.assertIn("--flaw", next_action(s)["log_with"])
        rest(s, "s1")
        review = next_action(s)
        self.assertEqual(review["action"], "STEALTH_REVIEW")
        self.assertIn("Do not call it a review", " ".join(review["reply"]))
        self.assertIn(" --review", review["log_with"])

        s = placed(s1=4, s2=4, s3=4)
        plans += [teach, review, next_action(s)]
        start_final_assessment(s)
        plans.append(next_action(s))
        self.assertIn("no hints", plans[-1]["reply"][0])
        self.assertIn("./tutor check test-topic s1", plans[-1]["log_with"])
        s.final_assessment.passed_subskills = ["s1", "s2", "s3"]
        plans.append(next_action(s))
        self.assertIn("--kind integrative", plans[-1]["log_with"])
        s.phase = "completed"
        plans += [next_action(s), next_action(placed(s1=3, s2=3, s3=3))]
        self.assertEqual(plans[-1]["action"], "DONE_FOR_TODAY")
        for plan in plans:
            self.assertTrue(plan["reply"], plan["action"])

    def test_the_reply_reminder_follows_how_the_last_answer_went(self) -> None:
        s = placed(focus="s1", s1=2, s2=3, s3=3)
        said = lambda: " ".join(next_action(s)["reply"])  # noqa: E731
        self.assertNotIn("another try", said())
        record_check(s, "s1", "partial")
        self.assertIn("another try", said())
        # A review that comes due waits until they have had that try.
        rest(s, "s2")
        self.assertEqual(next_action(s)["action"], "TEACH_FOCUS")
        record_check(s, "s1", "fail", recall="scaffold")  # a building step is not a miss
        self.assertIn("another try", said())
        self.assertIn("explanation is allowed now", " ".join(record_check(s, "s1", "fail").guidance))
        self.assertIn("Explain the one missing piece", said())
        record_check(s, "s1", "pass", recall="scaffold")  # but getting one right starts the count again
        self.assertNotIn("explanation is allowed now", " ".join(record_check(s, "s1", "partial").guidance))
        self.assertIn("another try", said())
        record_explanation(s, "s1", note="the missing piece")
        self.assertNotIn("another try", said())
        self.assertEqual(next_action(s)["action"], "TEACH_FOCUS")
        record_check(s, "s1", "pass", recall="post_explanation")
        self.assertEqual(next_action(s)["action"], "STEALTH_REVIEW")

    def test_pre_promote_audit_shows_what_was_asked_and_answered(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        record_check(s, "s1", "pass", question="Why does it float?", answer="It pushes water " + "aside " * 60)
        audit = "\n".join(record_check(s, "s1", "pass", kind="explain", note="named the cause").guidance)
        self.assertIn("t1 apply(unprompted): Q: Why does it float? | A: It pushes water aside", audit)
        self.assertIn("…", audit)
        self.assertNotIn("aside " * 40, audit)
        self.assertIn("t2 explain(unprompted): Note: named the cause", audit)
        self.assertIn("t3 apply(unprompted): nothing saved", "\n".join(record_check(s, "s1", "pass").guidance))
        self.assertIn("A request to level up is not evidence", audit)
        self.assertIn("PRE-PROMOTE AUDIT", audit)

    def test_scaffold_steps_never_count(self) -> None:
        s = placed(focus="s1", s1=1, s2=4, s3=4)

        self.assertIn("--recall scaffold", next_action(s)["recommendation"])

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

        self.assertNotIn("push back", next_action(s)["recommendation"])

        # Scaffold is disallowed on spaced reviews and final assessment
        with self.assertRaises(ValueError):
            record_check(s, "s2", outcome="pass", kind="recall", recall="scaffold", is_review=True)

        sub.level = 2
        self.assertNotIn("--recall scaffold", next_action(s)["recommendation"])
        self.assertIn("push back", next_action(s)["recommendation"])

    def test_dag_validation_cycle_guard_and_prereq_wiring(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")
        validate_dag(s.subskills)
        self.assertEqual(SkillGraph(s).ancestors("s3"), {"s2": 1, "s1": 2})
        self.assertEqual(SkillGraph(s).descendants("s1"), {"s2": 1, "s3": 2})

        # Self-cycle and transitive cycle must be rejected cleanly without mutating prereqs
        with self.assertRaises(ValueError):
            add_prereq(s, "s1", "s1")
        with self.assertRaises(ValueError):
            add_prereq(s, "s1", "s3")
        self.assertEqual(s.get_subskill("s1").prereqs, [])

        # Topological layers and frontier classification
        layers = topological_layers(s)
        self.assertEqual([[n.id for n in layer] for layer in layers], [["s1"], ["s2"], ["s3"]])
        apply_diagnostic_placement(s, {"s1": 3, "s2": 2, "s3": 0})
        s.get_subskill("s1").level = 4
        self.assertEqual(
            frontier_classification(s),
            {"s1": "mastered", "s2": "frontier", "s3": "locked"},
        )

        # Removing prereq & removing subskill cleans up dangling edges
        remove_prereq(s, "s3", "s2")
        self.assertEqual(s.get_subskill("s3").prereqs, [])
        remove_subskill(s, "s1")
        self.assertEqual(s.get_subskill("s2").prereqs, [])

    def test_the_tutor_chooses_opening_questions_and_finds_the_blocker(self) -> None:
        s = make_session()
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")
        record_diagnostic_question(s, "s2", "pass", "used the formula", question="12 V, 4 ohm?",
                                   answer="3 A, no idea what current means")
        # A right answer on s2 says nothing certain about s1, so both others stay listed.
        plan = next_action(s)
        self.assertIn("Not asked about yet: s1, s3.", plan["recommendation"])
        self.assertIn("what they admitted not knowing", plan["recommendation"])
        self.assertIn("diagnostic-q test-topic <skill>", plan["log_with"])
        self.assertIn("A: 3 A, no idea what current means", render_resume(s))

        apply_diagnostic_placement(s, {"s1": 3, "s2": 3, "s3": 2}, focus_id="s3")
        for _ in range(2):
            record_check(s, "s3", outcome="fail")
        plan = next_action(s)
        self.assertEqual(s.current_focus, "s3")
        self.assertIn("Reread their wrong answers", plan["recommendation"])
        self.assertIn("something earlier (s2 (3/5))", plan["recommendation"])

    def test_summary_shows_failures_and_lists_untested_skills_apart(self) -> None:
        s = make_session()
        s.subskills = [Subskill(id=f"u{i}", name=f"Untouched {i}") for i in range(5)] + [Subskill(id="r", name="Ratios")]
        record_diagnostic_question(s, "r", "partial", "mixes up the parts")
        apply_diagnostic_placement(s, {"r": 2}, focus_id="r")
        record_check(s, "r", "fail", note="added instead of scaling")
        record_check(s, "r", "pass", kind="explain")
        trouble, untested = trouble_spots(s)
        self.assertEqual(trouble, [
            "Ratios (r): 2/5, 1 of 2 lesson answers missed or half right, "
            "1 of 1 opening answers missed or half right. Last gap: added instead of scaling"
        ])
        self.assertEqual(untested, [f"u{i}" for i in range(5)])
        self.assertIn(trouble[0], render_summary(s))

    def test_a_miss_on_one_facet_does_not_taint_another(self) -> None:
        for missed, now, recall in (("f1", "f2", "unprompted"), ("f1", "f1", "prompted"),
                                    (None, "f2", "prompted"), ("f1", None, "prompted")):
            with self.subTest(missed=missed, now=now):
                s = placed(focus="s1", s1=2, s2=4, s3=4)
                for fid in ("f1", "f2"):
                    add_facet(s, "s1", fid, fid)
                record_check(s, "s1", "fail", facet=missed)
                self.assertEqual(record_check(s, "s1", "pass", facet=now).check.recall, recall)
        # Every facet missed in the current run of misses is off limits, not only the last one.
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        record_check(s, "s1", "fail", facet="f1")
        record_check(s, "s1", "partial", facet="f2")
        self.assertEqual(record_check(s, "s1", "pass", facet="f1").check.recall, "prompted")
        # A miss from weeks ago has nothing to do with today's nudge.
        s = placed(focus="s1", at=datetime.now(timezone.utc) - timedelta(days=22), s1=2, s2=4, s3=4)
        with clock(datetime.now(timezone.utc) - timedelta(days=21)):
            record_check(s, "s1", "fail", facet="f1")
        record_check(s, "s1", "fail", facet="f2")
        self.assertEqual(record_check(s, "s1", "pass", facet="f1").check.recall, "unprompted")

    def test_the_same_answer_is_not_saved_twice(self) -> None:
        s = placed(focus="s1", s1=3, s2=3, s3=3)
        ask = dict(question="Why?", answer="Because")
        record_check(s, "s1", "fail", is_review=True, **ask)
        before = s.to_dict()
        with self.assertRaisesRegex(ValueError, "already saved as 'fail'"):
            record_check(s, "s1", "fail", is_review=True, **ask)
        self.assertEqual(s.to_dict(), before)
        record_check(s, "s1", "pass", question="Why else?", answer="Because")
        record_check(s, "s2", "pass", question="Why else?", answer="Because")
        with self.assertRaisesRegex(ValueError, "already saved"):  # not only when it was the last thing saved
            record_check(s, "s1", "pass", question="Why else?", answer="Because")
        with clock(datetime.now(timezone.utc) + timedelta(days=2)):  # a real repeat on another day is fine
            record_check(s, "s2", "pass", question="Why else?", answer="Because")
        for _ in range(2):  # nothing to compare without the words
            record_check(s, "s3", "pass")

        d = make_session()
        record_diagnostic_question(d, "s1", "pass", "ok", **ask)
        with self.assertRaisesRegex(ValueError, "already saved"):
            record_diagnostic_question(d, "s1", "pass", "ok", **ask)
        apply_diagnostic_placement(d, {"s1": 1})
        with self.assertRaisesRegex(ValueError, "already saved"):  # an opening answer is not lesson evidence too
            record_check(d, "s1", "pass", **ask)
        set_destination(d, "Why do ships float?")
        answer_destination(d, "magic")
        with self.assertRaisesRegex(ValueError, "already saved"):
            answer_destination(d, "magic")

    def test_half_right_on_the_final_gets_one_follow_up(self) -> None:
        def final() -> Session:
            s = placed(s1=4, s2=4, s3=4)
            start_final_assessment(s)
            record_check(s, "s1", "partial")
            return s

        s = final()
        self.assertEqual((s.phase, s.get_subskill("s1").level), ("final_assessment", 4))
        plan = next_action(s)
        self.assertEqual((plan["action"], plan["subskill_id"]), ("FINAL_FOLLOW_UP", "s1"))
        with self.assertRaisesRegex(ValueError, "'s1' still needs its follow-up"):
            record_check(s, "s2", "pass")
        s = Session.from_dict(s.to_dict())  # survives a save
        record_check(s, "s1", "pass", recall="prompted")
        self.assertEqual(s.final_assessment.passed_subskills, ["s1"])
        self.assertEqual(next_action(s)["action"], "FINAL_ASSESSMENT_QUESTION")

        for outcome, extra in (("partial", {}), ("fail", {}), ("pass", {"devil_advocate": "caved"}),
                               ("pass", {"recall": "explained"}), ("pass", {"recall": "post_explanation"})):
            with self.subTest(second=outcome, **extra):
                s = final()
                if extra.get("recall") == "explained":  # calling it prompted does not hide the explanation
                    record_explanation(s, "s1", "the missing piece")
                    extra = {"recall": "prompted"}
                record_check(s, "s1", outcome, **extra)
                self.assertEqual((s.phase, s.get_subskill("s1").level), ("teaching", 3))
                self.assertEqual(s.final_assessment.follow_up, "")

        s = placed(s1=4, s2=4, s3=4)
        for fid in ("f1", "f2"):
            add_facet(s, "s1", fid, fid)
        start_final_assessment(s)
        record_check(s, "s1", "partial", facet="f1")
        record_check(s, "s1", "fail", facet="f2")
        self.assertEqual(record_check(s, "s1", "pass", facet="f1").check.recall, "prompted")

        s = placed(s1=4, s2=4, s3=4)
        start_final_assessment(s)
        for sid in ("s1", "s2", "s3"):
            record_check(s, sid, "pass")
        record_check(s, "s1", "partial", kind="integrative")
        record_explanation(s, "s1", "the missing piece")
        record_check(s, "s2", "pass", kind="integrative", recall="prompted")
        self.assertEqual(s.phase, "teaching")

        s = placed(s1=4, s2=4, s3=4)
        set_destination(s, "Why do ships float?")
        answer_destination(s, "magic")
        start_final_assessment(s)
        for sid in ("s1", "s2", "s3"):
            record_check(s, sid, "pass")
        record_check(s, "s1", "partial", kind="integrative", question="Ships?", answer="They push water aside")
        self.assertEqual(next_action(s)["action"], "FINAL_FOLLOW_UP")
        with self.assertRaisesRegex(ValueError, "already saved"):
            record_check(s, "s2", "pass", kind="integrative", question="Ships?", answer="They push water aside")
        elsewhere = Subskill(id="zz", name="Another branch", branch="b")  # an answer given there in between
        s.subskills.append(elsewhere)
        s.branches = {"a": "A", "b": "B"}
        for sid in ("s1", "s2", "s3"):
            s.get_subskill(sid).branch = "a"
        s.active_branch, s.completed_branches = "a", ["b"]
        s.checks.append(replace(s.checks[-1], subskill_id="zz", answer="Pollen"))
        record_check(s, "s2", "pass", kind="integrative", answer="and it pushes back")
        self.assertEqual(s.phase, "completed")
        self.assertEqual(s.destination["last"], "They push water aside … and it pushes back")

    def test_a_removed_skills_id_is_not_reused(self) -> None:
        s = placed(s1=1, s2=1, s3=1)
        add_misconception(s, "s1", "Lists start at 1")
        s.review_skips["s1"] = s.explained_at["s1"] = utc_now_iso()
        remove_subskill(s, "s1")
        self.assertEqual((s.review_skips, s.explained_at), ({}, {}))
        with self.assertRaisesRegex(ValueError, "Pick a new id"):
            add_subskill(s, "s1", "Generators")
        remove_subskill(s, "s2")
        add_subskill(s, "s2", "No history, so the id is free")

    def test_fire_bidirectional_encompassings_discount_and_knockout_compression(self) -> None:
        s = make_session(target_level=4)
        add_prereq(s, "s2", "s1")
        add_prereq(s, "s3", "s2")
        # Full trunk s3 -> s2 (1.0), partial s2 -> s1 (0.5) => s3 -> s1 flow = 0.5
        set_encompass(s, "s3", "s2", 1.0)
        self.assertEqual(SkillGraph(s).flows("s3"), {"s2": 1.0, "s1": 0.5})
        self.assertEqual(SkillGraph(s).flows("s1", reverse=True), {"s2": 0.5, "s3": 0.5})

        # Explicit 0.0 weight blocks credit on conceptual-only prereq
        set_encompass(s, "s2", "s1", 0.0)
        self.assertEqual(SkillGraph(s).flows("s2"), {})
        remove_encompass(s, "s2", "s1")  # reverts to default 0.5
        self.assertEqual(SkillGraph(s).flows("s2"), {"s1": 0.5})

        apply_diagnostic_placement(s, {"s1": 3, "s2": 3, "s3": 3}, focus_id="s3")

        # Early-repetition discount: s2 was just reviewed at turn 0, so a pass on s3 at turn 1 discounts credit (< 1.0)
        r_early = record_check(s, "s3", outcome="pass", kind="apply", recall="unprompted")
        self.assertLess(s.get_subskill("s2").implicit_review_credit, 0.5)
        self.assertEqual(s.get_subskill("s2").last_reviewed_turn, 0)
        self.assertFalse(any("FIRe: implicit review refreshed" in g for g in r_early.guidance))

        # Once s2 & s1 are overdue, Spaced Repetition Compression ranks s2 ABOVE s1 (knockout!)
        rest(s, "s1", "s2")
        s.current_focus = "s3"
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
        sub1, sub2 = s2.get_subskill("s1"), s2.get_subskill("s2")
        sub1.total_passes, sub1.total_fails = 1, 3  # speed 0.65, so due after 0.65 * 3 days
        sub2.total_passes, sub2.total_fails = 4, 0  # speed 1.2, so due after 1.2 * 3 days
        sub1.review_stage = sub2.review_stage = 1
        rest(s2, "s1", "s2", days=2.5)
        due = due_reviews(s2)
        self.assertEqual([(d["subskill_id"], d["learning_speed"]) for d in due], [("s1", 0.65)])

    def test_final_assessment_unprompted_guard(self) -> None:
        s = placed(focus="s1", s1=4, s2=4, s3=4)
        start_final_assessment(s)

        plan_q = next_action(s)
        self.assertEqual(plan_q["action"], "FINAL_ASSESSMENT_QUESTION")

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
        plan_int = next_action(s)
        self.assertEqual(plan_int["action"], "FINAL_INTEGRATIVE_PROBLEM")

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
        # 2 days elapsed against stage-1 day_threshold=3 -> 2/3 progress > 0.15 minimum discount
        two_days_ago = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat()
        s1.review_stage = 1
        s1.last_reviewed_at = two_days_ago
        s1.last_checked_at = two_days_ago
        record_check(s, "s2", outcome="pass", kind="apply", recall="unprompted")
        self.assertGreater(s1.implicit_review_credit, 0.3)

        # remove_subskill cleans up final passes and stale last_promotion
        start_final_assessment(s, force=True)
        record_check(s, "s3", outcome="pass", kind="apply", recall="unprompted")
        self.assertIn("s3", s.final_assessment.passed_at)
        s.last_promotion = {"id": "s1", "from": 2, "to": 3, "turn": s.turn, "unlocked": ["s3"], "at": utc_now_iso()}
        remove_subskill(s, "s3")
        self.assertEqual((s.final_assessment.passed_subskills, s.final_assessment.passed_at), ([], {}))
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

        s = placed(target_level=5, focus="s1", s1=1, s2=5, s3=5)
        s.mode = "open"
        s.embodied = True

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
        self.assertIn("--kind exercise", " ".join(plan["missing_for_next_level"]))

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
        same_day = datetime.fromisoformat(day1_1pm)
        plan = next_action(s, now=same_day)
        self.assertEqual(plan["action"], "DONE_FOR_TODAY")
        self.assertIn("real rep on another day", plan["recommendation"])
        self.assertNotEqual(next_action(s, now=same_day + timedelta(days=1))["action"], "DONE_FOR_TODAY")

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


class TestLaterDays(unittest.TestCase):
    def test_one_sitting_cannot_reach_level_4_but_a_later_day_can(self) -> None:
        s = placed(focus="s1", at=day(0), s1=3, s2=4, s3=4)
        with clock(day(0, 13)):
            for kind in ("apply", "explain", "predict", "debug"):
                record_check(s, "s1", "pass", kind=kind)
            with self.assertRaisesRegex(ValueError, "later day"):
                promote_subskill(s, "s1", "crammed")
            with self.assertRaisesRegex(ValueError, "below target"):
                start_final_assessment(s)
        self.assertFalse(any(e["cold"] for e in s.get_subskill("s1").evidence_since_level))
        with clock(day(1)):
            record_check(s, "s1", "pass")
            self.assertEqual(promote_subskill(s, "s1", "held overnight")["new_level"], 4)

    def test_only_an_unprompted_pass_on_a_later_day_counts(self) -> None:
        for fields, cold in (({}, True), ({"is_review": True}, True), ({"recall": "prompted"}, False)):
            with self.subTest(fields):
                s = placed(focus="s1", at=day(0), s1=3, s2=4, s3=4)
                with clock(day(1)):
                    record_check(s, "s1", "pass", **fields)
                    record_check(s, "s1", "pass")  # the second one follows practice from the same day
                self.assertEqual([e["cold"] for e in s.get_subskill("s1").evidence_since_level], [cold, False])
                self.assertEqual(s.get_subskill("s1").review_stage, int("is_review" in fields))

    def test_old_evidence_without_the_key_is_not_cold(self) -> None:
        s = placed(focus="s1", at=day(0), s1=3, s2=4, s3=4)
        old = {"turn": 1, "timestamp": day(0).isoformat(), "kind": "apply", "recall": "unprompted"}
        s.get_subskill("s1").evidence_since_level = [old, dict(old, turn=2)]
        data = s.to_dict()
        del data["destination"], data["explained_at"]
        loaded = Session.from_dict(data)
        self.assertEqual([m[:9] for m in missing_promotion_requirements(loaded.get_subskill("s1"))], ["1 unaided"])
        with clock(day(1)):
            record_check(loaded, "s1", "pass")
            promote_subskill(loaded, "s1", "held")

    def test_focus_moves_on_at_3_and_prefers_what_can_be_answered_today(self) -> None:
        s = placed(focus="s1", at=day(0), s1=2, s2=1, s3=3)
        with clock(day(0)):
            record_check(s, "s1", "pass")
            record_check(s, "s1", "pass")
            promote_subskill(s, "s1", "earned")
            self.assertEqual((s.current_focus, s.get_subskill("s1").review_stage), ("s2", 0))
            s.get_subskill("s2").level = 3
            s.get_subskill("s3").last_checked_at = day(-2).isoformat()
            self.assertEqual(select_default_focus(s), "s3")

    def test_recovering_a_missed_level_3_skill_moves_the_lesson_on(self) -> None:
        s = placed(focus="s1", at=day(0), s1=3, s2=3, s3=4)
        with clock(day(1)):
            record_check(s, "s1", "fail")
            self.assertEqual(s.current_focus, "s1")
            record_check(s, "s1", "pass")
            self.assertEqual(s.current_focus, "s2")

    def test_a_skill_passed_cold_is_taught_next_unless_the_learner_picks_another(self) -> None:
        for outcome, picked in (("pass", None), ("fail", None), ("pass", "s2")):
            with self.subTest(outcome=outcome, picked=picked):
                s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=4)
                with clock(day(2)):
                    record_check(s, "s1", "pass", is_review=True)
                    plan = next_action(s, now=day(2))
                    self.assertEqual((plan["action"], plan["subskill_id"]), ("TEACH_FOCUS", "s1"))
                    self.assertIn("different angle", plan["recommendation"])
                    if picked:
                        set_focus(s, picked)
                        self.assertEqual(next_action(s, now=day(2))["subskill_id"], picked)
                        continue
                    record_check(s, "s1", outcome)
                    self.assertEqual(next_action(s, now=day(2))["subskill_id"], "s1")
                    if outcome == "pass":
                        promote_subskill(s, "s1", "held")
                        self.assertEqual(next_action(s, now=day(2))["subskill_id"], "s2")
        s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=4)
        with clock(day(2)):
            record_check(s, "s1", "pass", is_review=True)
        self.assertNotEqual(next_action(s, now=day(3, 1))["subskill_id"], "s1")

    def test_done_for_today_appears_and_clears_the_next_day(self) -> None:
        s = placed(at=day(0), s1=3, s2=3, s3=4)
        set_focus(s, "s2")
        plan = next_action(s, now=day(0, 13))
        self.assertEqual((plan["action"], plan["phase"]), ("DONE_FOR_TODAY", "teaching"))
        self.assertEqual(datetime.fromisoformat(plan["available_at"]), day(1, 0))
        for text in ("Subskill A; Subskill B", "another day", day(1, 0).strftime("%Y-%m-%d %H:%M"), "./tutor review"):
            self.assertIn(text, plan["recommendation"])
        self.assertNotIn("./tutor branch", plan["recommendation"])
        s.branches, s.active_branch = {"a": "A", "b": "B"}, "a"
        for sub in s.subskills:
            sub.branch = "a"
        self.assertNotIn("./tutor branch", next_action(s, now=day(0, 13))["recommendation"])  # b has no skills yet
        s.subskills.append(Subskill(id="s4", name="Subskill D", branch="b"))
        self.assertIn("(b) with './tutor branch test-topic <branch>'", next_action(s, now=day(0, 13))["recommendation"])
        s.get_subskill("s4").level = 4  # only its final is left
        self.assertIn("(b) with", next_action(s, now=day(0, 13))["recommendation"])
        with clock(day(0, 14)):
            record_check(s, "s1", "pass", kind="connect")  # practice is still welcome
        self.assertEqual(next_action(s, now=day(0, 15))["action"], "DONE_FOR_TODAY")
        self.assertIn(next_action(s, now=day(1, 1))["action"], ("TEACH_FOCUS", "STEALTH_REVIEW"))

        for change in (lambda: setattr(s.get_subskill("s3"), "level", 2),  # below 3
                       lambda: setattr(s.get_subskill("s1"), "consecutive_failures", 1)):  # just missed
            change()
            self.assertEqual(next_action(s, now=day(0, 15))["action"], "TEACH_FOCUS")
            s.get_subskill("s3").level = 4

    def test_a_skill_added_after_done_for_today_is_taught(self) -> None:
        s = placed(at=day(0), s1=3, s2=3, s3=3)
        with clock(day(0)):
            add_subskill(s, "s4", "Subskill D")
        self.assertEqual(next_action(s, now=day(0))["subskill_id"], "s4")

    def test_eight_overdue_skills_get_one_review_then_teaching(self) -> None:
        s = placed(at=day(0), s1=1, s2=1, s3=1)
        old = day(0).isoformat()
        s.subskills += [
            Subskill(f"old{i}", f"Old {i}", level=4, total_passes=3, last_checked_at=old, last_reviewed_at=old)
            for i in range(8)
        ]
        s.turn = 60
        self.assertEqual(len(due_reviews(s, now=day(9))), 8)
        with clock(day(9)):
            first = next_action(s, now=day(9))
            self.assertEqual(first["action"], "STEALTH_REVIEW")
            record_check(s, first["subskill_id"], "pass", is_review=True)
            for _ in range(9):
                self.assertEqual(next_action(s, now=day(9))["action"], "TEACH_FOCUS")
                record_check(s, "s1", "pass", recall="scaffold")
            self.assertEqual(next_action(s, now=day(9))["action"], "TEACH_FOCUS")
            record_check(s, "s1", "pass", recall="scaffold")
            self.assertEqual(next_action(s, now=day(9))["action"], "STEALTH_REVIEW")

    def test_reviews_go_by_days_with_long_untouched_skills_last(self) -> None:
        s = placed(focus="s3", at=day(0), s1=3, s2=3, s3=1)
        a, b = s.get_subskill("s1"), s.get_subskill("s2")
        a.total_passes = b.total_passes = 1
        s.turn = 14
        self.assertEqual(due_reviews(s, now=day(0, 13)), [])
        s.turn = 15
        self.assertEqual([d["day_due"] for d in due_reviews(s, now=day(0, 13))], [False, False])
        a.review_stage, b.upward_penalty, b.review_stage = 1, 2.0, 1  # 3 days, and 3 / 2 days
        self.assertEqual([(d["subskill_id"], d["day_due"]) for d in due_reviews(s, now=day(2))],
                         [("s2", True), ("s1", False)])
        s.current_focus = "s2"
        self.assertNotIn("s2", [d["subskill_id"] for d in due_reviews(s, now=day(2))])

    def test_review_stage_starts_at_zero_and_is_capped(self) -> None:
        s = placed(at=day(0), s1=3, s2=1, s3=4)
        with clock(day(0)):
            added = add_subskill(s, "s4", "Subskill D", level=3)
            s.get_subskill("s2").review_stage = 3
            apply_user_requested_override(s, "level", True, "knows it", subskill_id="s2", new_level=3)
        self.assertEqual([sub.review_stage for sub in (*s.subskills[:3], added)], [0, 0, 0, 0])
        s.get_subskill("s3").review_stage = 4
        with clock(day(40)):
            record_check(s, "s3", "pass", is_review=True)
        self.assertEqual(s.get_subskill("s3").review_stage, 4)

    def test_partial_on_a_review_keeps_the_level_and_the_focus(self) -> None:
        s = placed(focus="s2", at=day(0), s1=4, s2=1, s3=1)
        sub = s.get_subskill("s1")
        sub.review_stage = 2
        with clock(day(9)):
            result = record_check(s, "s1", "partial", is_review=True)
            self.assertEqual((sub.level, sub.review_stage, sub.lapses, s.current_focus), (4, 0, 0, "s2"))
            self.assertFalse(result.level_changed)
            record_check(s, "s1", "fail", is_review=True)
        self.assertEqual((sub.level, sub.lapses, s.current_focus), (3, 1, "s1"))

    def test_a_half_right_review_gets_one_follow_up_that_earns_nothing_unaided(self) -> None:
        def owed(s: Session, hour: int = 12) -> tuple[str, str]:
            plan = next_action(s, now=day(9, hour))
            return plan["action"], plan.get("subskill_id", "")

        s = placed(focus="s2", at=day(0), s1=2, s2=1, s3=1)
        with clock(day(9)):
            record_check(s, "s1", "partial", is_review=True)
            self.assertEqual(owed(s), ("REVIEW_FOLLOW_UP", "s1"))
            self.assertIn("check test-topic s1", next_action(s, now=day(9))["log_with"])
            self.assertIn("--review", next_action(s, now=day(9))["log_with"])
            self.assertEqual(owed(s, 18), ("TEACH_FOCUS", "s2"))  # a later sitting starts fresh
            result = record_check(s, "s1", "pass", is_review=True)
        self.assertEqual(result.check.recall, "prompted")
        self.assertEqual(owed(s), ("TEACH_FOCUS", "s2"))

        for after in ("partial", "caved", "explain"):
            with self.subTest(after), clock(day(9)):
                s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=1)
                record_check(s, "s1", "pass", is_review=True, devil_advocate="caved")
                self.assertEqual(owed(s), ("REVIEW_FOLLOW_UP", "s1"))
                if after == "explain":
                    record_explanation(s, "s1", "the missing piece")
                elif after == "caved":
                    record_check(s, "s1", "pass", is_review=True, devil_advocate="caved")
                else:
                    record_check(s, "s1", "partial", is_review=True)
                # A second half-right answer is a miss on the review. An explanation just ends the follow-up.
                self.assertEqual(s.get_subskill("s1").lapses, int(after != "explain"))
                self.assertEqual(s.get_subskill("s1").level, 3 if after == "explain" else 2)
                self.assertEqual(owed(s), ("TEACH_FOCUS", "s2" if after == "explain" else "s1"))

        s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=1)
        for hour in (12, 13):
            with clock(day(9, hour)):
                record_check(s, "s1", "partial", is_review=True)
        self.assertEqual(owed(s, 15), ("TEACH_FOCUS", "s1"))  # the first partial has aged out, the second has not

        s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=1)
        for hour in (12, 18):  # half right in two separate sittings is not a missed follow-up
            with clock(day(9, hour)):
                record_check(s, "s1", "partial", is_review=True)
        self.assertEqual((s.get_subskill("s1").level, s.get_subskill("s1").lapses), (3, 0))

        s = placed(focus="s2", at=day(0), s1=3, s2=1, s3=1)
        with clock(day(9)):
            record_check(s, "s1", "partial", is_review=True)
        remove_subskill(s, "s1")
        self.assertEqual(owed(s), ("TEACH_FOCUS", "s2"))

    def test_an_explanation_from_an_earlier_day_does_not_mark_todays_answers(self) -> None:
        for wait, recalls in ((0, ["post_explanation"] * 2), (1, ["unprompted"] * 2)):
            with self.subTest(wait=wait):
                s = placed(focus="s1", at=day(0), s1=3, s2=1, s3=1)
                with clock(day(1)):
                    record_explanation(s, "s1", "the missing piece")
                with clock(day(1 + wait, 13)):
                    self.assertEqual([record_check(s, "s1", "pass").check.recall for _ in range(2)], recalls)
                self.assertEqual([e["cold"] for e in s.get_subskill("s1").evidence_since_level], [wait == 1, False])

    def test_focus_goes_to_the_skill_that_can_be_answered_soonest(self) -> None:
        s = placed(focus="s1", at=day(0, 15), s1=3, s2=3, s3=4)
        with clock(day(0, 23)):
            record_check(s, "s1", "pass")
        plan = next_action(s, now=day(1, 1))
        self.assertEqual((plan["action"], plan["subskill_id"]), ("TEACH_FOCUS", "s2"))

    def test_checking_a_skill_in_another_branch_keeps_the_place(self) -> None:
        s = placed(focus="s2", at=day(0), s1=3, s2=2, s3=0)
        s.branches, s.active_branch = {"a": "A", "b": "B"}, "b"
        for sub, branch in zip(s.subskills, "abb"):
            sub.branch = branch
        with clock(day(1)):
            self.assertEqual(record_check(s, "s1", "pass").check.recall, "unprompted")
        self.assertEqual(s.current_focus, "s2")

    def test_the_printed_command_can_earn_the_next_level(self) -> None:
        cases = [
            ("exact", 4, "--kind edge_case|adversarial|teach_back --recall unprompted|prompted "),
            ("open", 4, "--kind steelman|adversarial|source_critique|teach_back|crux|synthesis "),
            ("exact", 0, "--kind explain --recall unprompted|prompted|scaffold "),
        ]
        for mode, level, expected in cases:
            with self.subTest(mode=mode, level=level):
                s = placed(5, focus="s1", s1=level, s2=5, s3=5)
                s.mode = mode
                self.assertIn(expected, next_action(s)["log_with"])

    def test_placement_caps_at_3_and_still_rejects_nonsense(self) -> None:
        s = make_session()
        original = s.to_dict()
        for bad in (-1, 6):
            with self.assertRaises(ValueError):
                apply_diagnostic_placement(s, {"s1": 5, "s2": bad})
        self.assertEqual(s.to_dict(), original)
        notes = apply_diagnostic_placement(s, {"s1": 5, "s2": 4, "s3": 2})
        self.assertEqual([(sub.level, sub.diagnostic_level) for sub in s.subskills], [(3, 3), (3, 3), (2, 2)])
        self.assertTrue(any("s1, s2" in n and "later day" in n for n in notes))


class TestFinals(unittest.TestCase):
    def fail_on_last(self) -> Session:
        s = placed(at=day(0), s1=4, s2=4, s3=4)
        with clock(day(0)):
            start_final_assessment(s)
            for sid, outcome in (("s1", "pass"), ("s2", "pass"), ("s3", "fail")):
                record_check(s, sid, outcome)
        s.get_subskill("s3").level = 4  # re-earned
        return s

    def test_a_retake_keeps_what_still_stands(self) -> None:
        def miss(s: Session) -> None:
            with clock(day(2)):
                record_check(s, "s1", "fail")

        def slip(s: Session) -> None:
            s.get_subskill("s1").level = 3

        cases = [(None, 5, ["s1", "s2"]), (miss, 5, ["s2"]), (slip, 5, ["s2"]), (None, 31, [])]
        for change, retake, kept in cases:
            with self.subTest(kept=kept, retake=retake):
                s = self.fail_on_last()
                if change:
                    change(s)
                with clock(day(retake)):
                    state = start_final_assessment(s, force=True)
                self.assertEqual(state.passed_subskills, kept)
                self.assertEqual((state.integrative_passed, state.attempt_number), (False, 2))

    def test_a_pass_cannot_be_carried_from_retake_to_retake(self) -> None:
        s = self.fail_on_last()
        for at, kept in ((25, ["s1", "s2"]), (50, [])):
            with self.subTest(at=at), clock(day(at)):
                self.assertEqual(start_final_assessment(s, force=True).passed_subskills, kept)
                record_check(s, "s1", "pass", recall="prompted")  # does not count, so it renews nothing
                record_check(s, "s3", "fail")

    def test_the_answer_that_ends_a_course_still_counts_in_a_retake(self) -> None:
        s = placed(at=day(0), s1=4, s2=4, s3=4)
        with clock(day(0)):
            start_final_assessment(s)
            record_check(s, "s1", "pass", kind="integrative")
            for sid in ("s1", "s2", "s3"):
                record_check(s, sid, "pass")
            self.assertEqual(s.phase, "completed")
            s.phase = "teaching"
            self.assertEqual(start_final_assessment(s).passed_subskills, ["s1", "s2", "s3"])

    def test_a_final_pass_given_again_counts_from_the_new_day(self) -> None:
        s = self.fail_on_last()
        with clock(day(25)):
            start_final_assessment(s, force=True)
            record_check(s, "s1", "pass")
            record_check(s, "s3", "fail")
        with clock(day(40)):
            self.assertEqual(start_final_assessment(s, force=True).passed_subskills, ["s1"])

    def test_a_branch_with_no_skills_does_not_hold_up_the_ending(self) -> None:
        s = placed(s1=4, s2=4, s3=4)
        s.branches, s.active_branch = {"a": "A", "b": "B"}, "a"
        for sub in s.subskills:
            sub.branch = "a"
        set_destination(s, "Why do ships float?")
        self.assertEqual(closing_question(s), "Why do ships float?")
        s.subskills.append(Subskill(id="s4", name="Subskill D", branch="b"))
        self.assertEqual(closing_question(s), "")

    def test_an_older_course_asks_its_destination_question_once(self) -> None:
        s = placed(focus="s1", s1=1, s2=1, s3=1)
        set_destination(s, "Why do ships float?")
        plan = next_action(s)
        self.assertEqual((plan["action"], plan["phase"]), ("DESTINATION_QUESTION", "teaching"))
        ready = placed(s1=4, s2=4, s3=4)
        set_destination(ready, "Why do ships float?")
        self.assertEqual(next_action(ready)["action"], "DESTINATION_QUESTION")
        self.assertNotIn("probes", plan["recommendation"])
        answer_destination(s, "Magic, maybe")
        self.assertEqual(next_action(s)["action"], "TEACH_FOCUS")

        s.destination = {"question": "Why do ships float?", "last": "said in the final"}
        self.assertEqual(next_action(s)["action"], "TEACH_FOCUS")
        self.assertEqual(answer_destination(s, "said later"), "last")
        with self.assertRaises(ValueError):
            set_destination(s, "A different question?")

    def test_destination_question_opens_and_closes_the_course(self) -> None:
        s = make_session()
        set_destination(s, "Why do ships float?")
        plan = next_action(s)
        self.assertEqual(plan["action"], "DESTINATION_QUESTION")
        self.assertIn('"Why do ships float?"', plan["recommendation"])
        self.assertEqual(plan["log_with"], "./tutor destination test-topic --answer '<their words>'")
        answer_destination(s, "Magic, maybe")
        plan = next_action(s)
        self.assertEqual((plan["action"], plan["diagnostic_count"]), ("DIAGNOSTIC_QUESTION", 0))

        s2 = placed(s1=4, s2=4, s3=4)
        s2.destination = s.destination
        start_final_assessment(s2)
        s2.final_assessment.passed_subskills = ["s1", "s2", "s3"]
        plan = next_action(s2)
        self.assertEqual(plan["action"], "FINAL_INTEGRATIVE_PROBLEM")
        self.assertIn("Why do ships float?", plan["recommendation"])
        record_check(s2, "s1", "pass", kind="integrative", recall="prompted", answer="With help")
        self.assertNotIn("last", s2.destination)
        record_check(s2, "s1", "pass", kind="integrative", answer="They push aside their weight in water")
        plan = next_action(s2)
        self.assertEqual(plan["action"], "COMPLETED")
        for text in ("Magic, maybe", "They push aside their weight in water", "word for word"):
            self.assertIn(text, plan["recommendation"])

    def test_destination_question_waits_for_the_last_branch_and_never_interrupts_probes(self) -> None:
        s = make_session()
        set_destination(s, "Why do ships float?")
        record_diagnostic_question(s, "s1", "pass", "solid")
        self.assertEqual(next_action(s)["action"], "DIAGNOSTIC_QUESTION")
        s.branches, s.active_branch = {"a": "A", "b": "B"}, "a"
        s.subskills.append(Subskill(id="s4", name="Subskill D", branch="b"))
        self.assertEqual(closing_question(s), "")
        s.completed_branches = ["b"]
        self.assertEqual(closing_question(s), "Why do ships float?")

    def test_removing_the_last_skill_owed_ends_the_final(self) -> None:
        for forced, phase in ((False, "completed"), (True, "teaching")):
            with self.subTest(forced=forced):
                s = placed(s1=4, s2=3 if forced else 4, s3=4)
                start_final_assessment(s, force=forced)
                record_check(s, "s1", "pass", kind="integrative")
                for sid in ("s1", "s2"):
                    record_check(s, sid, "pass")
                remove_subskill(s, "s3")
                self.assertEqual((s.phase, s.final_assessment.active), (phase, False))
                self.assertNotEqual(next_action(s)["action"], "FINAL_INTEGRATIVE_PROBLEM")

        s = placed(s1=4, s2=4, s3=4)  # the integrative problem is still owed
        start_final_assessment(s)
        for sid in ("s1", "s2"):
            record_check(s, sid, "pass")
        remove_subskill(s, "s3")
        self.assertEqual(next_action(s)["action"], "FINAL_INTEGRATIVE_PROBLEM")

        s = placed(s1=4, s2=4, s3=4)  # the same, removed while its branch was parked
        s.branches, s.active_branch = {"a": "A", "b": "B"}, "a"
        for sub, branch in zip(s.subskills, "aab"):
            sub.branch = branch
        start_final_assessment(s)
        record_check(s, "s1", "pass", kind="integrative")
        record_check(s, "s1", "pass")
        switch_branch(s, "b")
        remove_subskill(s, "s2")
        switch_branch(s, "a")
        self.assertEqual((s.phase, s.completed_branches), ("completed", ["a"]))

    def test_lowering_a_level_ends_the_final(self) -> None:
        s = placed(s1=4, s2=4, s3=4)
        start_final_assessment(s)
        record_check(s, "s1", "pass")
        record_check(s, "s2", "partial")
        apply_user_requested_override(s, "level", True, "s1 is fine", subskill_id="s1", new_level=5)
        self.assertEqual(s.phase, "final_assessment")
        apply_user_requested_override(s, "level", True, "forgot it", subskill_id="s1", new_level=3)
        fa = s.final_assessment
        self.assertEqual((s.phase, s.current_focus), ("teaching", "s1"))
        self.assertEqual((fa.active, fa.passed_subskills, fa.passed_at, fa.follow_up), (False, [], {}, ""))


class TestStateGuards(unittest.TestCase):
    def test_adding_an_unlearned_skill_reopens_its_finished_branch(self) -> None:
        for phase in ("teaching", "completed"):
            with self.subTest(phase=phase):
                s = placed(s1=3, s2=4, s3=4)
                s.branches, s.active_branch, s.completed_branches = {"a": "A", "b": "B"}, "a", ["b"]
                for sub, branch in zip(s.subskills, "abb"):
                    sub.branch = branch
                s.phase = phase
                add_subskill(s, "known", "Known", level=4, branch="b")
                self.assertEqual(s.completed_branches, ["b"])
                add_subskill(s, "new", "New", branch="b")
                self.assertEqual((s.phase, s.completed_branches), (phase, []))

    def test_blank_and_reserved_values_are_refused(self) -> None:
        s = placed(s1=1, s2=1, s3=1)
        before = s.to_dict()
        for call in (
            lambda: add_subskill(s, " ", "Name"),
            lambda: add_subskill(s, INTEGRATIVE, "Name"),
            lambda: add_subskill(s, "new", "  "),
            lambda: add_subskill(s, "new", "Name", level=True),
            lambda: add_misconception(s, "s1", " "),
            lambda: add_thesis(s, "s1", ""),
        ):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(s.to_dict(), before)

    def test_unknown_and_retired_fields_survive_a_save(self) -> None:
        s = placed(s1=1, s2=1, s3=1)
        add_misconception(s, "s1", "Lists start at 1")
        data = s.to_dict()
        data["later"] = {"a": [1]}
        data["subskills"][0]["devil_advocate_held"] = 2
        data["misconceptions"][0]["resolution_note"] = "old note"
        self.assertEqual(Session.from_dict(data).to_dict(), data)
        for key in ("slug", "topic", "created_at", "updated_at"):
            with self.subTest(key), self.assertRaises((KeyError, TypeError)):
                Session.from_dict({k: v for k, v in data.items() if k != key})

    def test_recall_alone_never_reaches_level_4(self) -> None:
        s = placed(focus="s1", at=day(0), s1=3, s2=4, s3=4)
        with clock(day(1)):
            for _ in range(3):
                record_check(s, "s1", "pass", kind="recall")
            with self.assertRaisesRegex(ValueError, "applied check"):
                promote_subskill(s, "s1", "knows the words")
            record_check(s, "s1", "pass", kind="apply")
            self.assertEqual(promote_subskill(s, "s1", "used it")["new_level"], 4)

    def test_skip_review_override_only_puts_the_review_off(self) -> None:
        s = placed(focus="s2", at=day(0), s1=4, s2=1, s3=1)
        self.assertEqual(next_action(s, now=day(5))["action"], "STEALTH_REVIEW")
        with self.assertRaisesRegex(ValueError, "subskill_id"):
            apply_user_requested_override(s, "skip_review", True, "not today")
        with clock(day(5)):
            entry = apply_user_requested_override(s, "skip_review", True, "not today", subskill_id="s1")
        sub = s.get_subskill("s1")
        self.assertEqual((entry["action"], entry["subskill_id"]), ("skip_review", "s1"))
        self.assertEqual((s.last_stealth_review_turn, sub.last_reviewed_turn), (s.turn, s.turn))
        self.assertEqual((sub.level, sub.review_stage, sub.last_checked_at), (4, 0, day(0).astimezone(timezone.utc).isoformat()))
        self.assertEqual(next_action(s, now=day(5))["action"], "TEACH_FOCUS")
        self.assertEqual(next_action(s, now=day(6))["action"], "STEALTH_REVIEW")


class TestMissStreaks(unittest.TestCase):
    def misses(self, s: Session) -> int:
        return misses_in_a_row(s, "s1", datetime.now(timezone.utc))

    def test_caving_is_a_miss(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        record_check(s, "s1", "fail")
        record_check(s, "s1", "pass", devil_advocate="caved")
        self.assertEqual(self.misses(s), 2)
        self.assertIn("2 misses in a row", next_action(s)["recommendation"])
        self.assertIn("3 misses in a row", " ".join(record_check(s, "s1", "fail").guidance))

    def test_a_level_override_starts_the_count_again(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        for _ in range(2):
            record_check(s, "s1", "fail")
        apply_user_requested_override(s, "level", True, "other skill", subskill_id="s2", new_level=3)
        self.assertEqual(self.misses(s), 2)
        apply_user_requested_override(s, "level", True, "start lower", subskill_id="s1", new_level=1)
        self.assertEqual(self.misses(s), 0)
        self.assertNotIn("explanation is allowed now", " ".join(record_check(s, "s1", "fail").guidance))

    def test_level_override_clears_pending_review_follow_up_and_parked_final(self) -> None:
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        rest(s, "s2")
        record_check(s, "s2", "partial", is_review=True)
        self.assertEqual(next_action(s)["action"], "REVIEW_FOLLOW_UP")
        apply_user_requested_override(s, "level", True, "set to 3", subskill_id="s2", new_level=3)
        self.assertEqual(next_action(s)["action"], "TEACH_FOCUS")
        # A subsequent partial review within 3h gets its own follow-up, and a second partial lapses.
        record_check(s, "s2", "partial", is_review=True)
        self.assertEqual(next_action(s)["action"], "REVIEW_FOLLOW_UP")
        record_check(s, "s2", "partial", is_review=True)
        self.assertEqual(s.get_subskill("s2").level, 2)
        self.assertEqual(s.get_subskill("s2").lapses, 1)

        b = Session(
            slug="branched", topic="Branched", created_at="", updated_at="",
            branches={"a": "A", "b": "B"}, active_branch="a", phase="teaching",
            subskills=[
                Subskill("a1", "A1", branch="a", level=4, diagnostic_level=3),
                Subskill("a2", "A2", branch="a", level=4, diagnostic_level=3),
                Subskill("b1", "B1", branch="b", level=0),
            ],
            current_focus="a1",
        )
        start_final_assessment(b)
        record_check(b, "a1", "pass")
        record_check(b, "a2", "partial")
        switch_branch(b, "b")
        self.assertEqual(b.phase, "diagnostic")
        apply_user_requested_override(b, "level", True, "revisit a1", subskill_id="a1", new_level=2)
        # Overriding a parked branch must not skip the active branch's diagnostic.
        self.assertEqual(b.phase, "diagnostic")
        switch_branch(b, "a")
        self.assertEqual(b.phase, "teaching")
        self.assertFalse(b.final_assessment.active)
        self.assertEqual(b.final_assessment.passed_subskills, [])
        self.assertEqual(b.final_assessment.follow_up, "")

    def test_help_after_a_miss_keeps_the_next_pass_prompted(self) -> None:
        for hours, steps in (
            (4, [("fail", {})]),
            (0, [("fail", {}), ("pass", {"recall": "scaffold"})]),
            (0, [("pass", {"devil_advocate": "caved"})]),
        ):
            with self.subTest(hours=hours, steps=steps):
                s = placed(focus="s1", at=day(0), s1=2, s2=4, s3=4)
                with clock(day(0, 13)):
                    for outcome, extra in steps:
                        record_check(s, "s1", outcome, **extra)
                with clock(day(0, 13 + hours)):
                    self.assertEqual(record_check(s, "s1", "pass").check.recall, "prompted")

    def test_only_lesson_replies_ask_about_what_was_just_covered(self) -> None:
        def reply(s: Session) -> tuple[str, bool]:
            plan = next_action(s)
            return plan["action"], "what you just covered" in " ".join(plan["reply"])

        s = placed(focus="s1", s1=2, s2=4, s3=4)
        self.assertEqual(reply(s), ("TEACH_FOCUS", True))
        for _ in range(2):
            record_check(s, "s1", "fail")
            self.assertEqual(reply(s), ("TEACH_FOCUS", True))
        s = placed(focus="s1", s1=2, s2=4, s3=4)
        rest(s, "s2")
        self.assertEqual(reply(s), ("STEALTH_REVIEW", False))
        s = placed(s1=4, s2=4, s3=4)
        start_final_assessment(s)
        self.assertEqual(reply(s), ("FINAL_ASSESSMENT_QUESTION", False))


class TestPrintedCommandQuoting(unittest.TestCase):
    def test_printed_commands_single_quote_text(self) -> None:
        s = make_session()
        diagnostic = next_action(s)["log_with"]
        set_destination(s, "Why?")
        destination = next_action(s)["log_with"]
        s = placed(focus="s1", s1=1, s2=4, s3=4)
        check = next_action(s)["log_with"]
        record_check(s, "s1", "fail")
        saved = " ".join(record_check(s, "s1", "fail").guidance)
        for text, flags in (
            (diagnostic, ("question", "answer", "note")),
            (destination, ("answer",)),
            (check, ("question", "answer", "note")),
            (saved, ("note",)),
        ):
            for flag in flags:
                self.assertIn(f"--{flag} '<", text)
                self.assertNotIn(f'--{flag} "', text)

    def test_shell_saves_dollars_and_backticks_verbatim(self) -> None:
        answer = "a $10 bill and `echo hi`"
        root = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as state:
            tutor = f"./tutor --state-dir {shlex.quote(state)} "

            def sh(command: str) -> str:
                done = subprocess.run(
                    ["/bin/sh", "-c", command.replace("./tutor ", tutor, 1)],
                    cwd=root, capture_output=True, text=True,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                return done.stdout

            sh("./tutor init t --topic T --mode exact --subskill x:X")
            out = sh("./tutor place t x=2")
            command = out.split("LOG WITH: ", 1)[1].splitlines()[0].split(" [")[0]  # drop optional flags
            for old, new in (
                ("pass|partial|fail", "pass"),
                ("unprompted|prompted", "unprompted"),
                ("<what you asked>", answer),
                ("<their words>", answer),
                ("<what it shows>", answer),
            ):
                self.assertIn(old, command)
                command = command.replace(old, new)
            sh(command)
            saved = json.loads((Path(state) / "t.json").read_text())
        check = saved["checks"][-1]
        self.assertEqual([check["question"], check["answer"], check["note"]], [answer] * 3)


if __name__ == "__main__":
    unittest.main()
