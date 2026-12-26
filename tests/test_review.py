"""Mixed review across courses: picking, grading, follow-ups, and the CLI."""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tutor_engine import review
from tutor_engine.assessment import misses_in_a_row
from tutor_engine.cli import main as cli_main
from tutor_engine.models import CheckRecord, FinalAssessmentState, Session, Subskill, Thesis, next_day
from tutor_engine.rules import (
    apply_user_requested_override,
    next_action,
    record_check,
    record_explanation,
    set_encompass,
    set_focus,
    start_final_assessment,
)
from tutor_engine.storage import SessionStore

NOW = datetime.now(timezone.utc)


def ago(**delta: float) -> str:
    return (NOW - timedelta(**delta)).isoformat()


def skill(sid: str, days: float = 10, **fields) -> Subskill:
    defaults = dict(
        id=sid, name=sid.title(), level=3, diagnostic_level=3, total_passes=2, review_stage=1,
        last_checked_at=ago(days=days), last_reviewed_at=ago(days=days), last_checked_turn=5, last_reviewed_turn=5,
    )
    return Subskill(**{**defaults, **fields})


def course(slug: str, *skills: Subskill, **fields) -> Session:
    defaults = dict(
        topic=slug.title(), created_at=ago(days=30), updated_at=ago(days=10), phase="teaching", turn=9,
        subskills=list(skills),
    )
    return Session(slug=slug, **{**defaults, **fields})


def log(sessions: list[Session], slug: str, sid: str, outcome: str = "pass", minutes: float = 0, **fields) -> CheckRecord:
    session = next(s for s in sessions if s.slug == slug)
    gap = "" if outcome == "pass" else "missed the cause"
    return review.log_cold(
        session, sid, outcome, f"Why {sid}?", gap, now=NOW + timedelta(minutes=minutes), sessions=sessions, **fields
    )


def picked(sessions: list[Session], minutes: float = 0) -> tuple[str, str] | None:
    pick = review.pick_next(sessions, NOW + timedelta(minutes=minutes))
    return (pick.session.slug, pick.sub.id) if pick else None


