"""Comprehensive tests for Elenchus's FSRS-6 dynamic flashcards, audio helpers, and Listening Room server."""

from __future__ import annotations

import io
import json
import math
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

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
    study_day_key,
    study_days_elapsed,
)
from tutor_engine.cards.queue import build_daily_queue
from tutor_engine.cards.server import create_reviewer_server
from tutor_engine.cards.signals import course_card_signals
from tutor_engine.cards.store import (
    CardStore,
    add_card,
    credit_card_from_chat,
    edit_card,
    flag_card,
    retire_card,
    review_card,
    split_card,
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
            "--front", "不 vs 没",
            "--back", "没 negates completed actions",
            "--left", "不|habit / volition|不喝咖啡",
            "--right", "没|completion / past|没喝咖啡",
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
                "--audio-file", str(secret_wav),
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


if __name__ == "__main__":
    unittest.main()
