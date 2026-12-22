"""Tests for Elenchus Language System v1: goal modes, focus lock, phase gates, transfer bar, and 3 logs."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from tutor_engine.advisor import INTERRUPT_PRIORITY
from tutor_engine.cards.audio import save_tts_config
from tutor_engine.cards.queue import build_daily_queue
from tutor_engine.cards.signals import course_card_signals, format_signals_line
from tutor_engine.cards.store import CardStore, review_card
from tutor_engine.cli import main
from tutor_engine.language_plan import (
    advance_language_phase,
    configure_language_plan,
    evaluate_phase_gate,
    infer_target_lang,
    log_clip_check,
    log_input,
    log_output,
    plan_summary,
    resolve_course_lang,
)
from tutor_engine.models import Subskill
from tutor_engine.rules import missing_promotion_requirements, next_action, promote_subskill, record_check
from tutor_engine.storage import SessionStore


class TestLanguageSystemV1(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        ob, eb = io.StringIO(), io.StringIO()
        with redirect_stdout(ob), redirect_stderr(eb):
            code = main(["--state-dir", str(self.state_dir), *argv])
        return code, ob.getvalue(), eb.getvalue()

    def _init_lang(self, slug: str, topic: str) -> None:
        code, _, err = self.run_cli(
            "init", slug, "--topic", topic, "--mode", "exact", "--embodied", "--strategy", "language",
            "--branch", "sound:Sound System|Sound",
            "--branch", "frames:Core Frames|Frames",
            "--subskill", "sound/tones:Core Tones|Tones",
            "--subskill", "frames/core:Core Syntax|Core",
        )
        self.assertEqual(code, 0, err)
        code, _, err = self.run_cli("place", slug, "tones=2")
        self.assertEqual(code, 0, err)

    def test_one_primary_focus_lock_and_demote_existing(self) -> None:
        self._init_lang("german", "German Spoken")
        self._init_lang("mandarin", "Mandarin Spoken")

        code, out, err = self.run_cli("plan", "german", "--goal", "full_plan", "--minutes", "30")
        self.assertEqual(code, 0, err)
        self.assertIn("goal=full_plan", out)
        self.assertIn("P1 (Sound Gate)", out)

        # Second primary language refused with PRIMARY_CONFLICT unless --demote-existing
        code2, _, err2 = self.run_cli("plan", "mandarin", "--goal", "full_plan", "--minutes", "30")
        self.assertEqual(code2, 1)
        self.assertIn("PRIMARY_CONFLICT", err2)
        self.assertIn("german", err2)

        # Tutor / maintain modes are always allowed alongside an active primary
        code3, out3, err3 = self.run_cli("plan", "mandarin", "--goal", "tutor", "--minutes", "15")
        self.assertEqual(code3, 0, err3)
        self.assertIn("goal=tutor", out3)

        # Explicitly demoting existing primary moves German -> Maintain (5 min/day)
        code4, out4, err4 = self.run_cli(
            "plan", "mandarin", "--goal", "full_plan", "--minutes", "60", "--demote-existing"
        )
        self.assertEqual(code4, 0, err4)
        self.assertIn("Moved 'german'", out4)
        store = SessionStore(self.state_dir)
        de = store.load("german")
        zh = store.load("mandarin")
        self.assertEqual(de.language_plan["goal"], "maintain")
        self.assertEqual(de.language_plan["daily_minutes"], 5)
        self.assertEqual(zh.language_plan["goal"], "full_plan")
        self.assertEqual(zh.language_plan["daily_minutes"], 60)

    def test_unfamiliar_transfer_required_for_language_l4_and_l5(self) -> None:
        self._init_lang("mandarin", "Mandarin Spoken")
        store = SessionStore(self.state_dir)
        sess = store.load("mandarin")
        sub = sess.get_subskill("tones")
        sub.level = 3

        # Two imitation/shadowing exercises across distinct days MUST NOT unlock L4 in language courses
        record_check(sess, "tones", "pass", kind="exercise", recall="unprompted", transfer="imitation", note="shadow 1")
        record_check(sess, "tones", "pass", kind="exercise", recall="unprompted", transfer="imitation", note="shadow 2")
        # Spread timestamps by 26 hours across 2 distinct days
        t0 = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(hours=26)
        sub.evidence_since_level[0]["timestamp"] = t0.isoformat()
        sub.evidence_since_level[1]["timestamp"] = t1.isoformat()

        with self.assertRaisesRegex(ValueError, "unfamiliar"):
            promote_subskill(sess, "tones", reason="Shadowed twice")

        # Adding an unprompted unfamiliar transfer exercise satisfies the bar
        record_check(sess, "tones", "pass", kind="exercise", recall="unprompted", transfer="unfamiliar", note="cold clip")
        sub.evidence_since_level[-1]["timestamp"] = (t1 + timedelta(hours=2)).isoformat()
        info = promote_subskill(sess, "tones", reason="Cold transfer verified across days")
        self.assertEqual(info["new_level"], 4)

    def test_unfamiliar_transfer_bar_holds_with_embodied_off(self) -> None:
        days = [datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc) + timedelta(hours=26 * i) for i in range(2)]
        for level in (3, 4):
            evidence = [
                {"kind": kind, "recall": "unprompted", "transfer": "imitation", "timestamp": at.isoformat()}
                for kind in ("exercise", "teach_back", "edge_case") for at in days
            ]
            sub = Subskill(id="tones", name="Tones", level=level, evidence_since_level=evidence)
            for embodied in (False, True):
                missing = missing_promotion_requirements(sub, embodied=embodied, strategy="language")
                self.assertEqual(len(missing), 1, missing)
                self.assertIn("--transfer unfamiliar", missing[0])
            self.assertEqual(missing_promotion_requirements(sub, embodied=False), [])
            evidence[0]["transfer"] = "unfamiliar"
            self.assertEqual(missing_promotion_requirements(sub, embodied=False, strategy="language"), [])

    def test_phase_jumps_always_need_approval(self) -> None:
        self._init_lang("mandarin", "Mandarin")
        sess = SessionStore(self.state_dir).load("mandarin")

        def plan(goal: str, phase: str | None = None, **kwargs) -> str | None:
            return configure_language_plan(sess, goal=goal, phase=phase, **kwargs)[0]["phase"]

        def refused(*args) -> None:
            with self.assertRaisesRegex(ValueError, "Cannot skip phase gate"):
                plan(*args)

        refused("full_plan", "P3")  # no plan yet
        self.assertEqual(plan("full_plan"), "P1")
        for detour in ("tutor", "maintain"):
            plan(detour)
            refused("full_plan", "P4")
            refused(detour, "P4")  # nor may the detour store the phase for later
            self.assertEqual(plan("full_plan"), "P1")
        self.assertEqual(plan("full_plan", "P3", approved_by_user=True), "P3")
        history = sess.language_plan["phase_history"]
        self.assertEqual([(h["from"], h["to"], h["approved_by_user"]) for h in history], [("P1", "P3", True)])
        plan("tutor")
        self.assertEqual(plan("full_plan", "P3"), "P3")
        self.assertEqual(plan("full_plan", "P2"), "P2")

    def test_flat_course_p2_gate_requires_every_core_subskill(self) -> None:
        self._ok(
            "init", "flat", "--topic", "Mandarin", "--mode", "exact", "--embodied", "--strategy", "language",
            "--subskill", "tones:Tones|Tones", "--subskill", "grammar:Grammar|Grammar",
        )
        sess = SessionStore(self.state_dir).load("flat")
        self.assertFalse(sess.branches)
        configure_language_plan(sess, goal="full_plan", phase="P2", approved_by_user=True)
        now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        log_clip_check(sess, speaker="S", speed=1.0, score=0.9, verified_via="transcript", now=now)
        for i in range(2):
            log_output(sess, minutes=10, mode="voice", now=now + timedelta(days=i))
        sess.get_subskill("tones").level = 3
        gate = evaluate_phase_gate(sess)
        self.assertFalse(gate["ready"])
        self.assertIn("grammar=0", gate["missing"][0])
        sess.get_subskill("tones").level, sess.get_subskill("grammar").level = 2, 3
        self.assertTrue(evaluate_phase_gate(sess)["ready"])
        # A sound-only course falls back to all of its subskills
        sess.subskills = [s for s in sess.subskills if s.id == "tones"]
        self.assertFalse(evaluate_phase_gate(sess)["ready"])

    def test_deterministic_phase_gates_and_three_minimal_logs(self) -> None:
        self._init_lang("mandarin", "Mandarin Spoken")
        code, _, err = self.run_cli("plan", "mandarin", "--goal", "full_plan", "--minutes", "30")
        self.assertEqual(code, 0, err)

        # P1 -> P2 initially blocked (no unfamiliar exercise or verified sound check)
        code, _, err = self.run_cli("plan", "mandarin", "--advance-phase")
        self.assertEqual(code, 1)
        self.assertIn("Cannot advance P1 -> P2", err)

        # Unverified clip-check rejected cleanly by CLI choices & function validation
        store = SessionStore(self.state_dir)
        sess = store.load("mandarin")
        with self.assertRaisesRegex(ValueError, "verified-via"):
            log_clip_check(sess, speaker="Podcast A", speed=1.0, score=0.9, verified_via="none")

        # Log unfamiliar exercise + verified sound clip check -> P1 -> P2 unlocks!
        code, _, err = self.run_cli(
            "check", "mandarin", "tones", "--outcome", "pass", "--kind", "exercise",
            "--recall", "unprompted", "--transfer", "unfamiliar", "--note", "40 blind tone pairs across 4 voices"
        )
        self.assertEqual(code, 0, err)
        code, _, err = self.run_cli(
            "clip-check", "mandarin", "--speaker", "Unseen Speaker 1", "--speed", "1.0",
            "--score", "0.90", "--verified-via", "multimodal_audio", "--note", "Tone pair transfer"
        )
        self.assertEqual(code, 0, err)

        # Advisor now signals PHASE_GATE_READY
        plan_out = next_action(store.load("mandarin"), state_dir=self.state_dir)
        self.assertIn("PHASE_GATE_READY", plan_out["recommendation"])

        code, out, err = self.run_cli("plan", "mandarin", "--advance-phase")
        self.assertEqual(code, 0, err)
        self.assertIn("P1 -> P2", out)
        # Advancing P1 -> P2 on a branched course moves active_branch into 'frames' so teaching advances cleanly
        adv_sess = store.load("mandarin")
        self.assertEqual(adv_sess.active_branch, "frames")
        adv_next = next_action(adv_sess, state_dir=self.state_dir)
        self.assertEqual(adv_next.get("suggested_subskill_id") or adv_next.get("subskill_id"), "core")

        # Output log validates misconception error IDs (rejects unknown IDs, links valid IDs)
        code_bad, _, err_bad = self.run_cli("output", "mandarin", "15", "voice", "--error", "mc-999")
        self.assertEqual(code_bad, 1)
        self.assertIn("Unknown misconception", err_bad)

        code_mc, _, err_mc = self.run_cli("misconception", "add", "mandarin", "tones", "Drops half-third before T4")
        self.assertEqual(code_mc, 0, err_mc)
        code_out, out_msg, err_out = self.run_cli(
            "output", "mandarin", "15", "voice", "--error", "mc-001", "--note", "15m tutor call"
        )
        self.assertEqual(code_out, 0, err_out)
        self.assertIn("mc-001", out_msg)

        # Input log tracks comprehension and surfaces in plan --show
        code_in, _, err_in = self.run_cli("input", "mandarin", "35", "podcast", "75", "--note", "Mandarin Corner")
        self.assertEqual(code_in, 0, err_in)
        code_show, show_out, err_show = self.run_cli("plan", "mandarin", "--show", "--json")
        self.assertEqual(code_show, 0, err_show)
        parsed = json.loads(show_out)
        self.assertEqual(parsed["phase"], "P2")
        self.assertEqual(parsed["input_7d_minutes"], 35)
        self.assertEqual(parsed["output_7d_minutes"], 15)
        self.assertEqual(parsed["recurring_errors"][0]["error_id"], "mc-001")

    def test_laddering_14d_alert_fires_only_when_non_english_and_under_80pct(self) -> None:
        self._init_lang("german", "German Spoken")
        store = SessionStore(self.state_dir)
        sess = store.load("german")
        configure_language_plan(sess, goal="tutor", daily_minutes=30, gloss_lang="es")

        s_low = plan_summary(sess, card_signals={"pass_rate_14d": 0.72, "pass_samples_14d": 25})
        self.assertIsNotNone(s_low["laddering_alert"])
        self.assertIn("72%", s_low["laddering_alert"])

        s_ok = plan_summary(sess, card_signals={"pass_rate_14d": 0.85, "pass_samples_14d": 25})
        self.assertIsNone(s_ok["laddering_alert"])

        # English gloss never emits laddering alert
        configure_language_plan(sess, goal="tutor", daily_minutes=30, gloss_lang="en")
        s_en = plan_summary(sess, card_signals={"pass_rate_14d": 0.70, "pass_samples_14d": 30})
        self.assertIsNone(s_en["laddering_alert"])

    def test_p3_to_p4_gate_requires_distinct_speakers_and_days(self) -> None:
        self._init_lang("mandarin", "Mandarin Spoken")
        store = SessionStore(self.state_dir)
        sess = store.load("mandarin")
        configure_language_plan(sess, goal="full_plan", daily_minutes=30, phase="P3", approved_by_user=True)
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(days=3)

        log_input(sess, minutes=70, source="youtube", comprehension=75, now=t0)
        log_output(sess, minutes=15, mode="human", now=t0)
        log_output(sess, minutes=20, mode="voice", now=t1)
        # Same speaker twice -> NOT enough!
        log_clip_check(sess, speaker="Host A", speed=1.0, score=0.80, verified_via="transcript", now=t0)
        log_clip_check(sess, speaker="Host A", speed=1.0, score=0.85, verified_via="transcript", now=t1)
        gate_same = evaluate_phase_gate(sess, now=t1)
        self.assertFalse(gate_same["ready"])

        # Add a second distinct speaker -> P3 -> P4 unlocks!
        log_clip_check(sess, speaker="Host B", speed=1.0, score=0.75, verified_via="multimodal_audio", now=t1)
        gate_ok = evaluate_phase_gate(sess, now=t1)
        self.assertTrue(gate_ok["ready"])
        adv = advance_language_phase(sess, now=t1)
        self.assertEqual(adv["to"], "P4")

    def test_interrogate_regressions_all_14_hardening_fixes(self) -> None:
        from tutor_engine.cards.queue import build_daily_queue
        from tutor_engine.cards.store import (
            CardStore,
            add_card,
            credit_card_from_chat,
            edit_card,
            review_card,
            split_card,
            undo_last_review,
        )

        # 1. Primary conflict blocked on recover --replace
        self._init_lang("lang_a", "Language A")
        self._init_lang("lang_b", "Language B")
        self.assertEqual(self.run_cli("plan", "lang_a", "--goal", "full_plan", "--minutes", "30")[0], 0)
        self.assertEqual(
            self.run_cli("plan", "lang_b", "--goal", "full_plan", "--minutes", "30", "--demote-existing")[0], 0
        )
        rc_rec, _, err_rec = self.run_cli("recover", "lang_a", "--replace")
        self.assertEqual(rc_rec, 1)
        self.assertIn("PRIMARY_CONFLICT", err_rec)

        # 2 & 11. Plan-derived pace inherited on first deck creation & review-cli enforces caps
        self.assertEqual(self.run_cli("cards", "add", "lang_a", "--front", "Q1", "--back", "A1")[0], 0)
        rc_p, out_p, _ = self.run_cli("cards", "pace", "lang_a", "--json")
        self.assertEqual(rc_p, 0)
        pace_a = json.loads(out_p)
        self.assertEqual((pace_a["daily_cap"], pace_a["new_cap"]), (10, 2))

        self.assertEqual(self.run_cli("cards", "pace", "lang_a", "--daily-cap", "1", "--new-cap", "1")[0], 0)
        self.assertEqual(self.run_cli("cards", "add", "lang_a", "--front", "Q2", "--back", "A2")[0], 0)
        self.assertEqual(self.run_cli("cards", "review-cli", "lang_a", "c-001", "--rating", "3")[0], 0)
        rc_over, _, err_over = self.run_cli("cards", "review-cli", "lang_a", "c-002", "--rating", "3")
        self.assertEqual(rc_over, 1)
        self.assertIn("Daily review cap", err_over)

        # 3. Chat credit rejects intraday-stuck card and non-due learning card
        cs = CardStore(self.state_dir)
        d_b = cs.load("lang_b", create_if_missing=True)
        now_dt = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        c1 = add_card(d_b, kind="basic", front="F1", back="B1", now=now_dt)
        c2 = add_card(d_b, kind="basic", front="F2", back="B2", now=now_dt)
        cs.save(d_b)
        _, r1 = review_card(d_b, c1.id, rating=1, now=now_dt)
        cs.commit_review(d_b, r1)
        _, r2 = review_card(d_b, c1.id, rating=1, now=now_dt + timedelta(minutes=2))
        cs.commit_review(d_b, r2)
        ok_stuck, msg_stuck, _ = credit_card_from_chat(
            d_b, c1.id, effective_revlog=cs.read_effective_revlog("lang_b"), now=now_dt + timedelta(minutes=5)
        )
        self.assertFalse(ok_stuck)
        self.assertIn("paused for repair", msg_stuck)
        # Hard card due in +10m cannot be credited early
        _, r_hard = review_card(d_b, c2.id, rating=2, now=now_dt)
        cs.commit_review(d_b, r_hard)
        ok_early, msg_early, _ = credit_card_from_chat(d_b, c2.id, now=now_dt + timedelta(minutes=1))
        self.assertFalse(ok_early)
        self.assertIn("not due until", msg_early)

        # 4. Edit/split invalidates stale undo snapshot
        d_u = cs.load("lang_a")
        c_u = add_card(d_u, kind="basic", front="UndoMe", back="Ans", now=now_dt)
        _, r_u = review_card(d_u, c_u.id, rating=3, now=now_dt)
        cs.commit_review(d_u, r_u)
        split_card(d_u, c_u.id, reason="split", children=[{"front": "X", "back": "Y"}, {"front": "P", "back": "Q"}])
        self.assertIsNone(undo_last_review(d_u))
        self.assertEqual(d_u.get_card(c_u.id).status, "retired")

        # 5. Unicode line separator U+2028 inside typed response stays valid JSONL
        c_ls = add_card(d_u, kind="basic", front="LS", back="Ans", now=now_dt)
        _, r_ls = review_card(d_u, c_ls.id, rating=3, typed="hola\u2028mundo", now=now_dt)
        cs.commit_review(d_u, r_ls)
        reloaded_logs = cs.read_revlog("lang_a")
        self.assertTrue(any(e.get("typed") == "hola\u2028mundo" for e in reloaded_logs))

        # 7. Re-entry with only new cards remaining does NOT deadlock at 0 cards
        self._init_lang("lang_re", "Reentry Test")
        d_re = cs.load("lang_re", create_if_missing=True)
        c_done = add_card(d_re, kind="basic", front="Old", back="Ans", now=now_dt)
        add_card(d_re, kind="basic", front="Fresh", back="Ans", now=now_dt)
        _, r_old = review_card(d_re, c_done.id, rating=3, now=now_dt)
        d_re.get_card(c_done.id).status = "retired"
        cs.commit_review(d_re, r_old)
        q_re = build_daily_queue(self.state_dir, course_slug="lang_re", now=now_dt + timedelta(days=10))
        self.assertFalse(q_re["reentry_mode"])
        self.assertEqual(len(q_re["cards"]), 1)

        # 8. Prefix abbreviation --ap rejected by StrictArgumentParser
        with self.assertRaises(SystemExit):
            self.run_cli("cards", "seed-anki", "lang_a", "--ap")
        with self.assertRaises(SystemExit):
            self.run_cli("override", "level", "lang_a", "tones", "5", "--a", "--reason", "test")

        # 9 & 10. Phase skip blocked without --approved-by-user; clip rounding & duplicate clip_id blocked
        rc_skip, _, err_skip = self.run_cli("plan", "lang_b", "--goal", "full_plan", "--phase", "P4")
        self.assertEqual(rc_skip, 1)
        self.assertIn("Cannot skip phase gate", err_skip)
        store = SessionStore(self.state_dir)
        sb = store.load("lang_b")
        configure_language_plan(sb, goal="full_plan", daily_minutes=30, phase="P3", approved_by_user=True)
        log_input(sb, minutes=70, source="podcast", comprehension=75, now=now_dt)
        log_output(sb, minutes=15, mode="voice", now=now_dt)
        log_output(sb, minutes=15, mode="human", now=now_dt + timedelta(days=1))
        # .999 speed & .6999 score must NOT round up to pass P3
        log_clip_check(sb, speaker="S1", speed=0.999, score=0.6999, verified_via="transcript", clip_id="c1", now=now_dt)
        log_clip_check(sb, speaker="S2", speed=0.999, score=0.6999, verified_via="transcript", clip_id="c2", now=now_dt + timedelta(days=1))
        self.assertFalse(evaluate_phase_gate(sb, now=now_dt + timedelta(days=2))["ready"])
        with self.assertRaisesRegex(ValueError, "Duplicate clip_id"):
            log_clip_check(sb, speaker="S3", speed=1.0, score=0.80, verified_via="transcript", clip_id="c1", now=now_dt + timedelta(days=2))

        # 12. Mixed cloze syntax rejected on add, and oversized cloze rejected on edit
        with self.assertRaisesRegex(ValueError, "blank"):
            add_card(d_re, kind="cloze", front="I {{c1::went}} ___", back="home")
        c_cl = add_card(d_re, kind="cloze", front="I {{c1::went}} home", back="went")
        with self.assertRaisesRegex(ValueError, "not atomic"):
            edit_card(
                d_re, c_cl.id, reason="bloat",
                front="One two three four five six seven eight nine ten eleven twelve thirteen fourteen {{c1::fifteen}} sixteen",
            )

        # 13. Collapse guard requires 4 fast-Again intersections (3 fast-Again + 1 slow-Again + 1 fast-Good must NOT fire)
        self._init_lang("lang_cg", "Collapse Intersection")
        d_cg = cs.load("lang_cg", create_if_missing=True)
        pattern = [(1, 500), (1, 500), (1, 500), (1, 7000), (3, 600)]
        for i, (rt, ms_val) in enumerate(pattern):
            ci = add_card(d_cg, kind="basic", front=f"P{i}", back=f"A{i}", now=now_dt)
            _, rl = review_card(d_cg, ci.id, rating=rt, ms=ms_val, now=now_dt + timedelta(seconds=i))
            cs.commit_review(d_cg, rl)
        q_cg = build_daily_queue(self.state_dir, course_slug="lang_cg", now=now_dt + timedelta(minutes=2))
        self.assertFalse(q_cg["collapse_guard"])

    def _ok(self, *argv: str) -> str:
        code, out, err = self.run_cli(*argv)
        self.assertEqual(code, 0, err)
        return out

    def _use_fake_tts(self) -> None:
        """Make the edge backend look installed without touching the host or network."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ELENCHUS_TTS", "ELEVENLABS"))}
        for patcher in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("tutor_engine.cards.audio._edge_tts_cmd", return_value=["edge-tts"]),
            mock.patch("tutor_engine.cards.audio._has_audio_converter", return_value=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        save_tts_config({"backend": "edge"}, self.state_dir)

    def _banners(self, slug: str) -> tuple[list[str], dict]:
        plan = next_action(SessionStore(self.state_dir).load(slug), state_dir=self.state_dir)
        return [name for name in INTERRUPT_PRIORITY if name in plan["recommendation"]], plan

    def test_target_lang_inference_and_resolution_order(self) -> None:
        for topic, lang in {
            "Spoken MANDARIN": "zh-CN", "中文口语": "zh-CN", "Deutsch A1": "de-DE", "Français": "fr-FR",
            "Español": "es-MX", "日本語": "ja-JP", "한국어": "ko-KR", "Italiano": "it-IT", "Português": "pt-BR",
            "Русский": "ru-RU", "English for Chinese speakers": "en-US", "German for English speakers": "de-DE",
            "Linear Algebra": None,
        }.items():
            self.assertEqual(infer_target_lang(topic), lang, topic)

        self._init_lang("es", "Spanish Spoken")
        store, cstore = SessionStore(self.state_dir), CardStore(self.state_dir)
        self.assertEqual(resolve_course_lang(store.load("es")), "es-MX")
        self._ok("cards", "add", "es", "--front", "Q", "--back", "A")
        # An explicit locale reaches the existing deck and survives later reconfiguration
        self._ok("plan", "es", "--goal", "tutor", "--lang", "es-ES")
        self._ok("plan", "es", "--goal", "maintain")
        sess, deck = store.load("es"), cstore.load("es")
        self.assertEqual((sess.language_plan["target_lang"], deck.default_lang), ("es-ES", "es-ES"))
        self.assertEqual(resolve_course_lang(sess, deck, "es-US"), "es-US")
        self.assertEqual(resolve_course_lang(None), "zh-CN")

        # Audio attached later, and children split from a silent staged card, inherit locale and wave
        self._ok("cards", "edit", "es", "c-001", "--reason", "voice it", "--audio-text", "hola")
        self._ok("cards", "add", "es", "--front", "Q2", "--back", "A2", "--wave", "2")
        self._ok("cards", "split", "es", "c-002", "--reason", "x", "--child", "a|b||uno", "--child", "c|d||dos")
        deck = cstore.load("es")
        self.assertEqual({(deck.get_card(i).audio or {}).get("lang") for i in ("c-001", "c-003", "c-004")}, {"es-ES"})
        self.assertEqual([deck.get_card(i).wave for i in ("c-003", "c-004")], [2, 2])

    def test_advisor_emits_only_the_highest_priority_interrupt(self) -> None:
        self._use_fake_tts()
        self._init_lang("german", "German Spoken")
        self._ok("plan", "german", "--goal", "full_plan", "--gloss-lang", "es")
        self._ok("check", "german", "tones", "--outcome", "pass", "--kind", "exercise",
                 "--recall", "unprompted", "--transfer", "unfamiliar", "--note", "cold clip")
        self._ok("clip-check", "german", "--speaker", "S1", "--speed", "1.0", "--score", "0.9", "--verified-via", "transcript")
        self._ok("cards", "add", "german", "--front", "Q", "--back", "A")
        self._ok("cards", "flag", "german", "c-001")
        store, cstore = SessionStore(self.state_dir), CardStore(self.state_dir)
        sess = store.load("german")
        sess.turn = 8
        store.save(sess)
        stamp = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        for _ in range(20):
            cstore.append_revlog("german", {"ts": stamp, "card_id": "c-001", "rating": 1})
        save_tts_config({"backend": "none"}, self.state_dir)

        # All five are active: resolving each one reveals exactly the next
        banners, plan = self._banners("german")
        self.assertEqual(banners, ["TTS_SETUP_REQUIRED"])
        self.assertEqual(plan["tts_setup_required"]["lang"], "de-DE")
        self.assertEqual((plan["card_triage"], plan["listen_due"]), (["c-001"], True))
        self.assertTrue(plan["language_plan"]["gate"]["ready"])
        self.assertTrue(plan["language_plan"]["laddering_alert"])

        save_tts_config({"backend": "edge"}, self.state_dir)
        self.assertEqual(self._banners("german")[0], ["CARD_TRIAGE"])
        self._ok("cards", "edit", "german", "c-001", "--reason", "fixed", "--resolve-flag")
        self.assertEqual(self._banners("german")[0], ["LISTEN_DUE"])
        deck = cstore.load("german")
        deck.last_speak_turn = 8
        cstore.save(deck)
        self.assertEqual(self._banners("german")[0], ["PHASE_GATE_READY"])
        self._ok("plan", "german", "--advance-phase")
        self.assertEqual(self._banners("german")[0], ["LADDERING_ALERT"])

    def test_14_day_simulated_learner_lifecycle(self) -> None:
        self._use_fake_tts()
        slug = "german"
        store, cstore = SessionStore(self.state_dir), CardStore(self.state_dir)
        day1 = (datetime.now().astimezone() + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)

        def day(n: int, minutes: int = 0) -> datetime:
            return day1 + timedelta(days=n - 1, minutes=minutes)

        def queue(now: datetime, **kw) -> dict:
            return build_daily_queue(self.state_dir, course_slug=slug, now=now, **kw)

        def rate(card_id: str, rating: int, now: datetime) -> None:
            deck = cstore.load(slug)
            _, entry = review_card(deck, card_id, rating=rating, ms=4000, now=now)
            cstore.commit_review(deck, entry)

        def study(n: int, scripted: dict[str, list[int]] | None = None, start: int = 0) -> list[str]:
            """Rate the head of a freshly loaded queue until it empties; everything unscripted is Good."""
            served: list[str] = []
            for step in range(40):
                now = day(n, start + step)
                cards = queue(now)["cards"]
                if not cards:
                    return served
                ratings = (scripted or {}).get(cards[0].id)
                rate(cards[0].id, ratings.pop(0) if ratings else 3, now)
                served.append(cards[0].id)
            self.fail(f"Day {n} queue never emptied: {served}")

        # Setup: German is inferred everywhere, with no --lang anywhere
        self._init_lang(slug, "German Spoken")
        self._ok("plan", slug, "--goal", "full_plan", "--minutes", "30")
        self.assertEqual(store.load(slug).language_plan["target_lang"], "de-DE")
        card = json.loads(self._ok(
            "cards", "add", slug, "tones", "--kind", "audio_listen", "--front", "Listen", "--back", "Ich möchte",
            "--audio-text", "Ich möchte", "--english", "I would like", "--wave", "1", "--json",
        ))
        self.assertEqual(card["audio"]["lang"], "de-DE")
        self.assertEqual(cstore.load(slug).default_lang, "de-DE")
        for i in range(2, 7):
            self._ok("cards", "add", slug, "tones", "--front", f"W1-{i}", "--back", "A", "--wave", "1", "--force")
        for i in range(7, 9):
            self._ok("cards", "add", slug, "tones", "--front", f"W2-{i}", "--back", "A", "--wave", "2", "--force")
        wave2 = {"c-007", "c-008"}

        sess = store.load(slug)
        sess.turn = 5
        store.save(sess)
        banners, plan = self._banners(slug)
        self.assertEqual(banners, ["LISTEN_DUE"])
        self.assertIn("--lang de-DE", plan["recommendation"])
        self.assertNotIn("zh-CN", plan["recommendation"])

        # Competing interrupts surface one at a time, by priority
        self._ok("cards", "flag", slug, "c-006", "--note", "unclear")
        self.assertEqual(self._banners(slug)[0], ["CARD_TRIAGE"])
        save_tts_config({"backend": "none"}, self.state_dir)
        banners, plan = self._banners(slug)
        self.assertEqual(banners, ["TTS_SETUP_REQUIRED"])
        self.assertTrue(plan["card_triage"] and plan["listen_due"])
        save_tts_config({"backend": "edge"}, self.state_dir)
        self._ok("cards", "edit", slug, "c-006", "--reason", "clarified", "--resolve-flag")
        with mock.patch("tutor_engine.cards.cli.synthesize_wav", return_value=Path("clip.wav")) as synth:
            self._ok("cards", "speak", slug, "--text", "Guten Tag")
        self.assertEqual(synth.call_args.kwargs["lang"], "de-DE")
        self.assertEqual(self._banners(slug)[0], [])

        # Day 1: Wave 2 is staged out of both the queue and the course badge; 3 new cards max
        self._ok("cards", "pace", slug, "--daily-cap", "5")
        q = queue(day(1), include_overflow=True)
        self.assertEqual({c.id for c in q["cards"]}, {f"c-{i:03d}" for i in range(1, 7)})
        self.assertEqual((q["courses"][0]["due_count"], q["courses"][0]["total_active"]), (6, 8))
        self.assertEqual(len(queue(day(1))["cards"]), 3)
        self.assertFalse(wave2 & {c["id"] for c in json.loads(self._ok("cards", "list", slug, "--due", "--json"))})

        # Two misses pause c-001 for the day, and c-003's retry finishes even though the 5-review cap is spent
        served = study(1, {"c-001": [1] * 10, "c-002": [2], "c-003": [2]})
        self.assertEqual((len(served), served.count("c-001"), set(served)), (6, 2, {"c-001", "c-002", "c-003"}))
        q = queue(day(1, 60))
        self.assertEqual((q["cards"], q["completed_today"], q["completed_new_today"]), ([], 6, 3))
        self.assertEqual(q["intraday_stuck_ids"], ["c-001"])
        self.assertEqual(cstore.load(slug).get_card("c-003").fsrs_state, "review")

        # Day 2: the paused card is back; the learner clears only that and skips the due c-002
        q = queue(day(2))
        self.assertEqual(q["intraday_stuck"], 0)
        self.assertIn("c-001", {c.id for c in q["cards"]})
        rate("c-001", 3, day(2))

        # Day 3: c-002 and c-003 are a full day overdue, so new cards stay frozen until that debt is paid
        q = queue(day(3, 30))
        self.assertIn("c-002", {c.id for c in q["cards"]})
        self.assertNotIn("new", {c.fsrs_state for c in q["cards"]})
        rate("c-002", 3, day(3, 30))
        self.assertNotIn("new", {c.fsrs_state for c in queue(day(3, 30))["cards"]})
        rate("c-003", 3, day(3, 30))
        self.assertIn("new", {c.fsrs_state for c in queue(day(3, 31))["cards"]})
        study(3, start=32)
        self.assertLessEqual(queue(day(3, 90))["completed_today"], 5)

        # Day 9: six days away -> review-only re-entry that serves cards and then finishes
        q = queue(day(9))
        self.assertTrue(q["reentry_mode"])
        self.assertTrue(q["cards"])
        self.assertNotIn("new", {c.fsrs_state for c in q["cards"]})
        due_ids = {c.id for c in q["cards"]}
        served = study(9)
        self.assertEqual(set(served[: len(due_ids)]), due_ids)
        self.assertLessEqual(queue(day(9, 60))["completed_today"], 5)

        # Days 10-14: normal pacing resumes and Wave 2 appears only once the learner advances
        self.assertFalse(queue(day(10))["reentry_mode"])
        self.assertFalse(wave2 & {c.id for c in queue(day(10), include_overflow=True)["cards"]})
        self._ok("cards", "pace", slug, "--wave", "2")
        self.assertLessEqual(wave2, {c.id for c in queue(day(10), include_overflow=True)["cards"]})
        seen: set[str] = set()
        for n in range(10, 15):
            seen.update(study(n))
            q = queue(day(n, 60))
            self.assertLessEqual(q["completed_today"], 5)
            self.assertLessEqual(q["completed_new_today"], 3)
        self.assertLessEqual(wave2, seen)

        # The P1 -> P2 gate is deterministic, and every log survives a reload
        code, _, err = self.run_cli("plan", slug, "--advance-phase")
        self.assertEqual(code, 1)
        self.assertIn("Cannot advance P1 -> P2", err)
        self._ok("check", slug, "tones", "--outcome", "pass", "--kind", "exercise",
                 "--recall", "unprompted", "--transfer", "unfamiliar", "--note", "cold vowel pairs")
        self._ok("clip-check", slug, "--speaker", "Sprecher A", "--speed", "1.0", "--score", "0.9",
                 "--verified-via", "transcript")
        self._ok("input", slug, "20", "podcast", "75")
        self._ok("output", slug, "10", "voice")
        self.assertIn("P1 -> P2", self._ok("plan", slug, "--advance-phase"))

        saved = store.load(slug).language_plan
        self.assertEqual((saved["phase"], saved["target_lang"]), ("P2", "de-DE"))
        self.assertEqual([(h["from"], h["to"]) for h in saved["phase_history"]], [("P1", "P2")])
        self.assertEqual(saved["input_log"][0]["minutes"], 20)
        self.assertEqual(saved["clip_checks"][0]["speaker"], "Sprecher A")
        self.assertEqual(saved["output_log"][0]["mode"], "voice")
        deck = cstore.load(slug)
        self.assertEqual((deck.active_wave, deck.default_lang, deck.daily_cap), (2, "de-DE", 20))

    def test_spoken_first_script_policy_auto_default_and_front_enforcement(self) -> None:
        self._init_lang("mandarin", "Mandarin")
        self._init_lang("german", "German")

        out_zh = self._ok("plan", "mandarin", "--goal", "full_plan", "--minutes", "30")
        self.assertIn("script=spoken_first", out_zh)
        out_de = self._ok("plan", "german", "--goal", "tutor", "--minutes", "15")
        self.assertNotIn("script=spoken_first", out_de)

        store, cstore = SessionStore(self.state_dir), CardStore(self.state_dir)
        self.assertEqual(store.load("mandarin").language_plan["script_policy"], "spoken_first")
        self.assertEqual(store.load("german").language_plan["script_policy"], "literacy")

        # Raw Hanzi on visible fronts/anchors/hints/contrasts is rejected in spoken_first courses
        rc, _, err = self.run_cli(
            "cards", "add", "mandarin", "tones", "--kind", "cloze",
            "--front", "昨天我{{c1::去了}}北京。", "--back", "去了",
        )
        self.assertEqual(rc, 1)
        self.assertIn("Spoken-first course", err)

        rc_a, _, err_a = self.run_cli(
            "cards", "add", "mandarin", "tones", "--kind", "cloze",
            "--front", "zuótiān wǒ {{c1::qù le}} Běijīng.", "--back", "qù le", "--anchor", "昨天",
        )
        self.assertEqual(rc_a, 1)
        self.assertIn("--anchor", err_a)

        rc_c, _, err_c = self.run_cli(
            "cards", "add", "mandarin", "tones", "--kind", "contrast",
            "--front", "Negation", "--back", "bù vs méi",
            "--left", "不|habitual|present", "--right", "没|past|completed",
        )
        self.assertEqual(rc_c, 1)
        self.assertIn("--contrast", err_c)

        # Readable Pinyin cloze with English translation + passive Hanzi/audio on back succeeds cleanly
        self._ok(
            "cards", "add", "mandarin", "tones", "--kind", "cloze",
            "--front", "zuótiān wǒ {{c1::qù le::Use qù (to go)}} Běijīng.",
            "--back", "qù le",
            "--anchor", "zuótiān",
            "--english", "I went to Beijing yesterday.",
            "--hanzi", "昨天我去了北京。",
            "--pinyin", "zuótiān wǒ qù le Běijīng.",
            "--audio-text", "昨天我去了北京。",
        )
        # Blind audio_listen with Hanzi strictly in audio metadata still succeeds
        self._ok(
            "cards", "add", "mandarin", "tones", "--kind", "audio_listen",
            "--front", "Listen", "--back", "water",
            "--audio-text", "水", "--hanzi", "水", "--pinyin", "shuǐ", "--english", "water",
        )
        self.assertEqual(cstore.load("mandarin").script_policy, "spoken_first")

        # Editing a spoken-first card to introduce Hanzi on front fails unless --force or --script literacy
        rc_ed, _, err_ed = self.run_cli(
            "cards", "edit", "mandarin", "c-001", "--reason", "bad edit",
            "--front", "昨天我{{c1::去了}}北京。",
        )
        self.assertEqual(rc_ed, 1)
        self.assertIn("Spoken-first course", err_ed)

        # Switching to literacy mode unlocks native script fronts cleanly
        self._ok("plan", "mandarin", "--goal", "full_plan", "--minutes", "30", "--script", "literacy")
        self.assertEqual(cstore.load("mandarin").script_policy, "literacy")
        self._ok(
            "cards", "add", "mandarin", "tones", "--kind", "cloze",
            "--front", "昨天我{{c1::去了}}北京。", "--back", "去了",
            "--audio-text", "昨天我去了北京。", "--english", "I went to Beijing yesterday.",
        )

    PHRASE = (
        "--text", "昨天我去了北京。", "--reading", "zuótiān wǒ qù le Běijīng.", "--meaning", "I went to Beijing yesterday.",
    )

    def _fails(self, reason: str, *argv: str) -> None:
        code, _, err = self.run_cli(*argv)
        self.assertEqual(code, 1, argv)
        self.assertIn(reason, err)

    def test_phrase_mints_spoken_first_siblings_before_any_plan(self) -> None:
        self._init_lang("mandarin", "Mandarin")
        self._fails(
            "--reading", "cards", "phrase", "mandarin", "tones", "--text", "昨天我去了北京。",
            "--meaning", "I went to Beijing yesterday.",
        )
        cards = json.loads(self._ok(
            "cards", "phrase", "mandarin", "tones", *self.PHRASE,
            "--gap", "qù le", "--cue", "Use qù (to go)", "--anchor", "zuótiān", "--json",
        ))
        self.assertEqual(
            [(c["kind"], c["front"], c["back"]) for c in cards],
            [
                ("audio_listen", "Listen", "I went to Beijing yesterday."),
                ("audio_produce", "I went to Beijing yesterday.", "zuótiān wǒ qù le Běijīng."),
                ("cloze", "zuótiān wǒ {{c1::qù le::Use qù (to go)}} Běijīng.", "qù le"),
            ],
        )
        self.assertEqual(len({c["sibling_group"] for c in cards}), 1)
        for card in cards:
            self.assertNotRegex(card["front"] + card["anchor"] + card["hint"], r"[\u3400-\u9fff]")
            self.assertEqual(card["audio"], {
                "text": "昨天我去了北京。", "lang": "zh-CN", "hanzi": "昨天我去了北京。",
                "pinyin": "zuótiān wǒ qù le Běijīng.", "english": "I went to Beijing yesterday.",
            })
        deck = CardStore(self.state_dir).load("mandarin")
        self.assertEqual((deck.default_lang, deck.script_policy), ("zh-CN", "spoken_first"))

        # Three cards spend one of the five daily mints, and later kinds of the same phrase spend none
        for text, script, meaning in (("shuǐ", "水", "water"), ("chá", "茶", "tea"), ("fàn", "饭", "rice"), ("yú", "鱼", "fish")):
            self._ok("cards", "phrase", "mandarin", "--text", text, "--script", script, "--meaning", meaning)
        self._fails("MINT_BUDGET", "cards", "phrase", "mandarin", "--text", "rén", "--script", "人", "--meaning", "person")
        again = json.loads(self._ok(
            "cards", "phrase", "mandarin", *self.PHRASE, "--gap", "Běijīng", "--kinds", "cloze", "--json",
        ))
        self.assertEqual(again[0]["sibling_group"], cards[0]["sibling_group"])

    def test_language_defaults_fill_only_unset_fields(self) -> None:
        self._init_lang("german", "German")
        self._init_lang("mandarin", "Mandarin")
        self._init_lang("swedish", "Swedish")
        store, cstore = SessionStore(self.state_dir), CardStore(self.state_dir)
        german = cstore.load("german", session=store.load("german"), create_if_missing=True)
        self.assertEqual((german.default_lang, german.script_policy), ("de-DE", "literacy"))
        # Unrecognized languages must NOT silently become zh-CN / spoken_first before an explicit --lang
        swedish = cstore.load("swedish", session=store.load("swedish"), create_if_missing=True)
        self.assertEqual((swedish.default_lang, swedish.script_policy), ("", ""))
        # Decks saved before script policies existed are protected; an explicit choice is kept
        legacy = cstore.load("mandarin", create_if_missing=True)
        cstore.save(legacy)
        self.assertEqual(cstore.load("mandarin", session=store.load("mandarin")).script_policy, "spoken_first")
        legacy.script_policy = "literacy"
        cstore.save(legacy)
        self.assertEqual(cstore.load("mandarin", session=store.load("mandarin")).script_policy, "literacy")

    def test_grammar_spoiler_cues_rejected_across_mint_edit_and_split(self) -> None:
        self._init_lang("german", "German")
        phrase = ("cards", "phrase", "german", "--text", "Ich bin gegangen.", "--meaning", "I went.", "--gap", "gegangen")
        for cue in ("completed", "negation", "past tense"):
            self._fails("grammar spoiler", *phrase, "--cue", cue)
        self._ok(*phrase, "--cue", "gehen", "--kinds", "cloze")
        self._fails("grammar spoiler", "cards", "edit", "german", "c-001", "--reason", "r", "--hint", "Perfekt")
        self._fails(
            "grammar spoiler", "cards", "split", "german", "c-001", "--reason", "r",
            "--child", "Ich {{c1::bin::past tense}} da.|bin||Ich bin da.|I am there.",
            "--child", "Er ist {{c1::da}}.|da||Er ist da.|He is there.",
        )
        self._ok("cards", "edit", "german", "c-001", "--reason", "asked for it", "--hint", "Perfekt", "--force")

    def test_incomplete_language_cards_rejected_unless_forced_and_diagnosed(self) -> None:
        self._init_lang("german", "German")
        cloze = ("cards", "add", "german", "--kind", "cloze", "--front", "Ich {{c1::bin}} da.", "--back", "bin")
        self._fails("--english", *cloze, "--audio-text", "Ich bin da.")
        self._fails("--audio-text", *cloze, "--english", "I am there.")
        self._fails("--audio-text", "cards", "add", "german", "--kind", "audio_produce", "--front", "Hi", "--back", "Hallo")
        self._ok(*cloze, "--force")
        self._ok(*cloze, "--audio-text", "Ich bin da.", "--english", "I am there.", "--anchor", "Heute", "--lang", "de-AT")

        inbox = json.loads(self._ok("cards", "inbox", "german", "--json"))
        self.assertEqual([(c["id"], c["missing"]) for c in inbox[0]["incomplete"]], [("c-001", ["audio", "english"])])
        self.assertIn("INCOMPLETE c-001", self._ok("cards", "inbox", "german"))

        # Triage-only edits pass; content edits must leave the card complete
        edit = ("cards", "edit", "german", "c-001", "--reason", "r")
        self._ok(*edit, "--wave", "1")
        self._fails("Incomplete language card", *edit, "--front", "Er {{c1::ist}} da.", "--back", "ist")
        self._fails("--audio-text", *edit, "--english", "I am there.")
        self._ok(*edit, "--english", "I am there.", "--audio-text", "Ich bin da.")
        self.assertEqual(self._ok("cards", "inbox", "german").strip(), "No inbox items.")
        self._fails("--english", *edit, "--english", "")

        split = ("cards", "split", "german", "c-002", "--reason", "r")
        bare = ("--child", "Ich {{c1::bin}} da.|bin", "--child", "Ich bin {{c1::da}}.|da")
        self._fails("Incomplete language card", *split, *bare)
        self.assertEqual(CardStore(self.state_dir).load("german").get_card("c-002").status, "active")
        self._ok(
            *split,
            "--child", "Ich {{c1::bin}} da.|bin|sein|Ich bin da.|I am there.",
            "--child", "Ich bin {{c1::da}}.|da||Ich bin da.|I am there.|p|h",
        )
        first, second = CardStore(self.state_dir).load("german").cards[-2:]
        self.assertEqual((first.anchor, first.hint), ("Heute", "sein"))
        self.assertEqual(first.audio, {"text": "Ich bin da.", "english": "I am there.", "lang": "de-AT"})
        self.assertEqual((second.audio["pinyin"], second.audio["hanzi"]), ("p", "h"))
        self._ok("cards", "split", "german", first.id, "--reason", "r", *bare, "--force")

        # A bare child of an audio card is an incomplete audio card, not a silent basic card
        self._ok("cards", "phrase", "german", "--text", "Hallo", "--meaning", "Hi", "--kinds", "speak", "--force")
        self._fails(
            "Incomplete", "cards", "split", "german", CardStore(self.state_dir).load("german").cards[-1].id,
            "--reason", "r", "--child", "Hi|Hallo", "--child", "Bye|Tschüss",
        )

    def test_legacy_unreadable_fronts_surface_in_inbox_and_triage(self) -> None:
        self._use_fake_tts()
        self._init_lang("mandarin", "Mandarin")
        extras = ("--audio-text", "我喝茶。", "--english", "I drink tea.", "--force")
        cloze = ("cards", "add", "mandarin", "--kind", "cloze")
        self._ok(*cloze, "--front", "我{{c1::喝}}茶。", "--back", "喝", *extras)
        self._ok(*cloze, "--front", "wǒ {{c1::hē}} chá.", "--back", "hē", *extras)

        def signals() -> dict:
            return course_card_signals(self.state_dir, SessionStore(self.state_dir).load("mandarin"))

        self.assertEqual([(c["id"], c["missing"]) for c in signals()["incomplete"]], [("c-001", ["unreadable_front"])])
        self.assertTrue(signals()["triage_recommended"])
        self.assertIn("to inspect c-001]", format_signals_line(signals()))
        self.assertIn("missing: unreadable_front", self._ok("cards", "inbox", "mandarin"))
        self.assertEqual(self._banners("mandarin")[1]["card_triage"], ["c-001"])

        self._ok("cards", "edit", "mandarin", "c-001", "--reason", "r", "--front", "wǒ {{c1::hē}} chá.", "--back", "hē")
        self.assertEqual((signals()["incomplete"], signals()["triage_recommended"]), ([], False))
        # Missing metadata alone stays an inbox item, and literacy courses may show native script
        self._ok(*cloze, "--front", "我{{c1::喝}}水。", "--back", "喝", "--force")
        self._ok("plan", "mandarin", "--goal", "tutor", "--script", "literacy")
        self.assertEqual([c["missing"] for c in signals()["incomplete"]], [["audio", "english"]])
        self.assertFalse(signals()["triage_recommended"])

    def test_next_day_cards_wait_until_tomorrow(self) -> None:
        self._init_lang("german", "German")
        self._ok("cards", "phrase", "german", "--text", "Guten Tag", "--meaning", "Good day", "--next-day")
        self._ok("cards", "add", "german", "--front", "Q", "--back", "A", "--next-day")
        self._ok("cards", "add", "german", "--front", "Q now", "--back", "A")
        now = datetime.now(timezone.utc)
        today = build_daily_queue(self.state_dir, course_slug="german", now=now)
        self.assertEqual([c.id for c in today["cards"]], ["c-004"])
        tomorrow = build_daily_queue(
            self.state_dir, course_slug="german", now=now + timedelta(days=1), include_overflow=True
        )
        self.assertEqual({c.id for c in tomorrow["cards"]}, {"c-001", "c-003", "c-004"})


if __name__ == "__main__":
    unittest.main()