class TestPicking(unittest.TestCase):
    def test_pick_is_repeatable_and_ignores_course_order(self) -> None:
        sessions = [course(slug, skill("one"), skill("two")) for slug in ("b", "a", "c")]
        self.assertEqual(picked(sessions), ("a", "one"))
        self.assertEqual(picked(sessions[::-1]), ("a", "one"))
        self.assertEqual(review.render_review(sessions, NOW), review.render_review(sessions, NOW))

    def test_courses_interleave_with_the_most_overdue_first(self) -> None:
        sessions = [course("a", *(skill(f"a{i}", days=60) for i in range(5))),
                    course("b", *(skill(f"b{i}") for i in range(2))),
                    course("c", skill("c0", days=4))]
        order = []
        for minute in range(5):
            slug, sid = picked(sessions, minute)
            order.append(slug)
            log(sessions, slug, sid, minutes=minute)
        self.assertEqual(order, ["a", "b", "a", "b", "a"])

    def test_one_course_alone_can_fill_a_block(self) -> None:
        sessions = [course("a", *(skill(f"a{i}") for i in range(4)))]
        for minute in range(4):
            log(sessions, *picked(sessions, minute), minutes=minute)
        self.assertIsNone(picked(sessions, 5))

    def test_ranking_prefers_overdue_then_knockouts_then_recent_lessons(self) -> None:
        self.assertEqual(picked([course("a", skill("x", days=4)), course("b", skill("y", days=8))]), ("b", "y"))

        broad = course("b", skill("base"), skill("broad"))
        set_encompass(broad, "broad", "base", 1.0)
        self.assertEqual(picked([course("a", skill("x")), broad]), ("b", "broad"))

        recent = course("b", skill("y"))
        recent.checks = [CheckRecord("chk-0001", 5, ago(days=1), "y", "teaching", "pass", "apply", "unprompted")]
        self.assertEqual(picked([course("a", skill("x")), recent]), ("b", "y"))

    def test_who_is_eligible(self) -> None:
        cases = [
            ("current focus", {"current_focus": "x"}, {}, True),
            ("other branch", {"active_branch": "main", "branches": {"main": "M", "side": "S"}}, {"branch": "side"}, True),
            ("completed course", {"phase": "completed"}, {}, True),
            ("level 1 after a lapse", {}, {"level": 1, "lapses": 1}, True),
            ("level 0 after lapses", {}, {"level": 0, "lapses": 2}, True),
            ("level 1", {}, {"level": 1}, False),
            ("placed at 3, never checked", {}, {"total_passes": 0}, True),
            ("placed at 3, slipped since", {}, {"total_passes": 0, "level": 2, "total_fails": 1, "lapses": 1}, True),
            ("placed below 3", {}, {"total_passes": 0, "diagnostic_level": 2}, False),
            ("checked but never passed", {}, {"total_passes": 0, "total_fails": 1, "diagnostic_level": 2}, False),
            ("checked 5h ago", {}, {"last_checked_at": ago(hours=5)}, False),
            ("interval not reached", {}, {"review_stage": 4}, False),
            ("many turns but few days", {"turn": 500}, {"review_stage": 4}, False),
            ("penalty shortens the wait", {}, {"review_stage": 3, "upward_penalty": 1.0}, True),
            ("diagnostic", {"phase": "diagnostic"}, {}, False),
            ("final assessment", {"phase": "final_assessment"}, {}, False),
            ("parked assessment", {"branch_assessments": {"side": FinalAssessmentState(active=True)}},
             {"branch": "side"}, False),
            ("another branch in its diagnostic", {"phase": "diagnostic", "active_branch": "main"}, {"branch": "side"}, True),
            ("its branch in its diagnostic", {"phase": "diagnostic", "active_branch": "side"}, {"branch": "side"}, False),
            ("another branch in its final", {"phase": "final_assessment", "active_branch": "main"}, {"branch": "side"}, True),
            ("its branch in its final", {"phase": "final_assessment", "active_branch": "side"}, {"branch": "side"}, False),
            ("reviews off", {"review_active": False}, {}, False),
        ]
        for label, course_fields, skill_fields, expected in cases:
            with self.subTest(label):
                session = course("a", skill("x", **skill_fields), **course_fields)
                self.assertEqual(bool(review.eligible(session, NOW)), expected)

    def test_checkpoint_after_five_then_the_count_restarts(self) -> None:
        sessions = [course(slug, *(skill(f"{slug}{i}") for i in range(2))) for slug in "abc"]
        for minute in range(5):
            log(sessions, *picked(sessions, minute), minutes=minute)
        view = review.render_review(sessions, NOW + timedelta(minutes=5))
        for text in ("CHECKPOINT: 5 questions", "RECAP", "stop here or five more?", "ASK 1/5"):
            self.assertIn(text, view)
        log(sessions, *picked(sessions, 5), minutes=5)
        last = review.render_review(sessions, NOW + timedelta(minutes=6))
        self.assertIn("NOTHING DUE", last)
        self.assertIn("First, on their last answer:", last)

    def test_sitting_ends_after_a_three_hour_gap(self) -> None:
        sessions = [course("a", skill("x"), skill("y"), skill("z"))]
        log(sessions, "a", "x")
        log(sessions, "a", "y", "partial", minutes=170)
        for minutes, size in ((340, 2), (351, 0)):
            self.assertEqual(len(review.sitting(sessions, NOW + timedelta(minutes=minutes))), size)
        later = NOW + timedelta(minutes=351)
        self.assertEqual(review.pending_repairs(sessions, later), [])
        self.assertIn("ASK 1/5", review.render_review(sessions, later))
        log(sessions, "a", "z", minutes=351)
        self.assertEqual(len(review.sitting(sessions, later)), 1)

    def test_nothing_due_says_what_is_next(self) -> None:
        sessions = [course("a", skill("x", days=1))]
        view = review.render_review(sessions, NOW)
        self.assertIn("NOTHING DUE", view)
        self.assertIn("Next review: a / x", view)
        self.assertIn("No review is coming up", review.render_review([], NOW))


