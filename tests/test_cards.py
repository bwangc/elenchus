"""Comprehensive tests for Elenchus's FSRS-6 dynamic flashcards, audio helpers, and Listening Room server."""

from __future__ import annotations

import hashlib
import io
import json
import math
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from tutor_engine.cards.anki_seed import seed_from_anki
from tutor_engine.cards.audio import (
    DEFAULT_ELEVENLABS_MODEL,
    _build_elevenlabs_request,
    active_tts_backend,
    audio_cache_path,
    diff_pinyin,
    normalize_pinyin_display,
    parse_pinyin_syllable,
    pick_voices,
    save_tts_config,
    tts_status,
)
from tutor_engine.cards.fsrs import (
    FSRS6_DEFAULT_WEIGHTS,
    RATING_AGAIN,
    RATING_EASY,
    RATING_GOOD,
    RATING_HARD,
    MemoryState,
    apply_review_fuzz,
    format_interval,
    leech_threshold_met,
    next_interval_days,
    preview_intervals,
    retrievability,
    schedule_review,
    short_term_stability,
    study_day_key,
    study_days_elapsed,
)
from tutor_engine.cards.models import Card, CardDeck
from tutor_engine.cards.queue import build_daily_queue, forecast_daily_load, pass_rate_window
from tutor_engine.cards.server import create_reviewer_server
from tutor_engine.cards.signals import course_card_signals, format_signals_line
from tutor_engine.cards.store import (
    CardStore,
    add_card,
    credit_card_from_chat,
    edit_card,
    flag_card,
    lint_cloze_atomicity,
    lint_cloze_cue,
    lint_language_card_completeness,
    mint_phrase,
    next_study_day_start,
    retire_card,
    review_card,
    split_card,
    tone_pair_swapped,
    typed_target,
    undo_last_review,
)
from tutor_engine.cli import main
from tutor_engine.rules import next_action, record_explanation, remove_subskill
from tutor_engine.storage import SessionStore


class TestFSRS6Math(unittest.TestCase):
    def test_forgetting_curve_identity_and_inverse(self) -> None:
        self.assertAlmostEqual(retrievability(0.5, 0.5), 0.9, places=6)
        self.assertEqual(next_interval_days(0.5, desired_retention=0.9), 1.0)
        for s in (1.0, 2.3, 14.0, 180.0):
            self.assertAlmostEqual(retrievability(s, s), 0.9, places=6)
            self.assertAlmostEqual(next_interval_days(s, desired_retention=0.9), s, places=5)
            # Higher retention yields shorter intervals
            self.assertLess(
                next_interval_days(s, desired_retention=0.95),
                next_interval_days(s, desired_retention=0.85),
            )

    def test_initial_and_mature_monotonicity_and_lapse_cap(self) -> None:
        t0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        fresh = MemoryState("new", 0.0, 5.0, 0, 0, None, 0.0)
        outs = {r: schedule_review(fresh, r, now=t0) for r in (1, 2, 3, 4)}
        self.assertEqual(outs[1].fsrs_state, "learning")
        self.assertEqual(outs[2].fsrs_state, "learning")
        self.assertEqual(outs[3].fsrs_state, "review")
        self.assertEqual(outs[4].fsrs_state, "review")
        self.assertLess(outs[1].scheduled_days, outs[2].scheduled_days)
        self.assertLess(outs[2].scheduled_days, outs[3].scheduled_days)
        self.assertLess(outs[3].scheduled_days, outs[4].scheduled_days)

        # Mature review after 10 days: Hard < Good < Easy strictly
        mature = MemoryState("review", 10.0, 5.0, 3, 0, t0, 10.0)
        t1 = t0 + timedelta(days=10)
        m_outs = {r: schedule_review(mature, r, now=t1) for r in (1, 2, 3, 4)}
        self.assertEqual(m_outs[1].fsrs_state, "relearning")
        self.assertEqual(m_outs[1].lapses, 1)
        s_cap = 10.0 / math.exp(FSRS6_DEFAULT_WEIGHTS[17] * FSRS6_DEFAULT_WEIGHTS[18])
        self.assertLessEqual(m_outs[1].stability, s_cap + 1e-4)
        self.assertLess(m_outs[2].scheduled_days, m_outs[3].scheduled_days)
        self.assertLess(m_outs[3].scheduled_days, m_outs[4].scheduled_days)

        # Same-day Good/Easy never shrinks stability
        t_same = t0 + timedelta(hours=1)
        same_good = schedule_review(mature, RATING_GOOD, now=t_same)
        self.assertGreaterEqual(same_good.stability, mature.stability)

    def test_leech_cadence_and_fuzz_and_study_day_rollover(self) -> None:
        self.assertFalse(leech_threshold_met(3, 4))
        self.assertTrue(leech_threshold_met(4, 4))
        self.assertFalse(leech_threshold_met(5, 4))
        self.assertTrue(leech_threshold_met(6, 4))
        self.assertTrue(leech_threshold_met(8, 4))

        # Fuzz deterministic and bounded
        f1 = apply_review_fuzz(30.0, fuzz_seed="c-001:4")
        f2 = apply_review_fuzz(30.0, fuzz_seed="c-001:4")
        self.assertEqual(f1, f2)
        self.assertTrue(25 <= f1 <= 35)

        # 4 AM rollover: 23:30 and 01:30 next calendar day are the same study day
        a = datetime(2026, 12, 20, 23, 30, tzinfo=timezone.utc).astimezone()
        b = a + timedelta(hours=2)
        self.assertEqual(study_day_key(a, rollover_hour=4), study_day_key(b, rollover_hour=4))
        self.assertEqual(study_days_elapsed(a, b, rollover_hour=4), 0)

        ivls = preview_intervals(MemoryState("new", 0.0, 5.0, 0, 0, None, 0.0))
        self.assertEqual(set(ivls.keys()), {"1", "2", "3", "4"})
        self.assertEqual(format_interval(1 / 1440), "1 min")
        self.assertEqual(format_interval(45.0), "1.5 mo")


class TestMandarinAudioAndPinyin(unittest.TestCase):
    def test_pinyin_normalization_and_sandhi_diff(self) -> None:
        self.assertEqual(normalize_pinyin_display("ni3 hao3"), "nǐ hǎo")
        self.assertEqual(normalize_pinyin_display("liu2 gui4 lv4 nu:3"), "liú guì lǜ nǚ")
        self.assertEqual(normalize_pinyin_display("wo3xiang3he1cha2"), "wǒ xiǎng hē chá")
        self.assertEqual(parse_pinyin_syllable("ma5"), ("ma", 5))

        # Sandhi accepted cleanly when citation is nǐ hǎo and sandhi is ní hǎo
        res_sandhi = diff_pinyin("nǐ hǎo", "ni2 hao3", sandhi_pinyin="ní hǎo")
        self.assertTrue(res_sandhi["exact_match"])
        self.assertEqual(res_sandhi["tone_errors"], 0)
        self.assertTrue(res_sandhi["items"][0]["sandhi_match"])

        # True tone mismatch flagged
        res_bad = diff_pinyin("nǐ hǎo", "ni4 hao3", sandhi_pinyin="ní hǎo")
        self.assertFalse(res_bad["exact_match"])
        self.assertEqual(res_bad["tone_errors"], 1)
        self.assertTrue(res_bad["items"][0]["tone_mismatch"])

    def test_joined_pinyin_is_graded_per_syllable(self) -> None:
        for expected, typed, exact in (
            ("bīng měishì", "bing1 mei3 shi4", True),
            ("bīng měishì", "bīng měishì", True),
            ("bīng měishì", "bīng měishí", False),
            ("zuótiān wǒ qù le Běijīng.", "zuo2 tian1 wo3 qu4 le5 bei3 jing1", True),
            ("bing1 mei3 shi4", "bīngměishì!", True),
            ("nǚ'ér", "nu:3 er2", True),
            ("nǎr", "na3", False),
        ):
            self.assertEqual(diff_pinyin(expected, typed)["exact_match"], exact, (expected, typed))
        res = diff_pinyin("bīng měishì", "bing1 mei3 shi2")
        self.assertEqual((res["tone_errors"], res["spelling_errors"]), (1, 0))
        self.assertTrue(diff_pinyin("nǐhǎo", "ni2 hao3", sandhi_pinyin="níhǎo.")["exact_match"])
        for joined, spaced in {
            "xióngmāo": "xióng māo", "gèrén": "gè rén", "yìdiǎnr": "yì diǎnr", "xīān": "xī ān", "xī'ān": "xī ān",
            "értóng": "ér tóng", "zhōngguórén": "zhōng guó rén", "xuéxí": "xué xí", "jīngāng": "jīn gāng",
            "fēijī": "fēi jī", "nǐài": "nǐ ài", "huāyuán": "huā yuán", "mei3shi4": "měi shì", "hm": "hm",
        }.items():
            self.assertEqual(normalize_pinyin_display(joined), spaced)

    def test_opaque_audio_cache_path_and_zh_cn_whitelist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_qwen = audio_cache_path(Path(tmp), "mandarin", text="你好秘密", lang="zh-CN", voice="Vivian", backend="mlx_qwen", model="qwen-1.7b")
            p_edge = audio_cache_path(Path(tmp), "mandarin", text="你好秘密", lang="zh-CN", voice="zh-CN-XiaoxiaoNeural", backend="edge")
            self.assertNotIn("你好", p_qwen.name)
            self.assertNotIn("ni", p_qwen.name.lower())
            self.assertTrue(p_qwen.name.endswith(".wav"))
            self.assertNotEqual(p_qwen.name, p_edge.name)

            # Unconfigured auto-detection prefers edge over mlx_qwen when edge-tts is available
            st_auto = tts_status(tmp, lang="zh-CN")
            if "edge" in st_auto["detected_backends"]:
                self.assertEqual(st_auto["active_backend"], "edge")

            # Explicit backend='none' disables robot fallback and emits TTS_SETUP_REQUIRED onboarding
            save_tts_config({"backend": "none"}, tmp)
            self.assertEqual(active_tts_backend("zh-CN", state_dir=tmp), "none")
            st = tts_status(tmp, lang="zh-CN")
            self.assertTrue(st["needs_onboarding"])
            self.assertIn("TTS_SETUP_REQUIRED", st["onboarding_guidance"])
            self.assertIn("ElevenLabs", st["onboarding_guidance"])
            self.assertIn("edge-tts", st["onboarding_guidance"])
            self.assertIn("search_web", st["onboarding_guidance"])
            self.assertEqual(pick_voices("zh-CN", backend="none", state_dir=tmp), [])

            # ElevenLabs config redacts api_key in tts_status and sets 0600 permissions
            cfg_path = save_tts_config({"backend": "elevenlabs", "api_key": "sk_test_secret_12345"}, tmp)
            self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)
            st_el = tts_status(tmp, lang="de-DE")
            self.assertEqual(st_el["active_backend"], "elevenlabs")
            self.assertEqual(st_el["model"], DEFAULT_ELEVENLABS_MODEL)
            self.assertTrue(st_el["has_api_key"])
            self.assertEqual(st_el["config"]["api_key"], "***configured***")
            self.assertNotIn("sk_test_secret_12345", json.dumps(st_el))
            self.assertEqual(st_el["voices"], ["chris", "will"])

        # ElevenLabs conversational tuning payload (sentences vs short CJK drills)
        url_de, pay_de = _build_elevenlabs_request(
            "Sag mal, weißt du zufällig...", lang="de-DE", voice="chris", rate=1.0
        )
        self.assertIn("/iP95p4xoKVk53GoZ742B?", url_de)
        self.assertEqual(pay_de["model_id"], DEFAULT_ELEVENLABS_MODEL)
        self.assertTrue(pay_de["text"].startswith("[casual] "))
        self.assertEqual(pay_de["language_code"], "de")
        self.assertEqual(pay_de["voice_settings"]["stability"], 0.35)
        self.assertIn("previous_text", pay_de)

        _, pay_zh_short = _build_elevenlabs_request("不是", lang="zh-CN", voice="river", rate=0.85)
        self.assertEqual(pay_zh_short["voice_settings"]["stability"], 0.45)
        self.assertEqual(pay_zh_short["voice_settings"]["speed"], 0.85)
        self.assertNotIn("previous_text", pay_zh_short)

        # Standard Mandarin voices only (no Cantonese Sinji, no robotic voices; Uncle_Fu/Serena dropped from Qwen zh default)
        self.assertEqual(pick_voices("zh-CN", backend="mlx_qwen"), ["Vivian"])
        self.assertEqual(pick_voices("zh-CN", backend="elevenlabs"), ["river", "chris", "will"])
        for v in pick_voices("zh-CN", backend="edge"):
            self.assertNotIn("Sinji", v)
            self.assertIn("zh-CN-", v)
        # Live Edge voice catalog for FR/DE/EN
        self.assertIn("fr-FR-YvetteNeural", pick_voices("fr-FR", backend="edge"))
        self.assertIn("en-US-AvaMultilingualNeural", pick_voices("de-DE", backend="edge"))
        self.assertIn("en-US-AndrewMultilingualNeural", pick_voices("en-US", backend="edge"))


class TestCardsLifecycleAndInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = main(["--state-dir", str(self.state_dir), *argv])
        return code, out_buf.getvalue(), err_buf.getvalue()

    def _init_mandarin(self) -> None:
        code, _, err = self.run_cli(
            "init",
            "mandarin",
            "--topic",
            "Mandarin Spoken",
            "--mode",
            "exact",
            "--embodied",
            "--strategy",
            "language",
            "--subskill",
            "tones-core:Core Tones|Tones",
            "--subskill",
            "core-frames:Core Frames|Frames",
        )
        self.assertEqual(code, 0, err)
        code, _, err = self.run_cli("place", "mandarin", "tones-core=2", "core-frames=1")
        self.assertEqual(code, 0, err)

    def test_cards_never_mutate_session_subskill_levels(self) -> None:
        self._init_mandarin()
        sess_store = SessionStore(self.state_dir)
        before = sess_store.load("mandarin").to_dict()

        code, out, err = self.run_cli(
            "cards", "add", "mandarin", "tones-core",
            "--kind", "audio_listen",
            "--front", "Listen carefully",
            "--back", "hello",
            "--audio-text", "你好",
            "--hanzi", "你好",
            "--pinyin", "nǐ hǎo",
            "--sandhi-pinyin", "ní hǎo",
            "--english", "hello",
            "--origin-wrong", "ni4 hao3",
        )
        self.assertEqual(code, 0, err)
        self.assertIn("c-001", out)

        # Review, lapse to leech, flag, credit, edit, split — Session must stay bit-for-bit identical
        with patch("tutor_engine.cards.cli.intraday_stuck_cards", return_value=[]):  # reach a leech in one day
            for rating in (3, 1, 3, 1, 3, 1, 3, 1):
                code, _, err = self.run_cli("cards", "review-cli", "mandarin", "c-001", "--rating", str(rating), "--typed", "ni4 hao3")
                self.assertEqual(code, 0, err)
        self.run_cli("cards", "flag", "mandarin", "c-001", "--note", "Audio unclear")

        after = sess_store.load("mandarin").to_dict()
        self.assertEqual(before["subskills"], after["subskills"])
        self.assertEqual(before["checks"], after["checks"])
        self.assertEqual(before["turn"], after["turn"])

        # Advisor surfaces CARD_TRIAGE read-only without changing session
        plan = next_action(sess_store.load("mandarin"), state_dir=self.state_dir)
        self.assertIn("CARD_TRIAGE", plan["recommendation"])
        self.assertEqual(len(plan["cards"]["flagged"]), 1)
        self.assertEqual(len(plan["cards"]["leeches"]), 1)

    def test_orphan_subskill_marked_unlinked_never_deleted(self) -> None:
        self._init_mandarin()
        code, _, err = self.run_cli(
            "cards", "add", "mandarin", "core-frames",
            "--kind", "contrast",
            "--front", "bù vs méi",
            "--back", "没 negates completed actions",
            "--left", "bù|habit / volition|不喝咖啡",
            "--right", "méi|completion / past|没喝咖啡",
        )
        self.assertEqual(code, 0, err)

        sess_store = SessionStore(self.state_dir)
        sess = sess_store.load("mandarin")
        remove_subskill(sess, "core-frames")
        sess_store.save(sess)

        deck = CardStore(self.state_dir).load("mandarin", session=sess_store.load("mandarin"))
        self.assertEqual(len(deck.cards), 1)
        self.assertTrue(deck.cards[0].subskill_unlinked)

    def test_anti_parroting_credit_sibling_burying_and_undo(self) -> None:
        self._init_mandarin()
        sess_store = SessionStore(self.state_dir)
        card_store = CardStore(self.state_dir)
        deck = card_store.load("mandarin", create_if_missing=True)
        t0 = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)

        c_listen = add_card(
            deck, kind="audio_listen", front="Listen", back="coffee",
            subskill_id="tones-core", sibling_group="coffee-pair",
            audio={"text": "咖啡", "lang": "zh-CN", "hanzi": "咖啡", "pinyin": "kā fēi", "english": "coffee"},
            now=t0,
        )
        c_prod = add_card(
            deck, kind="audio_produce", front="Say: coffee", back="kā fēi",
            subskill_id="tones-core", sibling_group="coffee-pair",
            audio={"text": "咖啡", "lang": "zh-CN", "hanzi": "咖啡", "pinyin": "kā fēi", "english": "coffee"},
            now=t0,
        )
        card_store.save(deck)

        # Queue deduplicates sibling_group so only 1 sibling appears today
        q0 = build_daily_queue(self.state_dir, course_slug="mandarin", now=t0)
        self.assertEqual(len(q0["cards"]), 1)

        # Review listen -> buries produce sibling for today
        review_card(deck, c_listen.id, rating=RATING_GOOD, now=t0)
        card_store.save(deck)
        q1 = build_daily_queue(self.state_dir, course_slug="mandarin", now=t0 + timedelta(minutes=5))
        self.assertEqual(len(q1["cards"]), 0)

        # Next study day -> produce sibling unburies automatically
        q_next_day = build_daily_queue(self.state_dir, course_slug="mandarin", now=t0 + timedelta(days=1, hours=2))
        self.assertEqual([c.id for c in q_next_day["cards"]], [c_prod.id])

        # Undo restores both reviewed card and unburies sibling immediately
        entry = undo_last_review(deck)
        self.assertIsNotNone(entry)
        card_store.save(deck)
        self.assertIsNone(deck.get_card(c_prod.id).buried_until)
        self.assertEqual(deck.get_card(c_listen.id).reps, 0)

        # Anti-parroting on cards credit: blocked right after explain
        sess = sess_store.load("mandarin")
        record_explanation(sess, "tones-core", note="Explained tone 1", reason="new_material")
        sess_store.save(sess)
        ok, msg, _ = credit_card_from_chat(deck, c_listen.id, session=sess, now=t0)
        self.assertFalse(ok)
        self.assertIn("Anti-parroting", msg)

        # Advance 3 turns -> credit succeeds; immediate second credit blocked (>10 turns rule)
        sess.turn += 3
        ok2, _, _ = credit_card_from_chat(deck, c_listen.id, session=sess, now=t0)
        self.assertTrue(ok2)
        sess.turn += 4
        ok3, msg3, _ = credit_card_from_chat(deck, c_listen.id, session=sess, now=t0)
        self.assertFalse(ok3)
        self.assertIn("wait >10 turns", msg3)

    def test_edit_split_retire_and_signals(self) -> None:
        self._init_mandarin()
        card_store = CardStore(self.state_dir)
        deck = card_store.load("mandarin", create_if_missing=True)
        c1 = add_card(deck, kind="basic", front="Old vague prompt", back="Old back", subskill_id="tones-core")
        c2 = add_card(deck, kind="basic", front="Mature item", back="Answer", subskill_id="tones-core")
        c2.stability = 210.0
        c2.reps = 8
        flag_card(deck, c1.id, note="Too broad")
        edit_card(deck, c1.id, reason="Clarified", front="Sharp prompt", resolve_flag=True)
        self.assertEqual(len(c1.revisions), 1)
        self.assertFalse(c1.is_flagged())

        parent, children = split_card(
            deck, c1.id, reason="Split into two atomic items",
            children=[{"front": "Part 1", "back": "Ans 1"}, {"front": "Part 2", "back": "Ans 2"}],
        )
        self.assertEqual(parent.status, "retired")
        self.assertEqual(len(children), 2)
        card_store.save(deck)

        # Promote tones-core to L4 directly in state to test retire_candidates
        sess_store = SessionStore(self.state_dir)
        sess = sess_store.load("mandarin")
        sess.get_subskill("tones-core").level = 4
        sess_store.save(sess)

        sig = course_card_signals(self.state_dir, sess)
        assert sig is not None
        self.assertEqual([c["id"] for c in sig["retire_candidates"]], [c2.id])

        retire_card(deck, c2.id, reason="Mastered at L4", superseded_by="tones-core-L4")
        self.assertEqual(deck.get_card(c2.id).status, "retired")


