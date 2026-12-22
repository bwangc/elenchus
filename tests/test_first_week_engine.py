"""Regression tests for first-week language-course engine defects."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tutor_engine.cards.fsrs import RATING_AGAIN, RATING_GOOD
from tutor_engine.cards.models import Card, CardDeck
from tutor_engine.cards.queue import build_daily_queue, forecast_daily_load
from tutor_engine.cards.store import CardStore, add_card, review_card
from tutor_engine.cli import main
from tutor_engine.graph_widget import build_graph_structure
from tutor_engine.language_plan import (
    configure_language_plan,
    evaluate_phase_gate,
    log_clip_check,
    log_output,
    recommended_card_pace,
)
from tutor_engine.models import VALID_LANGUAGE_GOALS, VALID_LANGUAGE_PHASES, FinalAssessmentState
from tutor_engine.rules import next_action, record_check
from tutor_engine.storage import SessionStore


class EngineTestBase(unittest.TestCase):
    T0 = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name)

    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state-dir", str(self.state_dir), *argv])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *argv: str) -> str:
        code, out, err = self.cli(*argv)
        self.assertEqual(code, 0, f"CLI failed ({argv}): {err}")
        return out


class TestFlatPhaseGates(EngineTestBase):
    def _init_flat_mandarin_10(self, slug: str = "mandarin") -> None:
        self.ok(
            "init", slug, "--topic", "Mandarin", "--mode", "exact", "--embodied", "--strategy", "language",
            "--subskill", "tones-core:Core Tones & Half-Third|Core Tones",
            "--subskill", "tone-pairs:Tone Pairs & Sandhi|Tone Pairs",
            "--subskill", "initials-finals:Tricky Sounds & Contrasts|Sounds",
            "--subskill", "survival-chunks:Survival Chunks & Numbers|Survival",
            "--subskill", "repair:Conversation Repair & Fillers|Repair",
            "--subskill", "core-frames:Statements, Negation & Questions|Core Frames",
            "--subskill", "time-aspect:Time Order & Aspect Markers|Time & Aspect",
            "--subskill", "connected-listening:Natural-Speed Listening|Listening",
            "--subskill", "narrative-glue:Connectors & Cause-Effect|Connectors",
            "--subskill", "short-story:Spoken Storytelling & Exchanges|Short Story",
            "--prereq", "tone-pairs:tones-core",
            "--prereq", "repair:survival-chunks",
            "--prereq", "core-frames:survival-chunks",
            "--prereq", "time-aspect:core-frames",
            "--prereq", "connected-listening:tone-pairs,core-frames,initials-finals",
            "--prereq", "narrative-glue:time-aspect",
            "--prereq", "short-story:connected-listening,narrative-glue,repair",
            "--encompass", "survival-chunks:tones-core:0.3",
        )
        self.ok("place", slug, "tones-core=0")

    def test_flat_p1_gate_checks_every_sound_subskill(self) -> None:
        self._init_flat_mandarin_10()
        store = SessionStore(self.state_dir)
        sess = store.load("mandarin")
        configure_language_plan(sess, goal="full_plan", daily_minutes=30)

        # Only first sound subskill at L3 + unfamiliar exercise + clip check must NOT pass P1
        sess.get_subskill("tones-core").level = 3
        record_check(
            sess, "tones-core", "pass", kind="exercise", recall="unprompted", transfer="unfamiliar", note="blind tones"
        )
        log_clip_check(sess, speaker="S1", speed=1.0, score=0.90, verified_via="transcript", now=self.T0)

        gate = evaluate_phase_gate(sess, now=self.T0)
        self.assertFalse(gate["ready"])
        self.assertIn("tone-pairs=0", gate["missing"][0])
        self.assertIn("initials-finals=0", gate["missing"][0])

        # Bringing all sound subskills to >= L2 passes P1 while core/P3 nodes stay at 0
        sess.get_subskill("tone-pairs").level = 2
        sess.get_subskill("initials-finals").level = 2
        gate_ok = evaluate_phase_gate(sess, now=self.T0)
        self.assertTrue(gate_ok["ready"], gate_ok["missing"])

    def test_flat_p2_gate_checks_only_core_speaking_not_p3_nodes(self) -> None:
        self._init_flat_mandarin_10()
        store = SessionStore(self.state_dir)
        sess = store.load("mandarin")
        configure_language_plan(sess, goal="full_plan", daily_minutes=30, phase="P2", approved_by_user=True)
        log_clip_check(sess, speaker="S1", speed=0.95, score=0.70, verified_via="transcript", now=self.T0)
        log_output(sess, minutes=10, mode="voice", now=self.T0)
        log_output(sess, minutes=10, mode="voice", now=self.T0 + timedelta(days=1))

        # Core speaking nodes at L3 except time-aspect -> still blocked
        for sid in ("survival-chunks", "repair", "core-frames"):
            sess.get_subskill(sid).level = 3
        sess.get_subskill("time-aspect").level = 2
        gate_lag = evaluate_phase_gate(sess, now=self.T0 + timedelta(days=1))
        self.assertFalse(gate_lag["ready"])
        self.assertIn("time-aspect=2", gate_lag["missing"][0])
        for p3_id in ("connected-listening", "narrative-glue", "short-story"):
            self.assertNotIn(p3_id, gate_lag["missing"][0])

        # All 4 core speaking nodes at L3 passes P2 while P3 nodes remain at L0
        sess.get_subskill("time-aspect").level = 3
        gate_ok = evaluate_phase_gate(sess, now=self.T0 + timedelta(days=1))
        self.assertTrue(gate_ok["ready"], gate_ok["missing"])

    def test_flat_p2_gate_reads_whole_words_in_skill_ids(self) -> None:
        self.ok(
            "init", "words", "--topic", "Mandarin", "--mode", "exact", "--strategy", "language",
            "--subskill", "tones:Tones", "--subskill", "core-frames:Frames",
            "--subskill", "family-history:Family History", "--subskill", "unit-conversion:Units",
            "--subskill", "short-stories:Stories", "--subskill", "conversational-listening:Listening",
        )
        sess = SessionStore(self.state_dir).load("words")
        configure_language_plan(sess, goal="full_plan", daily_minutes=30, phase="P2", approved_by_user=True)
        for sub in sess.subskills:
            sub.level = 3 if sub.id == "core-frames" else 1
        missing = evaluate_phase_gate(sess, now=self.T0)["missing"][0]
        for sid in ("family-history=1", "unit-conversion=1"):
            self.assertIn(sid, missing)
        for sid in ("tones", "short-stories", "conversational-listening"):
            self.assertNotIn(sid, missing)

    def test_branched_course_phase_gates_keep_existing_behavior(self) -> None:
        self.ok(
            "init", "branched", "--topic", "Mandarin", "--mode", "exact", "--embodied", "--strategy", "language",
            "--branch", "sound:Sound|Sound",
            "--branch", "frames:Frames|Frames",
            "--branch", "live:Live|Live",
            "--subskill", "sound/alpha:Alpha",
            "--subskill", "sound/beta:Beta",
            "--subskill", "frames/listening-drill:Listening Drill",
            "--subskill", "live/story:Story",
        )
        self.ok("place", "branched", "alpha=3", "beta=0")
        sess = SessionStore(self.state_dir).load("branched")
        configure_language_plan(sess, goal="full_plan", daily_minutes=30)
        record_check(sess, "alpha", "pass", kind="exercise", recall="unprompted", transfer="unfamiliar")
        log_clip_check(sess, speaker="S1", speed=1.0, score=0.90, verified_via="transcript", now=self.T0)

        # Branched P1 checks every subskill in branches[0] regardless of token names
        self.assertFalse(evaluate_phase_gate(sess, now=self.T0)["ready"])
        sess.get_subskill("beta").level = 2
        self.assertTrue(evaluate_phase_gate(sess, now=self.T0)["ready"])

        # Branched P2 checks every subskill in branches[1] even if its ID contains "listen"
        configure_language_plan(sess, goal="full_plan", daily_minutes=30, phase="P2", approved_by_user=True)
        log_output(sess, minutes=10, mode="voice", now=self.T0)
        log_output(sess, minutes=10, mode="voice", now=self.T0 + timedelta(days=1))
        self.assertFalse(evaluate_phase_gate(sess, now=self.T0 + timedelta(days=1))["ready"])
        sess.get_subskill("listening-drill").level = 3
        self.assertTrue(evaluate_phase_gate(sess, now=self.T0 + timedelta(days=1))["ready"])


class TestBranchFlatten(EngineTestBase):
    def _init_branched_mandarin(self, slug: str = "zh") -> None:
        self.ok(
            "init", slug, "--topic", "Mandarin", "--mode", "exact", "--embodied", "--strategy", "language",
            "--branch", "sound:Sound System|Sound",
            "--branch", "frames:Core Frames|Frames",
            "--branch", "live:Connected Speech|Live",
            "--subskill", "sound/tones-core:Core Tones|Tones",
            "--subskill", "sound/tone-pairs:Tone Pairs|Pairs",
            "--subskill", "frames/survival-chunks:Survival Chunks|Survival",
            "--subskill", "frames/core-frames:Core Frames|Frames",
            "--subskill", "live/connected-listening:Natural-Speed Listening|Listening",
            "--prereq", "tone-pairs:tones-core",
            "--prereq", "core-frames:survival-chunks",
            "--prereq", "connected-listening:tone-pairs,core-frames",
        )

    def test_flatten_merges_branches_preserves_state_and_renders_like_flat(self) -> None:
        self._init_branched_mandarin("zh")
        self.ok("place", "zh", "tones-core=2", "tone-pairs=1", "--focus", "tones-core")
        self.ok("misconception", "add", "zh", "tones-core", "Drops half-third before T4")
        self.ok("check", "zh", "tones-core", "--outcome", "pass", "--kind", "exercise", "--recall", "unprompted", "--transfer", "unfamiliar")
        self.ok("plan", "zh", "--goal", "full_plan", "--minutes", "30")

        out = self.ok("branch", "zh", "--flatten")
        self.assertIn("Flattened", out)

        store = SessionStore(self.state_dir)
        flat = store.load("zh")
        self.assertEqual(flat.phase, "teaching")
        self.assertEqual(flat.branches, {})
        self.assertEqual(flat.branch_short_names, {})
        self.assertIsNone(flat.active_branch)
        self.assertEqual(flat.completed_branches, [])
        self.assertEqual(flat.branch_assessments, {})
        self.assertEqual(flat.current_focus, "tones-core")
        self.assertEqual([s.id for s in flat.subskills], ["tones-core", "tone-pairs", "survival-chunks", "core-frames", "connected-listening"])
        self.assertTrue(all(s.branch is None for s in flat.subskills))
        self.assertEqual({s.id: s.level for s in flat.subskills}, {
            "tones-core": 2, "tone-pairs": 1, "survival-chunks": 0, "core-frames": 0, "connected-listening": 0,
        })
        # Nobody has tested these yet, so flattening must not say they were placed or checked
        for sid in ("survival-chunks", "core-frames", "connected-listening"):
            sub = flat.get_subskill(sid)
            self.assertEqual((sub.diagnostic_level, sub.last_checked_at, sub.last_reviewed_at, sub.last_checked_turn), (None,) * 4)
        self.assertEqual(flat.get_subskill("connected-listening").prereqs, ["tone-pairs", "core-frames"])
        self.assertEqual(len(flat.checks), 1)
        self.assertEqual(len(flat.misconceptions), 1)

        # Save + reload round-trip cleanly
        store.save(flat)
        reloaded = store.load("zh")
        self.assertEqual(reloaded.to_dict(), flat.to_dict())

        # Compare map, next, and graph structure against a course created flat with identical nodes
        map_out = self.ok("map", "zh")
        self.assertIn("Topic: Mandarin  ", map_out)
        self.assertNotIn("Mandarin (Sound", map_out)
        self.assertIn("Survival Chunks", map_out)
        self.assertIn("<- current focus", map_out)

        all_map = self.ok("map", "zh", "--all-branches")
        self.assertNotIn("[Sound System]", all_map)

        nxt = json.loads(self.ok("next", "zh", "--json"))
        self.assertEqual(nxt["phase"], "teaching")
        self.assertEqual(nxt["subskill_id"], "tones-core")

        # Graph renders cleanly as a flat single-group graph
        struct = build_graph_structure(reloaded)
        self.assertFalse(struct["has_branches"])
        self.assertEqual([b["id"] for b in struct["branches"]], ["_all"])
        self.assertTrue(all(n["branch"] == "_all" for n in struct["nodes"]))
        for flag in ("--html", "--codex", "--claude"):
            html_out = self.ok("graph", "zh", flag, "-")
            self.assertIn('"has_branches":false', html_out)

        # Survival chunks is now unlocked and focusable immediately
        self.ok("focus", "zh", "survival-chunks")
        self.assertEqual(store.load("zh").current_focus, "survival-chunks")

    def test_flatten_keeps_the_record_of_a_failed_final(self) -> None:
        self._init_branched_mandarin("retry")
        self.ok("place", "retry", "tones-core=4", "tone-pairs=4")
        store = SessionStore(self.state_dir)
        sess = store.load("retry")
        failed = FinalAssessmentState(attempt_number=2, passed_subskills=["tones-core"], failed_subskills=["tone-pairs"])
        sess.final_assessment = failed
        store.save(sess)
        self.ok("branch", "retry", "frames")
        self.ok("place", "retry", "survival-chunks=1", "core-frames=0")
        self.ok("branch", "retry", "--flatten")
        flat = store.load("retry")
        self.assertEqual(flat.branch_assessments, {"sound": failed})
        self.assertEqual(flat.final_assessment.attempt_number, 2)

    def test_flatten_refuses_flat_diagnostic_and_finished_or_active_assessments(self) -> None:
        # 1. Refuses already-flat course
        self.ok("init", "plain", "--topic", "Mandarin", "--mode", "exact", "--subskill", "tones:Tones")
        self.ok("place", "plain", "tones=1")
        code, _, err = self.cli("branch", "plain", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("no branches", err.lower())

        # 2. Refuses mid-diagnostic branched course
        self._init_branched_mandarin("diag")
        code, _, err = self.cli("branch", "diag", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("diagnostic", err.lower())

        # 3. Refuses when a branch already finished its final assessment (must not silently discard)
        self._init_branched_mandarin("done-br")
        self.ok("place", "done-br", "tones-core=4", "tone-pairs=4")
        self.ok("override", "pass-final", "done-br", "--approved-by-user", "--reason", "finished sound branch")
        # Even after switching to another teaching branch, finished sound assessment must not be discarded
        self.ok("branch", "done-br", "frames")
        self.ok("place", "done-br", "survival-chunks=1", "core-frames=0")
        code, _, err = self.cli("branch", "done-br", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("assessment", err.lower())
        self.assertEqual(SessionStore(self.state_dir).load("done-br").completed_branches, ["sound"])

        # 4. Refuses during an active final assessment
        self._init_branched_mandarin("in-fa")
        self.ok("place", "in-fa", "tones-core=4", "tone-pairs=4")
        self.ok("final-start", "in-fa")
        code, _, err = self.cli("branch", "in-fa", "--flatten")
        self.assertEqual(code, 1)
        self.assertIn("final assessment", err.lower())

        # 5. Refuses ambiguous CLI usage (both branch and --flatten, or neither)
        code_both, _, _ = self.cli("branch", "done-br", "sound", "--flatten")
        code_none, _, _ = self.cli("branch", "done-br")
        self.assertEqual((code_both, code_none), (1, 1))


class TestQueueBudgetReentryAndDebt(EngineTestBase):
    def _setup_deck(self, slug: str, *, daily_cap: int = 20, new_cap: int = 8) -> tuple[CardStore, CardDeck]:
        store = CardStore(self.state_dir)
        deck = store.load(slug, create_if_missing=True)
        deck.daily_cap = daily_cap
        deck.new_cap = new_cap
        store.save(deck)
        return store, deck

    def _add_reviews(
        self, store: CardStore, deck: CardDeck, count: int, *, due: timedelta = timedelta(hours=-1)
    ) -> list[Card]:
        cards = []
        for i in range(count):
            c = add_card(deck, kind="basic", front=f"{deck.slug}-R{i}", back="A", now=self.T0)
            c.fsrs_state = "review"
            c.stability = 10.0
            c.reps = 3
            c.last_review_at = (self.T0 - timedelta(days=10)).isoformat()
            c.due_at = (self.T0 + due).isoformat()
            cards.append(c)
        store.save(deck)
        return cards

    def _add_new(self, store: CardStore, deck: CardDeck, count: int) -> list[Card]:
        cards = [add_card(deck, kind="basic", front=f"{deck.slug}-N{i}", back="A", now=self.T0) for i in range(count)]
        store.save(deck)
        return cards

    def _rate(self, store: CardStore, slug: str, card_id: str, rating: int, *, now: datetime) -> None:
        deck = store.load(slug)
        _, entry = review_card(deck, card_id, rating=rating, ms=4000, now=now)
        store.commit_review(deck, entry)

    def test_retries_do_not_consume_budget_and_finish_same_day_with_two_fail_pause(self) -> None:
        store, deck = self._setup_deck("zh", daily_cap=20, new_cap=5)
        reviews = self._add_reviews(store, deck, 16)
        # 7-day gap triggers re-entry cap of 12
        store.append_revlog(
            "zh", {"ts": (self.T0 - timedelta(days=7)).isoformat(), "card_id": reviews[0].id, "rating": 3, "ms": 4000}
        )

        # Fail first two cards, then pass one retry mid-sitting and fail the second retry to hit 2-fail pause
        t = self.T0
        q0 = build_daily_queue(self.state_dir, course_slug="zh", now=t)
        self.assertTrue(q0["reentry_mode"])
        self.assertEqual(len(q0["cards"]), 12)

        first_id = q0["cards"][0].id
        second_id = q0["cards"][1].id
        self._rate(store, "zh", first_id, RATING_AGAIN, now=t)
        self._rate(store, "zh", second_id, RATING_AGAIN, now=t + timedelta(seconds=10))

        # 2 minutes later both failed cards are strictly due again; retries must NOT steal budget from cards 3..12
        t_mid = t + timedelta(minutes=2)
        self._rate(store, "zh", first_id, RATING_GOOD, now=t_mid)  # graduates from relearning
        self._rate(store, "zh", second_id, RATING_AGAIN, now=t_mid + timedelta(seconds=5))  # 2nd fail -> paused!

        # 10 more distinct review cards must still be served to reach the full 12-card re-entry budget
        seen_distinct = {first_id, second_id}
        step = 0
        while True:
            t_now = t_mid + timedelta(minutes=1, seconds=step * 5)
            q = build_daily_queue(self.state_dir, course_slug="zh", now=t_now)
            if not q["cards"]:
                break
            cid = q["cards"][0].id
            # Fail the 12th unique card once so it enters relearning right at the cap boundary
            if len(seen_distinct) == 11 and cid not in seen_distinct:
                self._rate(store, "zh", cid, RATING_AGAIN, now=t_now)
                seen_distinct.add(cid)
            else:
                self._rate(store, "zh", cid, RATING_GOOD, now=t_now)
                seen_distinct.add(cid)
            step += 1
            self.assertLess(step, 30, "queue failed to terminate")

        self.assertEqual(len(seen_distinct), 12)
        final_q = build_daily_queue(self.state_dir, course_slug="zh", now=t_mid + timedelta(minutes=10))
        self.assertEqual(final_q["completed_today"], 15)  # 12 cards + 3 retries: the learner sees every answer counted
        self.assertEqual(final_q["intraday_stuck_ids"], [second_id])
        # Every served card except the 2-fail paused card graduated cleanly out of relearning
        reloaded = store.load("zh")
        still_relearning = [c.id for c in reloaded.cards if c.fsrs_state == "relearning"]
        self.assertEqual(still_relearning, [second_id])

    def test_reentry_include_overflow_never_introduces_new_cards(self) -> None:
        store, deck = self._setup_deck("zh", daily_cap=20, new_cap=5)
        reviews = self._add_reviews(store, deck, 16)
        self._add_new(store, deck, 4)
        store.append_revlog(
            "zh", {"ts": (self.T0 - timedelta(days=6)).isoformat(), "card_id": reviews[0].id, "rating": 3, "ms": 4000}
        )

        q_cap = build_daily_queue(self.state_dir, course_slug="zh", now=self.T0)
        self.assertTrue(q_cap["reentry_mode"])
        self.assertEqual(len(q_cap["cards"]), 12)
        self.assertEqual(q_cap["overflow_available"], 4)

        q_more = build_daily_queue(self.state_dir, course_slug="zh", now=self.T0, include_overflow=True)
        self.assertEqual(len(q_more["cards"]), 16)
        self.assertEqual({c.fsrs_state for c in q_more["cards"]}, {"review"})

        # Even after all 16 reviews are finished, overflow must not unlock brand-new cards on re-entry day
        for idx, card in enumerate(q_more["cards"]):
            self._rate(store, "zh", card.id, RATING_GOOD, now=self.T0 + timedelta(seconds=idx))
        q_done = build_daily_queue(self.state_dir, course_slug="zh", now=self.T0 + timedelta(minutes=5), include_overflow=True)
        self.assertTrue(q_done["reentry_mode"])
        self.assertEqual(q_done["cards"], [])

    def test_all_courses_debt_freezes_new_cards_only_in_indebted_course(self) -> None:
        store, zh = self._setup_deck("zh", daily_cap=20, new_cap=4)
        self._add_reviews(store, zh, 1, due=timedelta(days=-2))
        self._add_new(store, zh, 2)

        _, de = self._setup_deck("de", daily_cap=20, new_cap=4)
        self._add_new(store, de, 2)

        q = build_daily_queue(self.state_dir, course_slug=None, now=self.T0)
        by_course = {}
        for card in q["cards"]:
            by_course.setdefault(card.slug, []).append(card.fsrs_state)

        self.assertEqual(by_course.get("zh"), ["review"])
        self.assertEqual(by_course.get("de"), ["new", "new"])


class TestRecommendedPaceVsAudioForecast(EngineTestBase):
    def test_a_small_time_budget_never_gets_more_cards_in_a_later_phase(self) -> None:
        caps = [recommended_card_pace("full_plan", phase, 15)["daily_cap"] for phase in VALID_LANGUAGE_PHASES]
        self.assertEqual(caps, [10] * len(caps))

    def test_every_goal_phase_and_budget_fits_audio_forecast(self) -> None:
        for goal in VALID_LANGUAGE_GOALS:
            for phase in (None, *VALID_LANGUAGE_PHASES):
                for mins in (15, 30, 60):
                    with self.subTest(goal=goal, phase=phase, daily_minutes=mins):
                        pace = recommended_card_pace(goal, phase, mins)
                        deck = CardDeck(
                            slug="zh",
                            created_at="",
                            updated_at="",
                            daily_cap=pace["daily_cap"],
                            new_cap=pace["new_cap"],
                            desired_retention=pace["desired_retention"],
                            daily_minutes_cap=pace["daily_minutes_cap"],
                            cards=[
                                Card(id="c-001", slug="zh", kind="audio_listen", front="Listen", back="A", created_at="", updated_at=""),
                                Card(id="c-002", slug="zh", kind="audio_produce", front="Say", back="A", created_at="", updated_at=""),
                                Card(id="c-003", slug="zh", kind="tone_pair", front="A/B", back="A", created_at="", updated_at=""),
                            ],
                        )
                        fc = forecast_daily_load(deck, now=self.T0)
                        self.assertFalse(
                            fc["exceeds_daily_cap"],
                            f"{goal}/{phase}/{mins}m exceeds daily_cap: {fc['reviews_per_day']} > {pace['daily_cap']}",
                        )
                        self.assertFalse(
                            fc["exceeds_minutes_cap"],
                            f"{goal}/{phase}/{mins}m exceeds daily_minutes_cap: {fc['minutes_per_day']} > {pace['daily_minutes_cap']}",
                        )


if __name__ == "__main__":
    unittest.main()