class TestGrading(unittest.TestCase):
    def test_level_and_stage_effects(self) -> None:
        # first answer, follow-up, level, stage, lapses, evidence kept, (passes, partials, fails)
        cases = [
            ("pass", None, 3, 2, 0, 2, (3, 0, 0)),
            ("partial", None, 3, 0, 0, 1, (2, 1, 0)),
            ("partial", "pass", 3, 0, 0, 1, (2, 1, 0)),
            ("partial", "fail", 2, 0, 1, 0, (2, 1, 0)),
            ("fail", None, 2, 0, 1, 0, (2, 0, 1)),
            ("fail", "pass", 2, 0, 1, 0, (2, 0, 1)),
            ("fail", "fail", 2, 0, 1, 0, (2, 0, 1)),
        ]
        for outcome, repair, level, stage, lapses, evidence, tallies in cases:
            with self.subTest(outcome=outcome, repair=repair):
                sub = skill("x", evidence_since_level=[{"kind": "apply", "recall": "unprompted"}],
                            facets={"f": "Facet"}, covered_facets=["f"], implicit_review_credit=0.7)
                session = course("a", sub)
                check = log([session], "a", "x", outcome, facet="f")
                self.assertEqual((check.mixed, check.is_review, check.recall), ("cold", True, "unprompted"))
                if repair:
                    fix = review.log_repair(session, "x", repair, "And now?", "still off", now=NOW + timedelta(minutes=1))
                    self.assertEqual((fix.mixed, fix.is_review, fix.recall), ("repair", False, "post_explanation"))
                    with self.assertRaisesRegex(ValueError, "No follow-up is waiting"):
                        review.log_repair(session, "x", "pass", "Again?", now=NOW + timedelta(minutes=2))
                self.assertEqual((sub.level, sub.review_stage, sub.lapses), (level, stage, lapses))
                self.assertEqual(len(sub.evidence_since_level), evidence)
                self.assertEqual((sub.total_passes, sub.total_partials, sub.total_fails), tallies)
                self.assertEqual(sub.last_reviewed_at, NOW.isoformat())
                self.assertEqual((sub.covered_facets, sub.implicit_review_credit), ([], 0.0) if lapses else (["f"], 0.7))

    def test_pass_ignores_an_old_explanation_and_clears_penalties(self) -> None:
        sub = skill("x", just_explained_turn=9, upward_penalty=1.0, consecutive_failures=2)
        check = log([course("a", sub)], "a", "x")
        self.assertEqual(check.recall, "unprompted")
        self.assertEqual((sub.upward_penalty, sub.consecutive_failures), (0.0, 0))

    def test_embodied_levels_survive_a_miss(self) -> None:
        for level in (4, 2):
            with self.subTest(level=level):
                sub = skill("x", level=level, evidence_since_level=[{"kind": "exercise"}])
                session = course("a", sub, embodied=True, last_promotion={"id": "x"})
                log([session], "a", "x", "fail")
                self.assertEqual((sub.level, len(sub.evidence_since_level), sub.lapses), (level, 1, 1))
                self.assertIsNotNone(session.last_promotion)

    def test_a_repaired_miss_does_not_block_a_final_assessment(self) -> None:
        for when in ("before", "during"):  # during: a miss logged while the assessment sat on another branch
            sub = skill("x", level=4)
            session = course("a", sub, embodied=True)
            if when == "during":
                start_final_assessment(session)
                sub.consecutive_failures = 1
            else:
                log([session], "a", "x", "fail")
                review.log_repair(session, "x", "pass", "And now?", now=NOW + timedelta(minutes=1))
                start_final_assessment(session)
            record_check(session, "x", "pass")
            self.assertEqual(session.final_assessment.passed_subskills, ["x"])

    def test_a_lesson_retry_after_a_review_miss_is_not_unprompted(self) -> None:
        for outcome in ("fail", "partial"):
            session = course("a", skill("x", level=4))
            log([session], "a", "x", outcome)
            review.log_repair(session, "x", "pass", "And now?", now=NOW)
            self.assertEqual(record_check(session, "x", "pass").check.recall, "prompted")

    def test_mixed_misses_after_an_explanation_count_in_the_lesson(self) -> None:
        session = course("a", skill("x"), current_focus="x")
        for _ in range(2):
            session.checks.append(CheckRecord("chk", session.turn, ago(minutes=5), "x", "teaching", "fail", "apply", "unprompted"))
        with patch("tutor_engine.assessment.utc_now_iso", return_value=ago(days=2)):
            record_explanation(session, "x")
        self.assertEqual(misses_in_a_row(session, "x", NOW), 0)  # both came before it
        log([session], "a", "x", "partial")
        self.assertEqual(misses_in_a_row(session, "x", NOW), 1)
        review.log_repair(session, "x", "fail", "And now?", "still off", now=NOW)
        self.assertEqual(misses_in_a_row(session, "x", NOW), 2)
        self.assertIn("2 misses in a row", next_action(session, now=NOW)["recommendation"])

    def test_practice_days_after_a_miss_is_not_a_retry(self) -> None:
        for hours, recall in ((1, "prompted"), (24, "unprompted")):
            session = course("a", skill("x", consecutive_failures=1, last_checked_at=ago(hours=hours)))
            self.assertEqual(record_check(session, "x", "pass").check.recall, recall)

    def test_a_follow_up_lapses_when_the_skill_moves_on(self) -> None:
        def assess(session: Session) -> None:
            session.phase = "final_assessment"

        def park(session: Session) -> None:
            session.subskills[0].branch = "side"
            session.branch_assessments = {"side": FinalAssessmentState(active=True)}

        def fail_final(session: Session) -> None:
            start_final_assessment(session)
            record_check(session, "x", "fail")
            session.subskills[0].level = 4  # only the stale follow-up could lower it again

        def lesson_pass(session: Session) -> None:
            record_check(session, "x", "pass", recall="prompted")

        def override(session: Session) -> None:
            apply_user_requested_override(session, "level", True, "knows it", subskill_id="x", new_level=4)

        def pass_course(session: Session) -> None:
            apply_user_requested_override(session, "pass_final", True, "done")

        for change in (assess, park, fail_final, lesson_pass, override, pass_course):
            with self.subTest(change.__name__):
                session = course("a", skill("x", level=4))
                log([session], "a", "x", "partial")
                change(session)
                self.assertEqual(review.pending_repairs([session], NOW), [])
                with self.assertRaisesRegex(ValueError, "No follow-up"):
                    review.log_repair(session, "x", "fail", "And now?", "still off", now=NOW)
                self.assertEqual(session.get_subskill("x").level, 4)

    def test_passing_one_branch_keeps_another_branchs_follow_up(self) -> None:
        for active, waiting in (("rhythm", 1), ("harmony", 0)):
            session = course("a", skill("x", branch="harmony"), skill("y", branch="rhythm"),
                             active_branch=active, branches={"harmony": "H", "rhythm": "R"})
            log([session], "a", "x", "partial")
            apply_user_requested_override(session, "pass_final", True, "done")
            self.assertEqual(len(review.pending_repairs([session], NOW)), waiting)

    def test_refreshing_or_explaining_a_skill_keeps_its_follow_up(self) -> None:
        session = course("a", skill("x", implicit_review_credit=0.9), skill("y"))
        set_encompass(session, "y", "x", 0.9)
        log([session], "a", "x", "partial")
        record_check(session, "y", "pass")
        record_explanation(session, "x")
        self.assertEqual(len(review.pending_repairs([session], NOW)), 1)

    def test_a_skill_just_explained_can_be_logged_as_a_miss_only(self) -> None:
        sub = skill("x")
        session, checked = course("a", sub), sub.last_checked_at
        record_explanation(session, "x")
        self.assertEqual((review.eligible(session), sub.last_checked_at), ([], checked))
        with self.assertRaisesRegex(ValueError, "just explained"):
            review.log_cold(session, "x", "pass", "Why?")
        review.log_cold(session, "x", "fail", "Why?", "asked to be told")
        self.assertEqual(sub.level, 2)

    def test_a_miss_never_returns_the_same_day(self) -> None:
        morning = NOW.astimezone().replace(hour=6, minute=0)
        sub = skill("x", total_passes=1, total_fails=3)
        session = course("a", sub)
        review.log_cold(session, "x", "fail", "Why?", "gap", now=morning)
        self.assertEqual(review.eligible(session, morning.replace(hour=23, minute=59)), [])
        self.assertEqual(review.eligible(session, morning + timedelta(days=1)), [sub])

    def test_a_follow_up_after_midnight_starts_the_wait_again(self) -> None:
        late = NOW.astimezone().replace(hour=23, minute=59)
        sub = skill("x", total_passes=1, total_fails=3)
        session = course("a", sub)
        review.log_cold(session, "x", "partial", "Why?", "gap", now=late)
        review.log_repair(session, "x", "fail", "And now?", "gap", now=late + timedelta(minutes=2))
        self.assertEqual(review.eligible(session, late + timedelta(hours=23)), [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs tzset")
    def test_next_day_is_local_midnight_across_clock_changes(self) -> None:
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "America/Los_Angeles"}):
            time.tzset()
            for month, day in ((11, 1), (3, 8)):
                start = datetime(2026, month, day, 0, 5).astimezone()
                self.assertEqual(next_day(start), datetime(2026, month, day + 1).astimezone())

    def test_focusing_a_new_skill_reopens_its_finished_branch(self) -> None:
        session = course("a", skill("new", level=0, total_passes=0, branch="m"), phase="completed",
                         active_branch="m", branches={"m": "M"}, completed_branches=["m"])
        self.assertNotIn("slipped", next_action(session)["recommendation"])
        set_focus(session, "new")
        self.assertEqual((session.phase, session.completed_branches), ("teaching", []))

    def test_focusing_a_slipped_skill_reopens_a_finished_course(self) -> None:
        session = course("a", skill("x", level=4, branch="m"), phase="completed", active_branch="m",
                         branches={"m": "M"}, completed_branches=["m"])
        self.assertNotIn("slipped", next_action(session)["recommendation"])
        set_focus(session, "x")
        self.assertEqual(session.phase, "completed")
        log([session], "a", "x", "fail")
        self.assertIn("run './tutor focus a x'", next_action(session)["recommendation"])
        session.active_branch, session.branches = "n", {"m": "M", "n": "N"}
        self.assertIn("run './tutor branch a m' then './tutor focus a x'", next_action(session)["recommendation"])
        session.active_branch = "m"
        set_focus(session, "x")
        self.assertEqual((session.phase, session.completed_branches, next_action(session)["action"]),
                         ("teaching", [], "TEACH_FOCUS"))

    def test_a_miss_leaves_the_parked_course_where_it_was(self) -> None:
        session = course(
            "a", skill("x", level=4, branch="side"), skill("y", branch="main"), phase="completed",
            active_branch="main", branches={"main": "M", "side": "S"}, completed_branches=["main", "side"],
            current_focus="y", last_stealth_review_turn=3,
        )
        fields = ("turn", "active_branch", "current_focus", "phase", "completed_branches", "last_stealth_review_turn")
        before = {f: session.to_dict()[f] for f in fields}
        before["completed_branches"] = list(before["completed_branches"])
        log([session], "a", "x", "fail")
        self.assertEqual({f: session.to_dict()[f] for f in fields}, before)
        self.assertEqual(session.get_subskill("x").level, 3)

    def test_refusals_change_nothing_and_name_the_next_command(self) -> None:
        sessions = [course("a", skill("x"), skill("y")), course("b", skill("z"), skill("off", days=0))]
        cases = [
            ("--question", dict(question=" ")),
            ("--gap", dict(outcome="fail")),
            ("exercise", dict(kind="exercise")),
            ("integrative", dict(kind="integrative")),
        ]
        for message, change in cases:
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                review.log_cold(sessions[0], "x", now=NOW, **{"outcome": "pass", "question": "Why?", **change})
        with self.assertRaisesRegex(ValueError, "already reviewed.*run './tutor review'"):
            log(sessions, "b", "off")
        self.assertFalse(sessions[0].checks or sessions[1].checks)

        log(sessions, "a", "x", "partial")
        with self.assertRaisesRegex(ValueError, "review fix a x"):
            log(sessions, "b", "z", minutes=1)
        with self.assertRaisesRegex(ValueError, "No follow-up is waiting on 'b/z'"):
            review.log_repair(sessions[1], "z", "pass", "Why?", now=NOW, sessions=sessions)
        with self.assertRaisesRegex(ValueError, "--gap"):
            review.log_repair(sessions[0], "x", "fail", "Why?", now=NOW, sessions=sessions)

    def test_duplicate_log_is_refused(self) -> None:
        sessions = [course("a", skill("x"))]
        log(sessions, "a", "x")
        with self.assertRaisesRegex(ValueError, "already reviewed"):
            log(sessions, "a", "x", minutes=1)
        self.assertEqual(len(sessions[0].checks), 1)

    def test_skips_expire_undo_and_release_a_follow_up(self) -> None:
        session = course("a", skill("x"), skill("y"))
        review.set_skip(session, "*", now=NOW)
        self.assertEqual(review.eligible(session, NOW + timedelta(hours=11)), [])
        self.assertEqual(len(review.eligible(session, NOW + timedelta(hours=12))), 2)
        review.set_skip(session, "x", now=NOW + timedelta(hours=13))
        self.assertEqual(list(session.review_skips), ["x"])  # the expired course skip is gone
        review.set_skip(session, "x", undo=True, now=NOW)
        self.assertEqual(session.review_skips, {})

        log([session], "a", "x", "partial")
        self.assertEqual(len(review.pending_repairs([session], NOW)), 1)
        review.set_skip(session, "x", now=NOW)
        self.assertEqual(review.pending_repairs([session], NOW), [])
        with self.assertRaises(KeyError):
            review.set_skip(session, "nope", now=NOW)

    def test_retention_counts_only_later_day_unprompted_answers(self) -> None:
        def check(days: float, outcome: str = "pass", recall: str = "unprompted", **fields) -> CheckRecord:
            return CheckRecord(f"chk-{days}", 1, ago(days=days), "x", "teaching", outcome, "apply", recall, **fields)

        session = course("a", skill("x"))
        self.assertEqual(review.retention_line([session]), "")
        session.checks = [
            check(60), check(59.99), check(20), check(17, "fail"), check(8, recall="prompted"),
            check(5, devil_advocate="caved"),
        ]
        self.assertEqual(review.retention([session]), {"1-6 days": (0, 2), "7-29 days": (0, 0), "30+ days": (1, 1)})
        self.assertEqual(review.retention_line([session]), "Held from memory: 0 of 2 after 1-6 days, 1 of 1 after 30+ days.")

    def test_retention_leaves_out_answers_given_right_after_an_explanation(self) -> None:
        session = course("a", skill("x"))
        session.checks = [CheckRecord("chk-0001", 1, ago(days=8), "x", "teaching", "pass", "apply", "unprompted")]
        session.explained_at["x"] = ago(hours=1)
        self.assertEqual(record_check(session, "x", "pass").check.rested_days, 0)
        self.assertEqual(review.retention_line([session]), "")

        session = course("a", skill("x"))
        session.checks = [CheckRecord("chk-0001", 1, ago(days=8), "x", "teaching", "pass", "apply", "unprompted")]
        check = log([session], "a", "x")
        self.assertEqual(review.retention([session])["7-29 days"], (1, 1))
        session.checks.pop(0)  # placed and never checked before: still an answer from memory
        self.assertEqual(review.retention([session])["7-29 days"], (1, 1))
        self.assertGreater(check.rested_days, 1)
        self.assertNotEqual(review.retention_line([session]), "")

    def test_a_repair_does_not_disturb_the_advisor(self) -> None:
        def advice(session: Session) -> tuple:
            plan = next_action(session, now=NOW)
            return plan["action"], plan["recommendation"]

        session = course("a", skill("x", days=0, consecutive_failures=1, last_reviewed_turn=9, total_partials=1),
                         current_focus="x")
        session.checks = [
            CheckRecord("chk-0001", 9, ago(hours=1), "x", "teaching", "partial", "apply", "unprompted",
                        is_review=True, mixed="cold", question="Q", note="gap")
        ]
        before = advice(session)
        self.assertEqual(before[0], "TEACH_FOCUS")
        review.log_repair(session, "x", "pass", "And now?", now=NOW)
        self.assertEqual(advice(session), before)