class TestListeningRoomServerAndAntiLeak(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name)
        # Keep unit tests fast by pinning edge neural backend in temp state dir
        save_tts_config({"backend": "edge"}, self.state_dir)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main([
                "--state-dir", str(self.state_dir), "init", "mandarin",
                "--topic", "Mandarin Spoken", "--mode", "exact", "--embodied", "--strategy", "language",
                "--subskill", "secret-subskill-sentinel:SECRET_SUBSKILL_NAME|Tones",
            ])
        self.assertEqual(code, 0)
        card_store = CardStore(self.state_dir)
        deck = card_store.load("mandarin", create_if_missing=True)
        c1 = add_card(
            deck,
            kind="audio_listen",
            front="Listen carefully",
            back="SECRET_BACK_ANSWER",
            subskill_id="secret-subskill-sentinel",
            hint="SECRET_HINT_TEXT",
            explanation="SECRET_EXPLANATION_TEXT",
            audio={
                "text": "你好",
                "lang": "zh-CN",
                "hanzi": "SECRET_HANZI_你好",
                "pinyin": "nǐ hǎo",
                "sandhi_pinyin": "ní hǎo",
                "english": "SECRET_ENGLISH_HELLO",
            },
        )
        flag_card(deck, c1.id, note="SECRET_FLAG_SPOILER")
        add_card(
            deck,
            kind="cloze",
            front="我昨天{{c1::没::negation}}喝咖啡",
            back="没",
            subskill_id="secret-subskill-sentinel",
        )
        card_store.save(deck)
        self.server, self.app = create_reviewer_server(self.state_dir, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        self.tmp.cleanup()

    def _req(self, path: str, payload: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    def test_blind_audio_zero_spoiler_leak_and_full_api_cycle(self) -> None:
        status, state = self._req("/api/state")
        self.assertEqual(status, 200)
        raw = json.dumps(state, ensure_ascii=False)
        for sentinel in (
            "SECRET_BACK_ANSWER",
            "SECRET_SUBSKILL_NAME",
            "secret-subskill-sentinel",
            "SECRET_HINT_TEXT",
            "SECRET_EXPLANATION_TEXT",
            "SECRET_HANZI",
            "你好",
            "nǐ hǎo",
            "SECRET_ENGLISH_HELLO",
            "SECRET_FLAG_SPOILER",
        ):
            self.assertNotIn(sentinel, raw, f"Spoiler leaked in pre-reveal /api/state: {sentinel}")

        cid = state["current"]["id"]
        self.assertEqual(cid, "c-001")
        self.assertFalse(state["current"]["front"]["allow_context_before_reveal"])

        # Reveal returns full answer, sandhi diff, flag_note, and intervals
        status, rev = self._req(f"/api/cards/mandarin/{cid}/reveal", {"typed": "ni2 hao3"})
        self.assertEqual(status, 200)
        self.assertEqual(rev["back"]["hanzi"], "SECRET_HANZI_你好")
        self.assertEqual(rev["back"]["flag_note"], "SECRET_FLAG_SPOILER")
        self.assertTrue(rev["back"]["typed_diff"]["exact_match"])
        self.assertEqual(set(rev["intervals"].keys()), {"1", "2", "3", "4"})

        # Flag update
        status, fl = self._req(f"/api/cards/mandarin/{cid}/flag", {"note": "Need clearer sandhi note"})
        self.assertEqual(status, 200)
        self.assertTrue(fl["flagged"])

        # Rate advances queue to c-002 (cloze) without exposing cloze answer in front
        status, rated = self._req(
            f"/api/cards/mandarin/{cid}/rate",
            {"rating": 3, "typed": "ni2 hao3", "ms": 2100, "audio_replays": 1, "course": "all", "overflow": 0},
        )
        self.assertEqual(status, 200)
        self.assertEqual(rated["last_action"]["rated_label"], "Good")
        self.assertEqual(rated["current"]["id"], "c-002")
        self.assertEqual(rated["current"]["kind"], "cloze")
        self.assertNotIn("没", json.dumps(rated["current"]["front"], ensure_ascii=False))

        # Undo restores c-001
        status, undone = self._req("/api/undo", {"course": "all", "overflow": 0})
        self.assertEqual(status, 200)
        self.assertTrue(undone["undone"])
        self.assertEqual(undone["current"]["id"], "c-001")

    def test_audio_file_import_opaque_playback_and_slot_validation(self) -> None:
        # Create a minimal valid RIFF WAV file with a secret filename
        wav_bytes = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little") + (
            (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + (22050).to_bytes(4, "little")
            + (44100).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
        ) + b"data" + (8).to_bytes(4, "little") + (b"\x00\x00" * 4)
        secret_wav = self.state_dir / "SECRET_MAJOR_THIRD_CLIP.wav"
        secret_wav.write_bytes(wav_bytes)

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main([
                "--state-dir", str(self.state_dir), "cards", "add", "mandarin", "secret-subskill-sentinel",
                "--kind", "audio_listen", "--front", "Identify this clip", "--back", "Major third",
                "--audio-file", str(secret_wav), "--english", "Major third",
            ])
        self.assertEqual(code, 0)
        deck = CardStore(self.state_dir).load("mandarin")
        imported_card = deck.cards[-1]
        # Stored filename is opaque hash, never the secret source filename
        self.assertNotIn("SECRET", imported_card.audio["file"])
        self.assertTrue(imported_card.audio["file"].startswith("clip-"))

        # Valid slot=a serves exact WAV bytes
        with urlopen(f"http://127.0.0.1:{self.port}/api/audio/mandarin/{imported_card.id}?slot=a", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), wav_bytes)

        # Invalid slot rejected with 400
        status, err = self._req(f"/api/audio/mandarin/{imported_card.id}?slot=evil")
        self.assertEqual(status, 400)
        self.assertIn("Invalid audio slot", err["error"])

    def test_cross_course_queue_interleaving_and_domain_recipes(self) -> None:
        # Add embodied + open courses with cue & crux cards to verify cross-course queue
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            main([
                "--state-dir", str(self.state_dir), "init", "gym-habit", "--topic", "Gym Habit",
                "--mode", "open", "--embodied", "--subskill", "floor:Minimum Floor|Floor",
            ])
            main(["--state-dir", str(self.state_dir), "place", "gym-habit", "floor=2"])
            main([
                "--state-dir", str(self.state_dir), "cards", "add", "gym-habit", "floor",
                "--kind", "basic", "--tag", "cue",
                "--front", "11:30 PM urge to scroll instead of sleeping before gym day",
                "--back", "Phone on charger across room; 2-set floor locked for tomorrow.",
            ])
        q = build_daily_queue(self.state_dir, course_slug=None)
        slugs_in_queue = {c.slug for c in q["cards"]}
        self.assertEqual(slugs_in_queue, {"mandarin", "gym-habit"})
        self.assertEqual(len(q["courses"]), 2)

    def test_interrogate_regressions_isolation_csrf_duplicates_cloze_and_audio(self) -> None:
        # 1. ./tutor list MUST emit zero stderr warnings when courses have active card decks
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = main(["--state-dir", str(self.state_dir), "list"])
        self.assertEqual(code, 0)
        self.assertEqual(err_buf.getvalue().strip(), "")

        # 2. Cross-origin / text/plain CSRF POST rejected (415 and 403)
        url = f"http://127.0.0.1:{self.port}/api/cards/mandarin/c-001/flag"
        req_plain = Request(url, data=b'{"note":"csrf"}', headers={"Content-Type": "text/plain"}, method="POST")
        with self.assertRaises(HTTPError) as ctx_plain:
            urlopen(req_plain, timeout=5)
        self.assertEqual(ctx_plain.exception.code, 415)

        req_origin = Request(
            url,
            data=b'{"note":"csrf"}',
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            method="POST",
        )
        with self.assertRaises(HTTPError) as ctx_origin:
            urlopen(req_origin, timeout=5)
        self.assertEqual(ctx_origin.exception.code, 403)

        # 3. Non-dict JSON -> 400; boolean rating -> 400
        status, _ = self._req("/api/undo", [1, 2, 3])  # type: ignore[arg-type]
        self.assertEqual(status, 400)
        status, _ = self._req("/api/cards/mandarin/c-001/rate", {"rating": True})
        self.assertEqual(status, 400)

        # 4. Duplicate rapid /rate rejected with 409 Conflict (card no longer due)
        status1, _ = self._req("/api/cards/mandarin/c-001/rate", {"rating": 3, "course": "all", "overflow": 0})
        self.assertEqual(status1, 200)
        status2, _ = self._req("/api/cards/mandarin/c-001/rate", {"rating": 3, "course": "all", "overflow": 0})
        self.assertEqual(status2, 409)

        # 5. Failing sole card with Again (1m) remains eligible via learn-ahead window
        status3, _ = self._req("/api/cards/mandarin/c-002/rate", {"rating": 1, "course": "mandarin", "overflow": 0})
        self.assertEqual(status3, 200)
        _, state_after_lapse = self._req("/api/state?course=mandarin")
        self.assertIsNotNone(state_after_lapse["current"])
        self.assertEqual(state_after_lapse["current"]["id"], "c-002")

        # 6. audio_produce hides audio pre-reveal; multiline cloze masks secret; tone_pair keeps slot A english
        cs = CardStore(self.state_dir)
        deck = cs.load("mandarin")
        c_prod = add_card(
            deck, kind="audio_produce", front="Say hello", back="nǐ hǎo",
            audio={"text": "你好", "lang": "zh-CN", "hanzi": "你好", "pinyin": "nǐ hǎo", "english": "hello"},
        )
        c_ml = add_card(
            deck, kind="cloze", front="Line1\n{{c1::SECRET_A\nSECRET_B}}\nEnd", back="SECRET_A",
        )
        c_tp = add_card(
            deck, kind="tone_pair", front="Compare A/B", back="妈 vs 马",
            audio={"text": "妈", "text_b": "马", "hanzi": "妈", "pinyin": "mā", "english": "mother",
                   "hanzi_b": "马", "pinyin_b": "mǎ", "english_b": "horse"},
        )
        cs.save(deck)

        from tutor_engine.cards.server import serialize_front_card, serialize_reveal_payload
        now_dt = datetime.now(timezone.utc)
        prod_front = serialize_front_card(c_prod, course_topic="Mandarin", subskill_name="", now_dt=now_dt)
        self.assertIsNone(prod_front["front"]["audio"]["url_a"])
        self.assertFalse(prod_front["front"]["audio"]["available"])

        ml_front = serialize_front_card(c_ml, course_topic="Mandarin", subskill_name="", now_dt=now_dt)
        self.assertNotIn("SECRET_A", json.dumps(ml_front))
        self.assertNotIn("SECRET_B", json.dumps(ml_front))

        tp_rev = serialize_reveal_payload(c_tp, course_topic="Mandarin", subskill_name="", now_dt=now_dt)
        self.assertEqual(tp_rev["back"]["tone_pair"]["a"]["english"], "mother")
        self.assertEqual(tp_rev["back"]["tone_pair"]["b"]["english"], "horse")

        # 7. parse_pinyin_syllable supports explicit neutral 0
        self.assertEqual(parse_pinyin_syllable("ma0"), ("ma", 5))

        # 8. GET / serves The Listening Room HTML (200) and tone_pair slot A + B both serve WAV
        with urlopen(f"http://127.0.0.1:{self.port}/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn('data-testid="reviewer"', body)
        with urlopen(f"http://127.0.0.1:{self.port}/api/audio/mandarin/{c_tp.id}?slot=a&v=1", timeout=10) as ra:
            self.assertEqual(ra.status, 200)
            self.assertTrue(ra.read().startswith(b"RIFF"))
        with urlopen(f"http://127.0.0.1:{self.port}/api/audio/mandarin/{c_tp.id}?slot=b&v=1", timeout=10) as rb:
            self.assertEqual(rb.status, 200)
            self.assertTrue(rb.read().startswith(b"RIFF"))

        # 9. split_card is atomic on error and works on audio_listen cards
        before_len = len(deck.cards)
        with self.assertRaises(ValueError):
            split_card(deck, c_prod.id, reason="bad split", children=[
                {"kind": "basic", "front": "ok", "back": "ok"},
                {"kind": "cloze", "front": "no blank here", "back": "bad"},
            ])
        self.assertEqual(len(deck.cards), before_len)
        self.assertEqual(deck.get_card(c_prod.id).status, "active")

    def test_mint_budget_and_language_speak_receipt_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sd = Path(td)
            def cli(*argv: str) -> tuple[int, str, str]:
                ob, eb = io.StringIO(), io.StringIO()
                with redirect_stdout(ob), redirect_stderr(eb):
                    rc = main(["--state-dir", str(sd), *argv])
                return rc, ob.getvalue(), eb.getvalue()

            cli(
                "init", "zh", "--topic", "Spoken Mandarin", "--mode", "exact", "--embodied",
                "--strategy", "language", "--subskill", "tones:Core Tones|Tones",
            )
            cli("place", "zh", "tones=1")

            # Mint 1: sibling pair (listen + produce) counts as ONE mint
            rc1, _, err1 = cli("cards", "add", "zh", "tones", "--kind", "basic", "--sibling-group", "g1", "--front", "F1a", "--back", "B1a")
            rc1b, _, err1b = cli("cards", "add", "zh", "tones", "--kind", "basic", "--sibling-group", "g1", "--front", "F1b", "--back", "B1b")
            self.assertEqual((rc1, rc1b), (0, 0), err1 + err1b)
            # Mint 2 & 3 succeed (A0 language cap = 3)
            self.assertEqual(cli("cards", "add", "zh", "tones", "--front", "F2", "--back", "B2")[0], 0)
            self.assertEqual(cli("cards", "add", "zh", "tones", "--front", "F3", "--back", "B3")[0], 0)
            # Mint 4 rejected with MINT_BUDGET_EXHAUSTED unless --force
            rc4, _, err4 = cli("cards", "add", "zh", "tones", "--front", "F4", "--back", "B4")
            self.assertEqual(rc4, 1)
            self.assertIn("MINT_BUDGET_EXHAUSTED", err4)
            rc4f, _, _ = cli("cards", "add", "zh", "tones", "--front", "F4", "--back", "B4", "--force")
            self.assertEqual(rc4f, 0)

            # After 4 turns without speak receipt, advisor emits LISTEN_DUE
            save_tts_config({"backend": "edge"}, sd)
            sstore = SessionStore(sd)
            sess = sstore.load("zh")
            sess.turn = 5
            sstore.save(sess)
            plan_before = next_action(sstore.load("zh"), state_dir=sd)
            self.assertTrue(plan_before.get("listen_due"))
            self.assertIn("LISTEN_DUE", plan_before["recommendation"])

            # Running cards speak records a receipt and clears LISTEN_DUE
            rc_spk, _, err_spk = cli("cards", "speak", "zh", "--text", "你好", "--lang", "zh-CN")
            self.assertEqual(rc_spk, 0, err_spk)
            plan_after = next_action(sstore.load("zh"), state_dir=sd)
            self.assertFalse(plan_after.get("listen_due"))
            self.assertNotIn("LISTEN_DUE", plan_after["recommendation"])

            # When TTS backend is unconfigured ('none'), speak fails cleanly with TTS_SETUP_REQUIRED
            # and language advisor surfaces onboarding guidance (never falls back to robot say)
            rc_cfg, _, err_cfg = cli("cards", "tts-config", "--backend", "none")
            self.assertEqual(rc_cfg, 0, err_cfg)
            self.assertTrue((sd / "audio" / "tts.json").exists())
            self.assertFalse((sd / "tts.json").exists())
            # Persisting tts.json must never trigger damaged-session warnings on ./tutor list
            rc_list, _, err_list = cli("list")
            self.assertEqual(rc_list, 0)
            self.assertEqual(err_list.strip(), "")
            rc_no_tts, _, err_no_tts = cli("cards", "speak", "zh", "--text", "你好", "--lang", "zh-CN")
            self.assertEqual(rc_no_tts, 1)
            self.assertIn("TTS_SETUP_REQUIRED", err_no_tts)
            plan_onboard = next_action(sstore.load("zh"), state_dir=sd)
            self.assertIn("TTS_SETUP_REQUIRED", plan_onboard["recommendation"])


class LanguageDeckCase(unittest.TestCase):
    T0 = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state_dir = Path(tmp.name)
        self.store = CardStore(self.state_dir)
        self.deck = self.store.load("zh", create_if_missing=True)
        self.store.save(self.deck)

    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state-dir", str(self.state_dir), *argv])
        return code, out.getvalue(), err.getvalue()

    def init_session(self):
        code, _, err = self.cli(
            "init", "zh", "--topic", "Mandarin", "--mode", "exact", "--embodied",
            "--strategy", "language", "--subskill", "tones:Tones|Tones",
        )
        self.assertEqual(code, 0, err)
        return SessionStore(self.state_dir).load("zh")

    def add_new(self, count: int, **kwargs) -> list[Card]:
        cards = [
            add_card(self.deck, **{"kind": "basic", "front": f"Q{i}", "back": f"A{i}", "now": self.T0, **kwargs})
            for i in range(count)
        ]
        self.store.save(self.deck)
        return cards

    def add_reviews(self, count: int, *, due: timedelta = timedelta(hours=-1), stability: float = 10.0, **kwargs) -> list[Card]:
        cards = self.add_new(count, **kwargs)
        for card in cards:
            card.fsrs_state, card.stability, card.reps = "review", stability, 3
            card.last_review_at = (self.T0 - timedelta(days=10)).isoformat()
            card.due_at = (self.T0 + due).isoformat()
        self.store.save(self.deck)
        return cards

    def rate(self, card_id: str, rating: int, *, now: datetime | None = None, ms: int = 5000) -> None:
        _, entry = review_card(self.deck, card_id, rating=rating, ms=ms, now=now or self.T0)
        self.store.save(self.deck)
        self.store.append_revlog("zh", entry)

    def undo(self) -> None:
        entry = undo_last_review(self.deck)
        assert entry is not None
        self.store.save(self.deck)
        self.store.append_revlog("zh", entry)

    def queue(self, *, now: datetime | None = None, **kwargs) -> dict:
        return build_daily_queue(self.state_dir, course_slug="zh", now=now or self.T0, **kwargs)

    def drain(self, limit: int = 60) -> int:
        """Rate Good until the queue is empty; return how many cards were served."""
        for served in range(limit):
            cards = self.queue()["cards"]
            if not cards:
                return served
            self.rate(cards[0].id, RATING_GOOD)
        self.fail("queue never emptied")


class TestQueueGuards(LanguageDeckCase):
    def test_cards_list_cli_works(self) -> None:
        self.add_new(6)
        code, out, err = self.cli("cards", "list", "zh")
        self.assertEqual(code, 0, err)
        self.assertIn("c-006", out)

    def test_daily_cap_spans_ratings_and_undo_restores_allowance(self) -> None:
        self.add_reviews(25)
        self.assertEqual(self.drain(), 20)
        q = self.queue()
        self.assertEqual((q["completed_today"], q["overflow_available"], q["cards"]), (20, 5, []))
        self.assertEqual(len(self.queue(include_overflow=True)["cards"]), 5)
        all_courses = build_daily_queue(self.state_dir, now=self.T0)
        self.assertEqual(all_courses["cards"], [])

        self.undo()
        q = self.queue()
        self.assertEqual((q["completed_today"], len(q["cards"])), (19, 1))

    def test_new_cap_spans_ratings_and_undo_restores_allowance(self) -> None:
        self.add_new(12)
        self.assertEqual(self.drain(), 8)
        self.assertEqual(self.queue()["completed_new_today"], 8)
        self.assertEqual(self.queue()["overflow_available"], 4)
        self.undo()
        self.assertEqual(len(self.queue()["cards"]), 1)

    def test_overdue_debt_freezes_new_cards(self) -> None:
        self.add_new(3)
        overdue = self.add_reviews(1, due=timedelta(days=-1))[0]
        self.assertEqual([c.id for c in self.queue()["cards"]], [overdue.id])
        self.assertEqual(len(self.queue(include_overflow=True)["cards"]), 4)
        self.rate(overdue.id, RATING_GOOD)
        self.assertEqual(len(self.queue()["cards"]), 3)

    def test_deck_caps_are_default_and_overridable(self) -> None:
        self.add_new(6)
        self.deck.daily_cap, self.deck.new_cap = 5, 2
        self.store.save(self.deck)
        self.assertEqual(len(self.queue()["cards"]), 2)
        self.assertEqual(len(self.queue(new_cap=4)["cards"]), 4)
        self.assertEqual(len(build_daily_queue(self.state_dir, now=self.T0)["cards"]), 2)

    def test_again_defers_to_due_cards_then_uses_learn_ahead(self) -> None:
        first, second = self.add_reviews(2)
        self.rate(first.id, RATING_AGAIN)
        self.assertEqual([c.id for c in self.queue()["cards"]], [second.id])
        self.rate(second.id, RATING_GOOD)
        self.assertEqual([c.id for c in self.queue()["cards"]], [first.id])

    def test_learn_ahead_not_blocked_by_unservable_new_cards(self) -> None:
        self.add_new(3)
        self.rate("c-001", RATING_AGAIN)
        self.assertEqual([c.id for c in self.queue(new_cap=1)["cards"]], ["c-001"])

    def test_second_failure_pauses_card_until_tomorrow_and_surfaces_it(self) -> None:
        now = datetime.now(timezone.utc)
        card = self.add_new(1, now=now)[0]
        self.rate(card.id, RATING_AGAIN, now=now)
        self.assertEqual(self.queue(now=now)["intraday_stuck"], 0)
        self.assertEqual(len(self.queue(now=now)["cards"]), 1)
        self.rate(card.id, RATING_AGAIN, now=now)
        q = self.queue(now=now, include_overflow=True)
        self.assertEqual((q["cards"], q["intraday_stuck"], q["intraday_stuck_ids"]), ([], 1, [card.id]))

        self.assertIn(f"STUCK {card.id}", self.cli("cards", "inbox", "zh")[1])
        sess = self.init_session()
        sig = course_card_signals(self.state_dir, sess, now=now)
        assert sig is not None
        self.assertEqual([c["id"] for c in sig["intraday_stuck"]], [card.id])
        self.assertEqual((sig["pass_rate_14d"], sig["pass_samples_14d"], sig["due_count"]), (0.0, 2, 0))
        self.assertIn("1 stuck today", format_signals_line(sig) or "")
        # Stuck-only triage names the stuck card in both the digest and the advisor banner
        self.assertEqual((sig["flagged"], sig["leeches"]), ([], []))
        self.assertIn(f"to inspect {card.id}]", format_signals_line(sig) or "")
        self.assertEqual(self.cli("place", "zh", "tones=1")[0], 0)
        with patch("tutor_engine.advisor.tts_status", return_value={"needs_onboarding": False}):
            plan = next_action(SessionStore(self.state_dir).load("zh"), state_dir=self.state_dir, now=now)
        self.assertEqual(plan["card_triage"], [card.id])
        self.assertIn(f"CARD_TRIAGE: 1 stuck today ({card.id})", plan["recommendation"])
        self.assertIn(f"STUCK {card.id}", self.cli("cards", "inbox", "zh")[1])

        tomorrow = self.queue(now=now + timedelta(days=1, hours=1))
        self.assertEqual((len(tomorrow["cards"]), tomorrow["intraday_stuck"]), (1, 0))
        self.undo()
        self.assertEqual(self.queue(now=now)["intraday_stuck"], 0)

    def test_reentry_mode_after_five_day_gap(self) -> None:
        self.add_reviews(16)
        self.add_new(3)
        self.assertFalse(self.queue()["reentry_mode"])
        entry = {"ts": (self.T0 - timedelta(days=4)).isoformat(), "card_id": "c-001", "rating": 3, "ms": 5000}
        self.store.append_revlog("zh", entry)
        self.assertFalse(self.queue()["reentry_mode"])
        self.store.revlog_path("zh").unlink()
        self.store.append_revlog("zh", {**entry, "ts": (self.T0 - timedelta(days=5)).isoformat()})
        q = self.queue()
        self.assertTrue(q["reentry_mode"])
        self.assertEqual({c.fsrs_state for c in q["cards"]}, {"review"})
        self.assertEqual(len(q["cards"]), 12)
        self.assertEqual(len(self.queue(include_overflow=True)["cards"]), 19)
        self.assertEqual(self.drain(), 12)

    def test_collapse_guard_ignores_tone_pairs(self) -> None:
        cards = self.add_reviews(5)
        for card in cards[:4]:
            self.rate(card.id, RATING_AGAIN, ms=600)
        self.assertFalse(self.queue()["collapse_guard"])
        self.rate(cards[4].id, RATING_GOOD, ms=4000)
        self.assertTrue(self.queue()["collapse_guard"])
        self.assertFalse(self.queue(ignore_collapse_guard=True)["collapse_guard"])
        for card in cards:
            card.kind = "tone_pair"
        self.store.save(self.deck)
        self.assertFalse(self.queue()["collapse_guard"])

    def test_pass_rate_window_excludes_undone_and_old_reviews(self) -> None:
        a, b, c = self.add_reviews(3)
        self.assertEqual(pass_rate_window(self.store, "zh", now=self.T0), (None, 0))
        self.rate(a.id, RATING_GOOD, now=self.T0 - timedelta(days=15))
        self.rate(b.id, RATING_GOOD)
        self.rate(c.id, RATING_AGAIN)
        self.assertEqual(pass_rate_window(self.store, "zh", now=self.T0), (0.5, 2))
        self.undo()
        self.assertEqual(pass_rate_window(self.store, "zh", now=self.T0), (1.0, 1))

    def test_pace_updates_and_forecast(self) -> None:
        code, out, err = self.cli(
            "cards", "pace", "zh", "--daily-cap", "15", "--new-cap", "3",
            "--retention", "0.85", "--minutes", "6", "--wave", "2", "--json",
        )
        self.assertEqual(code, 0, err)
        pace = json.loads(out)
        self.assertEqual((pace["daily_cap"], pace["new_cap"], pace["active_wave"]), (15, 3, 2))
        deck = self.store.load("zh")
        self.assertEqual((deck.desired_retention, deck.daily_minutes_cap), (0.85, 6))
        self.assertEqual(self.cli("cards", "pace", "zh", "--retention", "0.5")[0], 1)
        self.assertIn("30-day forecast", self.cli("cards", "pace", "zh")[1])

        self.assertEqual(forecast_daily_load(deck, new_per_day=0)["reviews_per_day"], 0)
        low, high = (forecast_daily_load(deck, new_per_day=n)["reviews_per_day"] for n in (2, 8))
        self.assertLess(low, high)
        deck.desired_retention = 0.95
        self.assertGreater(forecast_daily_load(deck, new_per_day=8)["reviews_per_day"], high)

    def test_legacy_deck_json_loads_with_defaults(self) -> None:
        deck = CardDeck.from_dict({"slug": "old", "cards": [
            {"id": "c-001", "slug": "old", "kind": "basic", "front": "f", "back": "b", "created_at": "", "updated_at": ""},
        ]})
        self.assertEqual((deck.daily_cap, deck.new_cap, deck.daily_minutes_cap, deck.active_wave), (20, 8, 8, 1))
        self.assertEqual((deck.known_seeds, deck.cards[0].anchor, deck.cards[0].wave), ([], "", None))


    def test_all_courses_queue_respects_each_course_budget(self) -> None:
        self.add_reviews(6)
        self.add_new(3)
        self.deck.daily_cap = 4
        self.store.save(self.deck)
        other = self.store.load("de", create_if_missing=True)
        other.new_cap = 2
        learning = add_card(other, kind="basic", front="L", back="A", now=self.T0)
        for i in range(4):
            add_card(other, kind="basic", front=f"D{i}", back="A", now=self.T0)
        _, entry = review_card(other, learning.id, rating=RATING_AGAIN, now=self.T0)
        self.store.save(other)
        self.store.append_revlog("de", entry)

        def served(**kwargs) -> list[tuple[str, str]]:
            q = build_daily_queue(self.state_dir, now=self.T0, **kwargs)
            return sorted((c.slug, c.fsrs_state) for c in q["cards"])

        self.assertEqual(served(), [("de", "new")] + [("zh", "review")] * 4)
        self.rate("c-001", RATING_GOOD)
        self.assertEqual(served().count(("zh", "review")), 3)
        q = build_daily_queue(self.state_dir, now=self.T0)
        self.assertEqual(q["total_due"], len(q["cards"]) + q["overflow_available"])
        self.assertEqual(len(served(include_overflow=True)), 5 + 3 + 4)
        for card_id in ("c-002", "c-003", "c-004"):
            self.rate(card_id, RATING_GOOD)
        self.assertEqual(served(), [("de", "new")])
        # With its new cards spent, a course still falls back to its own learn-ahead retry
        self.assertEqual({c.id for c in other.cards if c.fsrs_state == "learning"}, {learning.id})
        other.new_cap = 1
        self.store.save(other)
        self.assertEqual(served(), [("de", "learning")])

    def test_all_courses_queue_freezes_new_cards_of_a_course_in_debt(self) -> None:
        self.add_reviews(1, due=timedelta(days=-2))
        self.add_new(2)
        q = build_daily_queue(self.state_dir, now=self.T0)
        self.assertEqual([c.fsrs_state for c in q["cards"]], ["review"])

    def test_review_cli_rejects_staged_and_paused_cards(self) -> None:
        now = datetime.now(timezone.utc)
        staged = self.add_new(1, wave=2, now=now)[0]
        paused = self.add_new(1, now=now)[0]
        for _ in range(2):
            self.rate(paused.id, RATING_AGAIN, now=now)
        for card, reason in ((staged, "staged for wave 2"), (paused, "paused until tomorrow")):
            for force in ((), ("--force",)):
                code, _, err = self.cli("cards", "review-cli", "zh", card.id, "--rating", "3", *force)
                self.assertEqual(code, 1)
                self.assertIn(reason, err)
        self.assertEqual(self.store.load("zh").get_card(staged.id).reps, 0)
        self.assertEqual(self.cli("cards", "pace", "zh", "--wave", "2")[0], 0)
        self.assertEqual(self.cli("cards", "review-cli", "zh", staged.id, "--rating", "3")[0], 0)


class TestReviewLifecycleHardening(LanguageDeckCase):
    def test_tone_pair_swap_grades_the_slot_that_plays(self) -> None:
        now = datetime.now(timezone.utc)
        audio = {"text": "买", "pinyin": "mǎi", "sandhi_pinyin": "mái", "text_b": "卖", "pinyin_b": "mài"}
        card = self.add_new(1, kind="tone_pair", audio=audio, now=now)[0]
        self.assertEqual((tone_pair_swapped(card), typed_target(card)), (False, ("mǎi", "mái")))
        card.reps = 1
        self.assertEqual((tone_pair_swapped(card), typed_target(card)), (True, ("mài", "")))
        seen = set()
        for card.reps in range(2, 20):
            swapped = hashlib.sha256(f"{card.id}:{card.reps}".encode()).digest()[0] & 1 == 1
            self.assertEqual(tone_pair_swapped(card), swapped)
            seen.add(swapped)
        self.assertEqual(seen, {True, False})
        self.assertFalse(tone_pair_swapped(self.add_reviews(1)[0]))

        for reps, typed, mismatch in ((0, "mai3", False), (1, "mai4", False), (1, "mai3", True)):
            card.reps, card.recent_mistakes = reps, []
            self.store.save(self.deck)
            code, _, err = self.cli("cards", "review-cli", "zh", card.id, "--rating", "3", "--typed", typed)
            self.assertEqual(code, 0, err)
            self.deck = self.store.load("zh")
            card = self.deck.get_card(card.id)
            self.assertEqual(bool(card.recent_mistakes), mismatch, (reps, typed))

    def test_edit_updates_every_slot_b_field(self) -> None:
        card = self.add_new(1, kind="tone_pair", audio={"text": "买", "pinyin": "mǎi", "text_b": "卖", "pinyin_b": "mài"})[0]
        code, _, err = self.cli(
            "cards", "edit", "zh", card.id, "--reason", "r", "--audio-text-b", "麦", "--hanzi-b", "麦",
            "--pinyin-b", "mài", "--english-b", "wheat",
        )
        self.assertEqual(code, 0, err)
        audio = self.store.load("zh").get_card(card.id).audio
        self.assertEqual([audio[k] for k in ("text_b", "hanzi_b", "pinyin_b", "english_b")], ["麦", "麦", "mài", "wheat"])
        self.assertEqual((audio["text"], audio["pinyin"]), ("买", "mǎi"))

    def test_undo_keeps_later_flags_and_checks_the_expected_card(self) -> None:
        first, second = self.add_new(2)
        flag_card(self.deck, second.id, note="old", now=self.T0 - timedelta(days=1))
        for card, before, note in ((first, None, "new"), (second, "old", "newer")):
            self.rate(card.id, RATING_GOOD)
            flag_card(self.deck, card.id, note=note, now=self.T0 + timedelta(minutes=1))
            other = second if card is first else first
            with self.assertRaisesRegex(ValueError, "more recently"):
                undo_last_review(self.deck, expected_card_id=other.id)
            self.assertIsNotNone(undo_last_review(self.deck, expected_card_id=card.id))
            restored = self.deck.get_card(card.id)
            self.assertEqual((restored.reps, restored.is_flagged(), restored.flag["note"]), (0, True, note))
        # A flag that predates the review survives, and nothing is invented
        self.rate(second.id, RATING_GOOD)
        undo_last_review(self.deck)
        self.assertEqual(self.deck.get_card(second.id).flag["note"], "newer")
        self.assertIsNone(undo_last_review(self.deck, expected_card_id=second.id))

    def test_split_children_are_siblings_and_only_one_shows_per_day(self) -> None:
        children = [{"front": "a", "back": "b"}, {"front": "c", "back": "d"}]
        plain, grouped = self.add_new(1)[0], self.add_new(1, sibling_group="pair")[0]
        self.rate(plain.id, RATING_GOOD)
        for parent, group in ((plain, f"split-{plain.id}"), (grouped, "pair")):
            _, created = split_card(self.deck, parent.id, children=children, reason="r", now=self.T0)
            self.assertEqual([c.sibling_group for c in created], [group, group])
            self.assertEqual(parent.superseded_by, ",".join(c.id for c in created))
            self.store.save(self.deck)
            shown = [c.id for c in self.queue()["cards"] if c.sibling_group == group]
            self.assertEqual(len(shown), 1)
            self.rate(shown[0], RATING_GOOD)
            self.assertFalse([c for c in self.queue()["cards"] if c.sibling_group == group])
        tomorrow = self.queue(now=self.T0 + timedelta(days=1))
        self.assertTrue({c.sibling_group for c in tomorrow["cards"]} >= {"pair", f"split-{plain.id}"})

    def test_late_minted_sibling_waits_until_tomorrow(self) -> None:
        listen = self.add_new(1, sibling_group="pair")[0]
        self.assertIsNone(self.add_new(1, sibling_group="pair")[0].buried_until)
        self.rate(listen.id, RATING_GOOD)
        late, unrelated = self.add_new(1, sibling_group="pair")[0], self.add_new(1, sibling_group="other")[0]
        self.assertEqual((late.buried_until, unrelated.buried_until), (study_day_key(self.T0), None))
        self.assertEqual([c.id for c in self.queue()["cards"]], [unrelated.id])
        next_day = add_card(
            self.deck, kind="basic", front="Q", back="A", sibling_group="pair", now=self.T0 + timedelta(days=1)
        )
        self.assertIsNone(next_day.buried_until)


class TestRecallEvidence(LanguageDeckCase):
    @staticmethod
    def _audio(hanzi: str, pinyin: str) -> dict:
        return {"text": hanzi, "hanzi": hanzi, "pinyin": pinyin, "lang": "zh-CN"}

    def test_known_chunks_require_recall_and_merge_seeds(self) -> None:
        sess = self.init_session()
        proven = self.add_reviews(1, kind="audio_listen", audio=self._audio("咖啡", "kā fēi"))[0]
        failed = self.add_new(1, kind="audio_listen", audio=self._audio("牛奶", "niú nǎi"))[0]
        self.add_reviews(1, kind="audio_produce", front="Say: good morning")
        self.add_reviews(1, kind="audio_listen", audio=self._audio("喝", "hē"), stability=0.5)
        leech = self.add_reviews(1, kind="audio_listen", audio=self._audio("茶", "chá"))[0]
        leech.leech = True
        self.add_reviews(1, kind="cloze", front="我{{c1::没}}去", back="没", stability=5.0)
        self.rate(failed.id, RATING_AGAIN)
        self.deck.known_seeds = [
            {"text": "水", "reading": "shuǐ", "ivl_days": 100},
            {"text": "人", "reading": "", "ivl_days": 400},
            {"text": "咖啡", "reading": "", "ivl_days": 300},
            {"text": "牛奶", "reading": "", "ivl_days": 300},
        ]
        self.store.save(self.deck)

        sig = course_card_signals(self.state_dir, sess, now=self.T0)
        assert sig is not None
        self.assertEqual(sig["known_chunks"], ["咖啡 (kā fēi)", "我没去", "人", "水 (shuǐ)"])
        self.assertEqual(sig["known_seeds_count"], 4)

        self.rate(proven.id, RATING_AGAIN)
        sig = course_card_signals(self.state_dir, sess, now=self.T0)
        assert sig is not None
        self.assertNotIn("咖啡 (kā fēi)", sig["known_chunks"])
        self.assertNotIn("咖啡", sig["known_chunks"])

        self.deck.known_seeds = [{"text": f"w{i}", "ivl_days": 100 + i} for i in range(50)]
        self.store.save(self.deck)
        sig = course_card_signals(self.state_dir, sess, now=self.T0)
        assert sig is not None
        self.assertEqual(len(sig["known_chunks"]), 30)
        self.assertEqual(sig["known_chunks"][1], "w49")

    def test_known_chunks_need_two_distinct_study_days(self) -> None:
        sess = self.init_session()
        card = self.add_new(1, kind="audio_listen", audio=self._audio("咖啡", "kā fēi"))[0]

        def known(now: datetime) -> list[str]:
            sig = course_card_signals(self.state_dir, sess, now=now)
            assert sig is not None
            return sig["known_chunks"]

        self.rate(card.id, RATING_GOOD)
        self.rate(card.id, RATING_GOOD, now=self.T0 + timedelta(minutes=1))
        self.assertEqual(card.fsrs_state, "review")
        self.assertEqual(known(self.T0), [])
        # One pass so far is not evidence against a mature imported seed
        self.deck.known_seeds = [{"text": "咖啡", "reading": "", "ivl_days": 300}]
        self.store.save(self.deck)
        self.assertEqual(known(self.T0), ["咖啡"])
        self.deck.known_seeds = []

        later = self.T0 + timedelta(days=3)
        self.rate(card.id, RATING_GOOD, now=later)
        self.assertEqual(known(later), ["咖啡 (kā fēi)"])
        self.undo()
        self.assertEqual(known(later), [])

    def test_edited_vocabulary_must_be_proven_again(self) -> None:
        sess = self.init_session()

        def known(now: datetime) -> list[str]:
            self.store.save(self.deck)
            sig = course_card_signals(self.state_dir, sess, now=now)
            assert sig is not None
            return sig["known_chunks"]

        def day(n: int) -> datetime:
            return self.T0 + timedelta(days=n)

        for patch_kwargs in ({"back": "water"}, {}):  # new meaning too, or only the spoken word
            card = self.add_new(1, kind="audio_listen", back="tea", audio=self._audio("茶", "chá"))[0]
            self.rate(card.id, RATING_GOOD)
            self.rate(card.id, RATING_GOOD, now=day(3))
            edit_card(self.deck, card.id, reason="english", audio_patch={"english": "tea"}, hint="h", now=day(4))
            self.assertEqual(known(day(4)), ["茶 (chá)"])
            edit_card(self.deck, card.id, reason="swap", audio_patch=self._audio("水", "shuǐ"), now=day(5), **patch_kwargs)
            edit_card(self.deck, card.id, reason="note", explanation="later note", now=day(8))
            self.assertEqual(known(day(5)), [])
            self.rate(card.id, RATING_GOOD, now=day(6))
            self.assertEqual(known(day(6)), [])
            self.rate(card.id, RATING_GOOD, now=day(20))
            self.assertEqual(known(day(20)), ["水 (shuǐ)"])
            retire_card(self.deck, card.id, reason="done")

        legacy = self.add_reviews(1, kind="audio_listen", audio=self._audio("人", "rén"))[0]
        self.assertEqual(known(self.T0), ["人 (rén)"])
        edit_card(self.deck, legacy.id, reason="swap", back="someone else")
        self.assertEqual(known(self.T0), [])

    def test_known_chunks_legacy_snapshot_without_revlog(self) -> None:
        sess = self.init_session()
        cards = self.add_reviews(3, kind="audio_listen", audio=self._audio("茶", "chá"))
        for card, text, reps, stability in zip(cards, ("茶", "水", "人"), (2, 1, 2), (3.0, 9.0, 2.9)):
            card.audio, card.reps, card.stability = self._audio(text, ""), reps, stability
        self.store.save(self.deck)
        sig = course_card_signals(self.state_dir, sess, now=self.T0)
        assert sig is not None
        self.assertEqual(sig["known_chunks"], ["茶"])

    def test_credit_rejects_buried_sibling_and_future_review(self) -> None:
        listen, produce = self.add_new(2, sibling_group="pair")
        self.rate(listen.id, RATING_GOOD)
        later = self.T0 + timedelta(minutes=5)
        ok, msg, entry = credit_card_from_chat(self.deck, produce.id, now=later)
        self.assertEqual((ok, entry, produce.reps), (False, None, 0))
        self.assertIn("buried", msg)
        ok, msg, _ = credit_card_from_chat(self.deck, listen.id, now=later)
        self.assertFalse(ok)
        self.assertIn("not due", msg)
        self.assertTrue(credit_card_from_chat(self.deck, produce.id, now=self.T0 + timedelta(days=1, hours=1))[0])

    def test_delayed_learning_step_uses_recall_stability(self) -> None:
        for fsrs_state in ("learning", "relearning"):
            state = MemoryState(fsrs_state, 0.212, 6.4, 1, 0, self.T0, 0.0)
            same_day = schedule_review(state, RATING_GOOD, now=self.T0 + timedelta(minutes=1))
            delayed = {r: schedule_review(state, r, now=self.T0 + timedelta(days=7)) for r in (1, 2, 3, 4)}
            self.assertAlmostEqual(same_day.stability, short_term_stability(0.212, RATING_GOOD), places=4)
            self.assertGreater(delayed[RATING_GOOD].stability, same_day.stability)
            self.assertLessEqual(delayed[RATING_AGAIN].stability, state.stability)
            self.assertLess(delayed[RATING_HARD].stability, delayed[RATING_GOOD].stability)
            self.assertLess(delayed[RATING_GOOD].stability, delayed[RATING_EASY].stability)


class TestAtomicCloze(LanguageDeckCase):
    def test_lint_rules(self) -> None:
        accepted = [
            ("我昨天{{c1::没::negation}}喝咖啡", "没", ""),
            ("Line1\n{{c1::A\nB}}\nEnd", "A", ""),
            ("↧ 昨天 ↧ 我和我的朋友{{c1::没}}去那家咖啡店", "没", "↧ 昨天 ↧"),
            ("Ich ___ gestern zu Hause", "war; was", ""),
        ]
        for front, back, anchor in accepted:
            self.assertEqual(lint_cloze_atomicity(front, back, anchor=anchor), [], front)
        rejected = [
            ("{{c1::a}} {{c2::b}}", "a", "multiple blanks"),
            ("a ___ b ___", "x", "multiple blanks"),
            ("我{{c1::打}}球", "1. to hit 2. to play", "multiple dictionary senses"),
            ("我{{c1::打}}球", "to hit; to play; to call", "multiple dictionary senses"),
            ("我{{c1::打}}球", " ".join(["word"] * 13), "exceeds 12 words"),
            ("我昨天和我的朋友一起{{c1::没}}去那家咖啡店", "没", "CJK characters"),
            (" ".join(["word"] * 14) + " {{c1::x}}", "x", "15 words"),
        ]
        for front, back, reason in rejected:
            self.assertIn(reason, "; ".join(lint_cloze_atomicity(front, back)), front)

    def test_cli_enforces_lint_unless_forced_and_persists_anchor(self) -> None:
        add = ("cards", "add", "zh", "--kind", "cloze")
        for front, back in (("{{c1::a}} {{c2::b}}", "a"), ("我{{c1::打}}球", "1. hit 2. play"), ("字" * 15 + "{{c1::没}}", "没")):
            code, _, err = self.cli(*add, "--front", front, "--back", back)
            self.assertEqual(code, 1)
            self.assertIn("not atomic" if "c2" not in front else "exactly one blank", err)
            self.assertEqual(self.cli(*add, "--front", front, "--back", back, "--force")[0], 0)

        code, out, err = self.cli(
            *add, "--front", "我{{c1::没}}喝咖啡", "--back", "没", "--anchor", "↧ 昨天 ↧", "--wave", "2", "--json"
        )
        self.assertEqual(code, 0, err)
        card = json.loads(out)
        self.assertEqual((card["anchor"], card["wave"]), ("↧ 昨天 ↧", 2))
        code, _, err = self.cli("cards", "edit", "zh", card["id"], "--reason", "cue", "--anchor", "↧ 今天 ↧", "--wave", "3")
        self.assertEqual(code, 0, err)
        # A forced multi-blank card stays editable, but no edit may introduce extra blanks
        self.assertEqual(self.cli("cards", "edit", "zh", "c-001", "--reason", "hint", "--hint", "h")[0], 0)
        self.assertEqual(self.cli("cards", "edit", "zh", card["id"], "--reason", "x", "--front", "___ ___")[0], 1)
        saved = self.store.load("zh").get_card(card["id"])
        self.assertEqual((saved.anchor, saved.wave), ("↧ 今天 ↧", 3))

    def test_edit_keeps_the_inline_span_and_back_in_sync(self) -> None:
        card = self.add_new(1, kind="cloze", front="Ich {{c1::bin::sein}} da", back="bin")[0]

        def edit(**kwargs) -> tuple[str, str]:
            edit_card(self.deck, card.id, reason="r", **kwargs)
            return card.front, card.back

        self.assertEqual(edit(back=" war "), ("Ich {{c1::war::sein}} da", "war"))
        self.assertEqual(edit(front="Du {{c1::warst}} da"), ("Du {{c1::warst}} da", "warst"))
        self.assertEqual(edit(front="Er {{c1::ist}} da", back="ist"), ("Er {{c1::ist}} da", "ist"))
        for kwargs in (
            {"front": "Er {{c1::war}} da", "back": "ist"}, {"front": "Er {{c1::ist}} da", "back": "Ist"}, {"back": "a::b"},
        ):
            with self.assertRaisesRegex(ValueError, "Conflicting cloze answers"):
                edit(**kwargs, enforce_atomic_cloze=False)
        self.assertEqual((card.front, card.back, len(card.revisions)), ("Er {{c1::ist}} da", "ist", 3))
        self.assertEqual(edit(front="Er ___ da", back="war"), ("Er ___ da", "war"))
        self.assertEqual(edit(back="ist"), ("Er ___ da", "ist"))

        # Text that --back writes into the front obeys the script policy too
        self.deck.script_policy = "spoken_first"
        pinyin = self.add_new(1, kind="cloze", front="wǒ {{c1::hē}} chá", back="hē")[0]
        with self.assertRaisesRegex(ValueError, "Spoken-first"):
            edit_card(self.deck, pinyin.id, reason="r", back="喝")

    def test_cues_and_anchors_may_not_equal_the_answer(self) -> None:
        for front, back, anchor in (("{{c1::zuótiān}} wǒ", "zuótiān", "↧ Zuótiān ↧"), ("___ wǒ", "zuótiān", "zuótiān")):
            self.assertIn("answer spoiler", "; ".join(lint_cloze_atomicity(front, back, anchor=anchor)))
        self.assertIn("answer spoiler", "; ".join(lint_cloze_cue("wǒ hē {{c1::chá::Chá}}")))
        self.assertIn("answer spoiler", "; ".join(lint_cloze_cue("wǒ hē ___", hint="chá", back="chá")))
        self.assertEqual(lint_cloze_cue("wǒ hē {{c1::chá::Use chá (tea)}}", hint="tea"), [])

        base = {"kind": "cloze", "front": "wǒ {{c1::hē}} chá", "back": "hē"}
        for kwargs in ({"hint": "hē"}, {"anchor": "hē"}, {"front": "wǒ {{c1::hē::hē}} chá"}):
            with self.assertRaisesRegex(ValueError, "answer spoiler"):
                add_card(self.deck, **{**base, **kwargs})
        card = add_card(self.deck, **base)
        for kwargs in ({"hint": "HĒ"}, {"anchor": "hē"}, {"back": "chá", "anchor": "chá"}):
            with self.assertRaisesRegex(ValueError, "answer spoiler"):
                edit_card(self.deck, card.id, reason="r", **kwargs)

        # An inherited anchor that a child now blanks is dropped instead of blocking the split
        parent = add_card(self.deck, kind="cloze", front="zuótiān wǒ {{c1::hē}} chá", back="hē", anchor="zuótiān")
        _, children = split_card(self.deck, parent.id, reason="r", children=[
            {"front": "{{c1::zuótiān}} wǒ hē chá", "back": "zuótiān"}, {"front": "zuótiān wǒ hē {{c1::chá}}", "back": "chá"},
        ])
        self.assertEqual([c.anchor for c in children], ["", "zuótiān"])

    def test_split_rejects_non_atomic_child_without_mutating_deck(self) -> None:
        parent = self.add_new(1, kind="cloze", front="我{{c1::没}}去", back="没")[0]
        with self.assertRaises(ValueError):
            split_card(self.deck, parent.id, reason="r", children=[
                {"front": "他{{c1::没}}去", "back": "没"},
                {"front": "字" * 15 + "{{c1::没}}", "back": "没"},
            ])
        self.assertEqual((len(self.deck.cards), parent.status), (1, "active"))


    def test_cue_lint_rejects_grammar_labels_and_allows_lexical_cues(self) -> None:
        for cue in ("completed", "go · completed", "Past Tense", "past-tense", "NEGATION", "Präteritum", "dative"):
            self.assertTrue(lint_cloze_cue(f"a {{{{c1::x::{cue}}}}} b"), cue)
            self.assertTrue(lint_cloze_cue("a {{c1::x}} b", hint=cue), cue)
        for cue in ("gehen", "Use qù (to go)", "buy", "respect", "tense", "complete"):
            self.assertEqual(lint_cloze_cue(f"a {{{{c1::x::{cue}}}}} b", hint=cue), [], cue)

    def test_completeness_lint(self) -> None:
        audio, english = {"text": "x"}, {"english": "y"}
        for kind, meta, missing in (
            ("cloze", None, ["audio", "english"]), ("cloze", audio, ["english"]), ("cloze", english, ["audio"]),
            ("cloze", {"file": "clip", **english}, []), ("audio_listen", audio, ["english"]),
            ("audio_produce", audio, []), ("audio_produce", english, ["audio"]), ("basic", None, []),
        ):
            self.assertEqual(lint_language_card_completeness(kind, meta), missing, (kind, meta))


class TestPhraseMint(LanguageDeckCase):
    def mint(self, **kwargs) -> list[Card]:
        return mint_phrase(self.deck, **{"text": "Ich bin in Berlin.", "meaning": "I am in Berlin.", **kwargs})

    def test_both_input_forms_mint_identical_cards(self) -> None:
        self.deck.script_policy = "spoken_first"
        hanzi, pinyin = "我要水。", "wǒ yào shuǐ."
        native = self.mint(text=hanzi, reading=pinyin, meaning="I want water.", gap="yào")
        romanized = self.mint(text=pinyin, script=hanzi, meaning="I want water.", gap="yào")
        view = lambda cards: [(c.kind, c.front, c.back, c.audio, c.sibling_group) for c in cards]
        self.assertEqual(view(native), view(romanized))
        self.assertEqual(
            native[0].audio,
            {"text": hanzi, "lang": "zh-CN", "hanzi": hanzi, "pinyin": pinyin, "english": "I want water."},
        )

    def test_gap_blanks_the_first_whole_word_only(self) -> None:
        for text, gap, front in (
            ("Ich bin in Berlin.", "in", "Ich bin {{c1::in}} Berlin."),
            ("ja, ja, ja", "ja", "{{c1::ja}}, ja, ja"),
            ("我没去", "没", "我{{c1::没}}去"),
            ("Er ist gegangen.", "ge", "Er ist {{c1::ge}}gangen."),
        ):
            self.assertEqual(self.mint(text=text, gap=gap, kinds=["cloze"])[0].front, front)

    def test_rejected_phrases_leave_the_deck_untouched(self) -> None:
        self.deck.script_policy, self.deck.default_lang = "spoken_first", "de-DE"
        for kwargs, reason in (
            ({"gap": "nach"}, "does not appear"),
            ({"gap": "in", "cue": "dative"}, "grammar spoiler"),
            ({"gap": "in", "cue": "In"}, "answer spoiler"),
            ({"gap": "Ich", "anchor": "→ ich"}, "answer spoiler"),
            ({"gap": "in", "cue": "a::b"}, "plain text"),
            ({"cue": "sein"}, "only apply"),
            ({"kinds": ["cloze"]}, "needs --gap"),
            ({"kinds": ["listen", "sing"]}, "subset"),
            ({"kinds": []}, "subset"),
            ({"meaning": " "}, "non-empty"),
            ({"text": "我要水"}, "--reading"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, reason):
                self.mint(**kwargs)
        self.assertEqual((self.deck.cards, self.deck.next_card_num), ([], 1))
        # Listening alone never shows the script, so it needs no reading
        self.assertEqual([c.kind for c in self.mint(text="我要水", kinds=["listen"])], ["audio_listen"])
        self.assertEqual(self.mint(gap="in", cue="dative", enforce_limits=False)[2].front, "Ich bin {{c1::in::dative}} Berlin.")

    def test_next_day_is_due_at_the_next_study_day(self) -> None:
        local = datetime(2026, 12, 20, 14, 0).astimezone()
        for now in (local, local.replace(hour=1), local.replace(hour=23, minute=59)):
            due = next_study_day_start(now)
            self.assertEqual(study_days_elapsed(now, due), 1)
            self.assertEqual(study_days_elapsed(now, due - timedelta(seconds=1)), 0)
            self.assertEqual(due.utcoffset(), timedelta(0))
        cards = self.mint(next_day=True, now=self.T0)
        self.assertEqual(len({c.sibling_group for c in cards}), 1)
        self.store.save(self.deck)
        self.assertEqual(self.queue(include_overflow=True)["cards"], [])
        tomorrow = next_study_day_start(self.T0)
        self.assertEqual([c.id for c in self.queue(now=tomorrow)["cards"]], [cards[0].id])


class TestAnkiSeed(LanguageDeckCase):
    NOTES = [
        # (mid, deck, queue, ivl, fields)
        (1, 10, 2, 120, "<b>咖</b>啡[sound:kafei.mp3]\x1fkā fēi\x1fcoffee&nbsp;<br>drink"),
        (1, 10, 2, 200, "咖啡\x1fkā fēi\x1fcoffee (duplicate)"),
        (1, 10, 2, 89, "牛奶\x1fniú nǎi\x1fmilk"),
        (1, 10, -1, 300, "茶\x1fchá\x1ftea (suspended)"),
        (2, 10, 2, 90, "我{{c1::没::neg}}去\x1f"),
        (3, 11, 2, 400, "house\x1fHaus"),
    ]
    DECKS = {10: "Chinese::HSK 1", 11: "German"}
    FIELDS = {1: ["Hanzi", "Pinyin", "English"], 2: ["Text", "Back Extra"], 3: ["Front", "Back"]}

    def build_db(self, name: str, *, modern: bool) -> Path:
        path = self.state_dir / name
        conn = sqlite3.connect(path)
        conn.create_collation("unicase", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
        conn.execute("CREATE TABLE col (id INTEGER PRIMARY KEY, models TEXT, decks TEXT)")
        if modern:
            conn.execute("INSERT INTO col VALUES (1, '', '')")
            conn.execute("CREATE TABLE decks (id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE unicase)")
            conn.execute("CREATE UNIQUE INDEX idx_decks_name ON decks (name)")
            conn.execute("CREATE TABLE notetypes (id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE unicase)")
            conn.execute(
                "CREATE TABLE fields (ntid INTEGER, ord INTEGER, name TEXT NOT NULL COLLATE unicase, "
                "PRIMARY KEY (ntid, ord)) WITHOUT ROWID"
            )
            conn.executemany("INSERT INTO decks VALUES (?, ?)", [(d, n.replace("::", "\x1f")) for d, n in self.DECKS.items()])
            conn.executemany(
                "INSERT INTO fields VALUES (?, ?, ?)",
                [(mid, i, n) for mid, names in self.FIELDS.items() for i, n in enumerate(names)],
            )
        else:
            models = {str(m): {"flds": [{"name": n, "ord": i} for i, n in enumerate(names)]} for m, names in self.FIELDS.items()}
            decks = {str(d): {"name": n} for d, n in self.DECKS.items()}
            conn.execute("INSERT INTO col VALUES (1, ?, ?)", (json.dumps(models), json.dumps(decks)))
        conn.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, mid INTEGER, flds TEXT)")
        conn.execute("CREATE TABLE cards (id INTEGER PRIMARY KEY, nid INTEGER, did INTEGER, odid INTEGER, queue INTEGER, ivl INTEGER)")
        for i, (mid, did, queue, ivl, flds) in enumerate(self.NOTES, 1):
            conn.execute("INSERT INTO notes VALUES (?, ?, ?)", (i, mid, flds))
            # First card sits in a filtered deck whose home deck is `did`
            conn.execute("INSERT INTO cards VALUES (?, ?, ?, ?, ?, ?)", (i, i, 99 if i == 1 else did, did if i == 1 else 0, queue, ivl))
        conn.commit()
        conn.close()
        return path

    def test_cli_requires_explicit_permission(self) -> None:
        db = self.build_db("collection.anki2", modern=True)
        code, _, err = self.cli("cards", "seed-anki", "zh", "--anki-db", str(db))
        self.assertEqual(code, 1)
        self.assertIn("--approved-by-user", err)
        self.assertEqual(self.store.load("zh").known_seeds, [])

    def test_modern_and_legacy_collections_seed_read_only(self) -> None:
        for modern in (True, False):
            with self.subTest(modern=modern):
                db = self.build_db(f"odd #name {modern}.anki2", modern=modern)
                before, files = db.read_bytes(), sorted(p.name for p in self.state_dir.iterdir())
                deck = CardDeck(slug="x", created_at="", updated_at="")
                preview = seed_from_anki(deck, db, deck_filter="chinese::hsk", dry_run=True)
                self.assertEqual((preview["added_count"], preview["total_seeds"], deck.known_seeds), (2, 0, []))

                summary = seed_from_anki(deck, db, deck_filter="chinese::hsk")
                self.assertEqual((summary["scanned_mature"], summary["added_count"], summary["total_seeds"]), (3, 2, 2))
                self.assertEqual(summary["matched_decks"], ["Chinese::HSK 1"])
                self.assertEqual(deck.known_seeds[0], {
                    "text": "咖啡", "reading": "kā fēi", "meaning": "coffee (duplicate)",
                    "source_deck": "Chinese::HSK 1", "ivl_days": 200,
                })
                self.assertEqual(deck.known_seeds[1]["text"], "我没去")
                self.assertEqual(deck.cards, [])
                self.assertEqual(seed_from_anki(deck, db, deck_filter="HSK")["added_count"], 0)
                self.assertEqual(seed_from_anki(deck, db, limit=1)["sample"][0]["text"], "house")
                self.assertEqual(db.read_bytes(), before)
                self.assertEqual(sorted(p.name for p in self.state_dir.iterdir()), files)

    def test_apkg_seeds_through_cli(self) -> None:
        db = self.build_db("source.anki2", modern=False)
        apkg = self.state_dir / "export.apkg"
        with zipfile.ZipFile(apkg, "w") as archive:
            archive.write(db, "collection.anki21")
            archive.writestr("collection.anki2", b"stub")
        before = apkg.read_bytes()
        args = ("cards", "seed-anki", "zh", "--approved-by-user", "--anki-db", str(apkg), "--json")
        code, out, err = self.cli(*args)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["added_count"], 3)
        deck = self.store.load("zh")
        self.assertEqual((len(deck.known_seeds), deck.cards), (3, []))
        self.assertEqual(json.loads(self.cli(*args)[1])["added_count"], 0)
        self.assertEqual(apkg.read_bytes(), before)
        sig = course_card_signals(self.state_dir, self.init_session())
        assert sig is not None
        self.assertEqual(sig["known_seeds_count"], 3)

    def test_unreadable_collections_fail_cleanly(self) -> None:
        zstd = self.state_dir / "new.apkg"
        with zipfile.ZipFile(zstd, "w") as archive:
            archive.writestr("collection.anki21b", b"zstd")
            archive.writestr("collection.anki2", b"stub")
        with self.assertRaisesRegex(ValueError, "Support older Anki versions"):
            seed_from_anki(self.deck, zstd)
        junk = self.state_dir / "junk.anki2"
        junk.write_bytes(b"not a database" * 100)
        with self.assertRaisesRegex(ValueError, "Could not read"):
            seed_from_anki(self.deck, junk)


if __name__ == "__main__":
    unittest.main()