class TestReviewFixes(unittest.TestCase):
    def test_caving_on_a_review_is_a_partial(self) -> None:
        sub = skill("x", facets={"f": "Facet"})
        session = course("a", sub, skill("dep"), current_focus="dep")
        record_check(session, "x", "pass", is_review=True, devil_advocate="caved", facet="f")
        self.assertEqual((sub.level, sub.review_stage, sub.lapses), (3, 0, 0))
        self.assertEqual((sub.total_passes, sub.total_partials, sub.covered_facets), (2, 1, []))
        self.assertEqual((sub.evidence_since_level, session.current_focus), ([], "dep"))

    def test_mixed_review_passes_count_as_later_day_evidence(self) -> None:
        sub = skill("x")
        session = course("a", sub)
        log([session], "a", "x")
        self.assertEqual([e["cold"] for e in sub.evidence_since_level], [True])

    def test_lesson_questions_are_listed_as_already_used(self) -> None:
        session = course("a", skill("x"))
        session.checks = [
            CheckRecord(f"chk-{i}", i, ago(days=10), "x", "teaching", "pass", "apply", "unprompted",
                        question=f"Question {i}?", note="a note")
            for i in range(3)
        ]
        view = review.render_review([session], NOW)
        self.assertIn("Question 1?", view)
        self.assertIn("Question 2?", view)
        self.assertNotIn("a note", view)

    def test_completed_course_keeps_focus_while_still_at_target(self) -> None:
        session = course("a", skill("x", level=5), skill("y", level=4), phase="completed", current_focus=None)
        record_check(session, "x", "fail", is_review=True)
        self.assertEqual((session.phase, session.current_focus), ("completed", None))
        record_check(session, "x", "fail", is_review=True)
        self.assertEqual((session.phase, session.current_focus), ("teaching", "x"))


class TestReviewCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        store = SessionStore(self.dir)
        for session in (course("alg", skill("groups"), mode="open"), course("bio", skill("cells"))):
            store.save(session)

    def cli(self, *args: str, code: int = 0) -> str:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            got = cli_main(["--state-dir", str(self.dir), *args])
        self.assertEqual(got, code, err.getvalue())
        return out.getvalue() if code == 0 else err.getvalue()

    def snapshot(self) -> dict[str, bytes]:
        return {str(p.relative_to(self.dir)): p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}

    def test_miss_is_found_again_then_fixed(self) -> None:
        self.assertIn("ASK 1/5: Alg, alg / groups", self.cli("review"))
        view = self.cli("review", "log", "alg", "groups", "--outcome", "partial", "--question", "Why inverses?",
                        "--gap", "forgot identity", "--add-mc", "Thinks inverses are optional")
        repair = self.cli("review")  # a new process and store find the same follow-up
        self.assertTrue(view.endswith(repair))
        for text in ("REPAIR", "Why inverses?", "forgot identity", "ONE narrower follow-up", "./tutor review fix alg groups"):
            self.assertIn(text, repair)
        self.assertIn("review fix alg groups", self.cli(
            "review", "log", "bio", "cells", "--outcome", "pass", "--question", "Why?", code=1))

        self.assertIn("ASK 2/5: Bio", self.cli(
            "review", "fix", "alg", "groups", "--outcome", "pass", "--question", "What undoes 3?"))
        self.assertIn("alg / groups: fixed after a hint", self.cli("review", "recap"))
        history = self.cli("history", "alg")
        for text in ("[MIXED]", "[REPAIR]", "Q: Why inverses?", "Q: What undoes 3?"):
            self.assertIn(text, history)
        self.assertEqual(len(SessionStore(self.dir).load("alg").misconceptions), 1)

    def test_an_answer_warns_once_and_shows_what_a_fresh_read_shows(self) -> None:
        (self.dir / "bad.json").write_text("{", encoding="utf-8")
        texts = ("--question", "Why {}?", "--gap", "forgot the cause")
        for action, outcome in (("log", "partial"), ("fix", "fail")):
            out, err = io.StringIO(), io.StringIO()
            question = [text.format(action) for text in texts]
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(cli_main([
                    "--state-dir", str(self.dir), "review", action, "alg", "groups", "--outcome", outcome, *question,
                ]), 0)
            self.assertEqual(err.getvalue().count("damaged session 'bad'"), 1)
            self.assertTrue(out.getvalue().endswith(self.cli("review")), "must match what a fresh read shows")

    def test_read_only_views_write_nothing(self) -> None:
        before = self.snapshot()
        for args in ((), ("list",), ("recap",)):
            self.cli("review", *args)
        self.assertEqual(self.snapshot(), before)

    def test_ask_shows_the_context_a_tutor_needs(self) -> None:
        store = SessionStore(self.dir)
        session = store.load("alg")
        session.embodied = True
        sub = session.subskills[0]
        sub.description, sub.facets, sub.covered_facets = "Closure to inverses", {"inv": "Inverses", "id": "Identity"}, ["inv"]
        session.checks = [
            CheckRecord(f"chk-{i}", i, ago(days=10), "groups", "teaching", "pass", "apply", "unprompted", note=f"note {i}")
            for i in range(3)
        ]
        session.theses = [Thesis("th-001", "groups", "Symmetry comes first", ago(days=9), 1, ago(days=9))]
        store.save(session)
        view = self.cli("review")
        for text in ("mode open | embodied", "Closure to inverses", "inv: Inverses", "note 1", "note 2",
                     "do not repeat", "Symmetry comes first", "never whether they agree", "./tutor review skip alg/groups",
                     "./tutor review log alg groups --outcome"):
            self.assertIn(text, view)
        self.assertNotIn("id: Identity", view)
        self.assertNotIn("note 0", view)

    def test_recap_offers_promotion_when_the_floor_is_met(self) -> None:
        store = SessionStore(self.dir)
        session = store.load("bio")
        session.subskills[0].evidence_since_level = [{"kind": "apply", "recall": "unprompted"}]
        store.save(session)
        self.cli("review", "log", "bio", "cells", "--outcome", "pass", "--question", "Why?", "--answer", "In their words")
        self.assertIn("A: In their words", self.cli("resume", "bio"))
        recap = self.cli("review", "recap")
        self.assertIn("./tutor promote bio cells", recap)
        self.assertIn("only if earned across all checks", recap)

    def test_on_off_and_skip(self) -> None:
        self.cli("review", "off", "alg", "missing", code=1)
        self.cli("review", "skip", "alg", "bio/missing", code=1)
        self.assertTrue(SessionStore(self.dir).load("alg").review_active)
        self.assertEqual(SessionStore(self.dir).load("alg").review_skips, {})

        self.assertIn("Reviews due: 2", self.cli("list"))
        self.cli("review", "off", "alg")
        listing = self.cli("list")
        self.assertIn("[review inactive]", listing)
        self.assertIn("Reviews due: 1", listing)
        self.assertIn("ASK 1/5: Bio", self.cli("review"))
        self.assertIn("review on alg", self.cli(
            "review", "log", "alg", "groups", "--outcome", "pass", "--question", "Why?", code=1))

        before = self.snapshot()
        self.cli("review", "off", "alg")  # already off, so the backup is left alone
        self.assertEqual({k: v for k, v in self.snapshot().items() if "locks" not in k},
                         {k: v for k, v in before.items() if "locks" not in k})

        self.cli("review", "skip", "bio", "bio/cells")
        self.assertIn("NOTHING DUE", self.cli("review"))
        self.assertIn("course skipped until", self.cli("review", "list"))
        self.assertNotIn("Reviews due", self.cli("list"))
        self.assertIn("whole course is still skipped", self.cli("review", "skip", "bio/cells", "--undo"))
        self.cli("review", "skip", "bio", "--undo")
        self.cli("review", "on", "alg")
        self.assertIn("Reviews due: 2", self.cli("list"))

    @unittest.skipUnless(hasattr(time, "tzset"), "needs tzset")
    def test_extreme_timestamps_do_not_stop_review_of_other_courses(self) -> None:
        self.addCleanup(time.tzset)
        store = SessionStore(self.dir)
        for zone in ("UTC", "Pacific/Kiritimati", "America/Los_Angeles"):
            with patch.dict(os.environ, {"TZ": zone}):
                time.tzset()
                for stamp in (
                    "9999-12-31T00:00:00+00:00",
                    "9999-12-31T23:59:59+00:00",
                    "9999-12-31T23:00:00-05:00",
                    "0001-01-01T00:00:00+00:00",
                ):
                    with self.subTest(zone=zone, stamp=stamp):
                        at = datetime.fromisoformat(stamp)
                        self.assertGreaterEqual(next_day(at), at)
                        odd = skill("odd", last_checked_at=stamp, last_reviewed_at=stamp)
                        store.save(course("odd", odd, explained_at={"odd": stamp}), overwrite=True)
                        self.assertIn("ASK 1/5", self.cli("review"))
                        self.assertIn("bio", self.cli("review", "list"))
                        self.assertIn("NOTHING DUE" if at.year == 9999 else "odd / odd",
                                      review.render_review([store.load("odd")], NOW))

    def test_printed_commands_use_single_quotes(self) -> None:
        self.assertIn("--question '...' --answer '<their words>' [--gap '...']", self.cli("review"))
        repair = self.cli("review", "log", "alg", "groups", "--outcome", "partial", "--question", "Why?", "--gap", "g")
        self.assertIn("--question '...' [--gap '...']", repair)

    def test_old_saves_load_and_bad_settings_are_refused(self) -> None:
        path = self.dir / "alg.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        old = {k: v for k, v in data.items() if not k.startswith("review_")}
        old["checks"] = [{"id": "chk-0001", "turn": 1, "timestamp": ago(days=9), "subskill_id": "groups",
                          "phase": "teaching", "outcome": "pass", "kind": "apply", "recall": "unprompted"}]
        path.write_text(json.dumps(old), encoding="utf-8")
        session = SessionStore(self.dir).load("alg")
        self.assertEqual((session.review_active, session.review_skips, session.checks[0].mixed), (True, {}, ""))
        self.assertIn("ASK 1/5: Alg", self.cli("review"))
        for bad in ({"review_active": "yes"}, {"review_skips": []}, {"review_skips": {"*": 3}}, {"explained_at": {"x": 3}}):
            path.write_text(json.dumps({**data, **bad}), encoding="utf-8")
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "review settings"):
                SessionStore(self.dir).load("alg")


if __name__ == "__main__":
    unittest.main()
