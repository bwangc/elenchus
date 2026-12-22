"""Listening Room HTTP contract for daily progress, blind cues and review pauses."""

from __future__ import annotations

import io
import json
import re
import shutil
import socket
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from http.client import HTTPConnection
from unittest.mock import patch

from tutor_engine.cards.fsrs import RATING_AGAIN, RATING_GOOD
from tutor_engine.cards.models import Card
from tutor_engine.cards.scenes import add_scene
from tutor_engine.cards.server import ReviewerApp, _attach_cloze_hanzi, _make_handler, _split_pinyin_syllables
from tutor_engine.cards.store import add_card, review_card
from tutor_engine.cli import main


class TestReviewerV1(unittest.TestCase):
    NOW = datetime(2026, 12, 20, 20, tzinfo=timezone.utc)

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = ReviewerApp(tmp.name, default_course="zh")
        self.addCleanup(self.app.close)
        self.store = self.app.card_store
        self.deck = self.store.load("zh", create_if_missing=True)
        clock = patch("tutor_engine.cards.server.datetime")
        clock.start().now.return_value = self.NOW
        self.addCleanup(clock.stop)

    def request(self, path: str, body: dict | None = None, *, status: int = 200):
        """Exercise the HTTP parser and handler over a connected pair without binding a port."""
        client, peer = socket.socketpair()
        with client, peer, ThreadPoolExecutor(max_workers=1) as worker:
            client.settimeout(5)
            peer.settimeout(5)
            conn = HTTPConnection("localhost")
            conn.sock = client
            if body is None:
                conn.request("GET", path)
            else:
                conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            served = worker.submit(_make_handler(self.app), peer, ("127.0.0.1", 0), None)
            with conn.getresponse() as response:
                raw = response.read().decode("utf-8")
            served.result()
            self.assertEqual(response.status, status, raw)
            return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw

    def add_cards(self, count: int) -> list[Card]:
        cards = [add_card(self.deck, kind="basic", front=f"Q{i}", back=f"A{i}", now=self.NOW) for i in range(count)]
        self.store.save(self.deck)
        return cards

    def init_course(self, *options: str) -> None:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main([
                "--state-dir", str(self.store.state_dir), "init", "zh", "--topic", "Course", "--mode", "exact",
                "--subskill", "aspect:SECRET_SUBSKILL|Aspect", *options,
            ])
        self.assertEqual(code, 0)

    def front_of(self, card: Card) -> dict:
        """Serve one card as the sole active card, as the queue would."""
        for other in self.deck.cards:
            other.status = "active" if other.id == card.id else "suspended"
        self.store.save(self.deck)
        self.deck = self.store.load("zh")
        current = self.request("/api/state?course=zh")["current"]
        self.assertEqual(current["id"], card.id)
        return current["front"]

    def rate(self, card: Card, rating: int, **options) -> dict:
        return self.request(f"/api/cards/zh/{card.id}/rate", {"rating": rating, **options})

    def test_daily_progress_and_cap_survive_restart(self) -> None:
        self.deck.daily_cap = 1
        first, _ = self.add_cards(2)
        self.rate(first, RATING_GOOD)
        undone = self.request("/api/undo", {})
        self.assertEqual(undone["queue"]["completed_today"], 0)
        self.rate(first, RATING_GOOD)
        self.assertEqual(self.request("/api/state")["queue"]["completed_today"], 1)

        self.app.close()
        self.app = ReviewerApp(self.store.state_dir, default_course="zh")
        self.addCleanup(self.app.close)
        state = self.request("/api/state")
        self.assertEqual(state["queue"]["completed_today"], 1)
        self.assertEqual(state["queue"]["overflow_available"], 1)
        self.assertIsNone(state["queue"]["retention_30d"])
        self.assertEqual(state["queue"]["retention_samples"], 0)
        self.assertIsNone(state["current"])

    def test_cloze_cue_is_separate_from_the_blank_and_deduplicated(self) -> None:
        add_card(
            self.deck, kind="cloze", front="昨天我{{c1::没::  Negation  }}喝茶。", back="没",
            anchor="↧ 昨天 ↧", hint="NEGATION", now=self.NOW,
        )
        self.store.save(self.deck)
        front = self.request("/api/state")["current"]["front"]
        self.assertEqual(
            front["cloze_segments"],
            [{"type": "text", "value": "昨天我"}, {"type": "blank"}, {"type": "text", "value": "喝茶。"}],
        )
        self.assertEqual(front["cloze_cue"], "Negation")
        self.assertEqual(front["hint"], "")
        self.assertEqual(front["anchor"], "昨天")
        self.assertTrue(front["anchor_inline"])
        self.assertEqual(front["lang"], "zh")
        self.assertNotIn("没", json.dumps(front, ensure_ascii=False))

    def test_legacy_cloze_cues_and_distinct_hint(self) -> None:
        card = add_card(
            self.deck, kind="cloze", front="{{c1::One:: first }} {{c2::two:: }} {{c3::three::third}}",
            back="count", hint="Count aloud", anchor=" ⇠ → ⊙ Gestern 〰 ↫ ", enforce_atomic_cloze=False,
            now=self.NOW,
        )
        add_card(self.deck, kind="cloze", front="I ___ tea.", back="drink", now=self.NOW)
        self.store.save(self.deck)
        front = self.request("/api/state")["current"]["front"]
        self.assertEqual([s for s in front["cloze_segments"] if s["type"] == "blank"], [{"type": "blank"}] * 3)
        self.assertEqual(front["cloze_cue"], "first · third")
        self.assertEqual(front["hint"], "Count aloud")
        self.assertEqual(front["anchor"], "Gestern")
        self.assertEqual(front["lang"], "")
        next_front = self.rate(card, RATING_GOOD)["current"]["front"]
        self.assertEqual(next_front["cloze_segments"][1], {"type": "blank"})
        self.assertEqual(next_front["cloze_cue"], "")

    def test_cloze_audio_and_matching_hanzi_are_revealed_together(self) -> None:
        with patch("tutor_engine.cards.store.datetime") as clock, redirect_stdout(io.StringIO()):
            clock.now.return_value = self.NOW
            code = main([
                "--state-dir", str(self.store.state_dir), "cards", "add", "zh", "--kind", "cloze",
                "--front", "昨天，我{{c1::没::negation}}喝茶。", "--back", "没", "--audio-text", "昨天我没喝茶",
                "--hanzi", "昨天 我没喝茶！", "--pinyin", "zuó tiān wǒ méi hē chá",
                "--english", "I didn't drink tea yesterday.",
            ])
        self.assertEqual(code, 0)
        current = self.request("/api/state")["current"]
        self.assertIsNone(current["front"]["audio"])
        self.assertEqual(current["front"]["lang"], "zh-CN")
        self.assertNotIn("没", json.dumps(current, ensure_ascii=False))
        back = self.request(f"/api/cards/zh/{current['id']}/reveal", {})["back"]
        self.assertIn(f"/api/audio/zh/{current['id']}?slot=a", back["audio_url_a"])
        self.assertEqual(back["cloze_filled"][1], {"type": "fill", "value": "没"})
        self.assertEqual(back["hanzi"], "昨天 我没喝茶！")
        self.assertTrue(back["cloze_matches_hanzi"])
        self.assertEqual(back["pinyin"], "zuó tiān wǒ méi hē chá")
        self.assertEqual(back["english"], "I didn't drink tea yesterday.")

    def test_different_hanzi_is_preserved_on_reveal(self) -> None:
        cloze = add_card(
            self.deck, kind="cloze", front="我___茶。", back="喝", audio={"hanzi": "你喝茶。"}, now=self.NOW,
        )
        self.store.save(self.deck)
        back = self.request(f"/api/cards/zh/{cloze.id}/reveal", {})["back"]
        self.assertEqual(back["cloze_filled"][1], {"type": "fill", "value": "喝"})
        self.assertFalse(back["cloze_matches_hanzi"])
        self.assertEqual(back["hanzi"], "你喝茶。")

    def test_audio_produce_withholds_the_model_until_reveal(self) -> None:
        produce = add_card(
            self.deck, kind="audio_produce", front="Say tea", back="茶",
            audio={"lang": "zh-TW", "text": "茶", "hanzi": "茶"}, now=self.NOW,
        )
        self.store.save(self.deck)
        front = self.request("/api/state")["current"]["front"]
        self.assertEqual(front["lang"], "zh-TW")
        self.assertIsNone(front["audio"]["url_a"])
        self.assertFalse(front["audio"]["available"])
        self.assertFalse(front["audio"]["allow_typed"])
        self.assertTrue(front["can_record"])
        self.assertNotIn("茶", json.dumps(front, ensure_ascii=False))
        back = self.request(f"/api/cards/zh/{produce.id}/reveal", {})["back"]
        self.assertIn(f"/api/audio/zh/{produce.id}?slot=a", back["audio_url_a"])
        self.assertFalse(back["cloze_matches_hanzi"])

    def test_anchor_visible_on_cloze_and_only_after_reveal_on_blind_cards(self) -> None:
        cloze = add_card(
            self.deck, kind="cloze", front="我{{c1::没}}喝茶。", back="没", anchor="↧ 昨天 ↧", now=self.NOW
        )
        listen = add_card(
            self.deck, kind="audio_listen", front="Listen", back="tea", audio={"text": "茶"},
            anchor="↧ 明天 ↧", hint="明天", now=self.NOW,
        )
        pair = add_card(
            self.deck, kind="tone_pair", front="Compare", back="A / B", audio={"text": "妈", "text_b": "马"},
            anchor="↧ 明天 ↧", now=self.NOW,
        )
        self.store.save(self.deck)
        front = self.request("/api/state")["current"]["front"]
        self.assertEqual(front["anchor"], "昨天")
        self.assertFalse(front["anchor_inline"])
        self.assertEqual(front["cloze_cue"], "")
        self.assertNotIn("没", json.dumps(front, ensure_ascii=False))
        self.rate(cloze, RATING_GOOD)
        for card in (listen, pair):
            with self.subTest(kind=card.kind):
                state = self.request("/api/state")
                self.assertEqual(state["current"]["id"], card.id)
                front = state["current"]["front"]
                self.assertEqual(front["anchor"], "")
                self.assertFalse(front["anchor_inline"])
                self.assertEqual(front["cloze_cue"], "")
                self.assertEqual(front["hint"], "")
                self.assertNotIn("明天", json.dumps(state, ensure_ascii=False))
                reveal = self.request(f"/api/cards/zh/{card.id}/reveal", {})
                self.assertEqual(reveal["back"]["anchor"], "明天")
                self.rate(card, RATING_GOOD)

    def test_stuck_card_rejects_direct_rating_until_undo(self) -> None:
        card = self.add_cards(1)[0]
        self.rate(card, RATING_AGAIN)
        paused = self.rate(card, RATING_AGAIN)
        self.assertEqual(paused["queue"]["intraday_stuck"], 1)
        self.assertIsNone(paused["current"])
        self.request(
            f"/api/cards/zh/{card.id}/rate",
            {"rating": RATING_GOOD, "ignore_collapse": 1, "overflow": 1},
            status=409,
        )
        self.assertEqual(len(self.store.read_effective_revlog("zh")), 2)
        restored = self.request("/api/undo", {})
        self.assertEqual(restored["queue"]["intraday_stuck"], 0)
        self.assertEqual(restored["current"]["id"], card.id)

    def test_reentry_after_five_study_days(self) -> None:
        previous = self.NOW - timedelta(days=5)
        card = add_card(self.deck, kind="basic", front="Q", back="A", now=previous)
        _, entry = review_card(self.deck, card.id, rating=RATING_GOOD, now=previous)
        self.store.save(self.deck)
        self.store.append_revlog("zh", entry)
        state = self.request("/api/state")
        self.assertTrue(state["queue"]["reentry_mode"])
        self.assertEqual(state["queue"]["completed_today"], 0)
        self.assertEqual(state["current"]["id"], card.id)

    def test_collapse_pauses_and_requires_explicit_continuation(self) -> None:
        cards = self.add_cards(7)
        self.rate(cards[0], RATING_GOOD, ms=4000)
        for card in cards[1:4]:
            self.rate(card, RATING_AGAIN, ms=1499)
        at_limit = self.rate(cards[4], RATING_AGAIN, ms=1500)
        self.assertFalse(at_limit["queue"]["collapse_guard"])
        self.request("/api/undo", {})
        rated = self.rate(cards[4], RATING_AGAIN, ms=1499)
        self.assertIsNone(rated["current"])
        paused = self.request("/api/state")
        self.assertTrue(paused["queue"]["collapse_guard"])
        self.assertTrue(paused["queue"]["can_undo"])
        self.assertIsNone(paused["current"])
        restored = self.request("/api/undo", {})
        self.assertFalse(restored["queue"]["collapse_guard"])
        self.assertEqual(restored["current"]["id"], cards[4].id)
        self.rate(cards[4], RATING_AGAIN, ms=1499)

        for value in ("1", "true", "yes"):
            resumed = self.request("/api/state?ignore_collapse=" + value)
            self.assertFalse(resumed["queue"]["collapse_guard"])
            self.assertEqual(resumed["current"]["id"], cards[5].id)
        rated = self.rate(cards[5], RATING_AGAIN, ms=700, ignore_collapse=1)
        self.assertEqual(rated["current"]["id"], cards[6].id)
        undone = self.request("/api/undo", {"ignore_collapse": True})
        self.assertEqual(undone["current"]["id"], cards[5].id)
        self.assertIsNone(self.request("/api/state?ignore_collapse=0")["current"])

    def test_cloze_front_translation_and_spoken_first_reveal(self) -> None:
        self.deck.script_policy = "spoken_first"
        self.deck.default_lang = "zh-CN"
        cloze = add_card(
            self.deck,
            kind="cloze",
            front="zuótiān wǒ {{c1::qù le::go · completed}} Běijīng.",
            back="qù le",
            anchor="zuótiān",
            hint="I went to Beijing yesterday.",
            audio={
                "lang": "zh-CN",
                "text": "昨天我去了北京。",
                "hanzi": "昨天我去了北京。",
                "pinyin": "zuótiān wǒ qù le Běijīng.",
                "english": "I went to Beijing yesterday.",
            },
            now=self.NOW,
        )
        listen = add_card(
            self.deck,
            kind="audio_listen",
            front="Listen",
            back="water",
            audio={"lang": "zh-CN", "text": "水", "hanzi": "水", "pinyin": "shuǐ", "english": "water"},
            now=self.NOW,
        )
        self.store.save(self.deck)

        state = self.request("/api/state")
        front = state["current"]["front"]
        self.assertEqual(front["translation"], "I went to Beijing yesterday.")
        self.assertEqual(front["cloze_cue"], "go · completed")
        self.assertEqual(front["hint"], "")  # deduplicated against translation
        self.assertEqual(front["lang"], "zh-Latn")
        self.assertTrue(front["anchor_inline"])
        # Visible pinyin carries its characters; the blank carries nothing
        self.assertEqual(
            front["cloze_segments"],
            [
                {"type": "text", "value": "zuótiān wǒ ", "hanzi": "昨天我"},
                {"type": "blank"},
                {"type": "text", "value": " Běijīng.", "hanzi": "北京"},
            ],
        )
        serialized_state = json.dumps(state, ensure_ascii=False)
        for secret in ("去", "了", "qù le"):
            self.assertNotIn(secret, serialized_state)

        reveal = self.request(f"/api/cards/zh/{cloze.id}/reveal", {})
        back = reveal["back"]
        self.assertEqual(back["script_policy"], "spoken_first")
        self.assertTrue(back["cloze_matches_pinyin"])
        self.assertFalse(back["cloze_matches_hanzi"])
        self.assertEqual(back["hanzi"], "昨天我去了北京。")
        self.assertIs(back["cloze_inline_hanzi"], True)
        self.assertEqual([seg["hanzi"] for seg in back["cloze_filled"]], ["昨天我", "去了", "北京"])
        self.assertIn(f"/api/audio/zh/{cloze.id}?slot=a", back["audio_url_a"])

        # Blind audio card MUST NEVER expose translation on front
        self.rate(cloze, RATING_GOOD)
        listen_state = self.request("/api/state")
        self.assertEqual(listen_state["current"]["id"], listen.id)
        self.assertEqual(listen_state["current"]["front"]["translation"], "")
        self.assertNotIn("water", json.dumps(listen_state["current"]["front"], ensure_ascii=False))
        self.assertNotIn("水", json.dumps(listen_state["current"]["front"], ensure_ascii=False))

    def pinyin_cloze(self, front: str, hanzi: str, *, back: str = "answer") -> tuple[dict, dict]:
        card = add_card(
            self.deck, kind="cloze", front=front, back=back, now=self.NOW, enforce_script_policy=False,
            audio={"lang": "zh-CN", "text": hanzi, "hanzi": hanzi},
        )
        front_payload = self.front_of(card)
        return front_payload, self.request(f"/api/cards/zh/{card.id}/reveal", {})["back"]

    def test_erhua_clozes_align_without_shifting_into_the_blank(self) -> None:
        for front, hanzi, segments in (
            ("wǒ zài zhèr {{c1::děng}} nǐ.", "我在这儿等你。", ["我在这儿", "等", "你"]),
            ("nǐ {{c1::děng}} yīhuìr ba!", "你等一会儿吧！", ["你", "等", "一会儿吧"]),
            ("tā qù {{c1::nǎr}} le?", "他去哪儿了？", ["他去", "哪儿", "了"]),
            ("chī yīdiǎnr {{c1::dōngxi}}.", "吃一点儿东西。", ["吃一点儿", "东西", ""]),
            ("wǒ érzi {{c1::xǐhuan}} xióngmāo.", "我儿子喜欢熊猫。", ["我儿子", "喜欢", "熊猫"]),
        ):
            with self.subTest(front=front):
                payload, back = self.pinyin_cloze(front, hanzi)
                self.assertEqual(
                    [seg.get("hanzi") for seg in payload["cloze_segments"]], [segments[0], None, segments[2]]
                )
                self.assertNotIn(segments[1], json.dumps(payload, ensure_ascii=False))
                self.assertIs(back["cloze_inline_hanzi"], True)
                self.assertEqual([seg["hanzi"] for seg in back["cloze_filled"]], segments)

    def test_legacy_blank_takes_its_character_count_from_the_back(self) -> None:
        front, back = self.pinyin_cloze("wǒ ___ chá.", "我喝茶。", back="hē")
        self.assertEqual([seg.get("hanzi") for seg in front["cloze_segments"]], ["我", None, "茶"])
        self.assertEqual([seg["hanzi"] for seg in back["cloze_filled"]], ["我", "喝", "茶"])

    def test_unaligned_cloze_omits_front_hanzi_and_falls_back_on_reveal(self) -> None:
        for front, hanzi in (
            ("wǒ {{c1::qù}} Běijīng.", "我去了北京。"),
            ("wǒ {{c1::qù le}} Běijīng.", "我去北京。"),
            ("wǒ {{c1::chàng}} KTV.", "我唱歌厅。"),
            ("wǒ sān diǎn {{c1::qù}}.", "我3点去。"),
            ("wǒ 3 diǎn {{c1::qù}}.", "我三点去。"),
            ("wǒ {{c1::qù}} Běijīng.", ""),
        ):
            with self.subTest(front=front, hanzi=hanzi):
                payload, back = self.pinyin_cloze(front, hanzi)
                self.assertTrue(all("hanzi" not in seg for seg in payload["cloze_segments"]))
                self.assertIsNone(re.search(r"[\u3400-\u9fff]", json.dumps(payload, ensure_ascii=False)))
                self.assertIs(back["cloze_inline_hanzi"], False)
                self.assertTrue(all("hanzi" not in seg for seg in back["cloze_filled"]))
                self.assertEqual(back["hanzi"], hanzi)

    def test_attach_cloze_hanzi_leaves_segments_untouched_on_mismatch(self) -> None:
        segments = [{"type": "text", "value": "wǒ "}, {"type": "blank"}]
        original = [dict(seg) for seg in segments]
        self.assertFalse(_attach_cloze_hanzi(segments, full_front="wǒ {{c1::qù}}", back="", hanzi="我去了"))
        self.assertEqual(segments, original)

    def test_blind_and_speaking_fronts_withhold_every_reading(self) -> None:
        self.deck.script_policy = "spoken_first"
        audio = {
            "lang": "zh-CN", "text": "妈", "hanzi": "妈", "pinyin": "mā", "english": "mother",
            "text_b": "马", "hanzi_b": "马", "pinyin_b": "mǎ", "english_b": "horse",
        }
        for kind in ("audio_listen", "tone_pair", "audio_produce"):
            with self.subTest(kind=kind):
                card = add_card(self.deck, kind=kind, front="Cue", back="Answer", audio=dict(audio), now=self.NOW)
                self.front_of(card)
                state = json.dumps(self.request("/api/state?course=zh"), ensure_ascii=False)
                for secret in ("妈", "马", "mā", "mǎ", "mother", "horse"):
                    self.assertNotIn(secret, state)

    def test_pinyin_splitter_matches_the_template(self) -> None:
        samples = {
            "zuótiān wǒ qù le Běijīng.": ["zuó", "tiān", "wǒ", "qù", "le", "Běi", "jīng"],
            "zhèr yīhuìr yìdiǎnr wánr": ["zhèr", "yī", "huìr", "yì", "diǎnr", "wánr"],
            "Xī'ān nǚ'ér érzi èrshí": ["Xī", "ān", "nǚ", "ér", "ér", "zi", "èr", "shí"],
            "xióngmāo xiōngdì qióng yòng": ["xióng", "māo", "xiōng", "dì", "qióng", "yòng"],
            "nánrén zhuāngzi lüèguò xuéyuàn": ["nán", "rén", "zhuāng", "zi", "lüè", "guò", "xué", "yuàn"],
            "KTV WeChat": ["KTV", "WeChat"],
        }
        for text, expected in samples.items():
            with self.subTest(text=text):
                self.assertEqual(_split_pinyin_syllables(text), expected)
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        html = self.request("/")
        source = html[html.index("const pinyinSyllableRe"):html.index("function tonedPinyin")]
        words = [word for text in samples for word in re.findall(r"[^\W_]+", text)]
        script = f"{source}\nconsole.log(JSON.stringify({json.dumps(words)}.map(splitPinyinWord)));"
        out = subprocess.run([node, "-"], input=script, text=True, capture_output=True, check=True, timeout=5).stdout
        self.assertEqual(json.loads(out), [_split_pinyin_syllables(word) for word in words])

    def test_tone_pair_swaps_audio_reveal_and_typed_target_together(self) -> None:
        self.init_course("--strategy", "language")
        words = {"mā": b"RIFF-ma1", "mǎ": b"RIFF-ma3"}
        clips = self.store.state_dir / "audio" / "zh"
        clips.mkdir(parents=True)
        (clips / "clip-1.wav").write_bytes(words["mā"])
        (clips / "clip-3.wav").write_bytes(words["mǎ"])
        card = add_card(
            self.deck, kind="tone_pair", front="mā or mǎ", back="A mā, B mǎ", now=self.NOW,
            audio={
                "lang": "zh-CN", "file": "clip-1.wav", "file_b": "clip-3.wav", "hanzi": "妈", "hanzi_b": "马",
                "pinyin": "mā", "pinyin_b": "mǎ", "english": "mother", "english_b": "horse",
            },
        )
        first = {}
        for reps in range(12):
            with self.subTest(reps=reps):
                self.deck.get_card(card.id).reps = reps
                self.store.save(self.deck)
                self.deck = self.store.load("zh")
                back = self.request(f"/api/cards/zh/{card.id}/reveal", {"typed": "ma1"})["back"]
                pair = back["tone_pair"]
                self.assertEqual({pair["a"]["pinyin"], pair["b"]["pinyin"]}, set(words))
                for slot in ("a", "b"):
                    self.assertIn(f"slot={slot}", back[f"audio_url_{slot}"])
                    self.assertEqual(self.app.audio_bytes("zh", card.id, slot=slot), words[pair[slot]["pinyin"]])
                self.assertEqual(pair["a"]["english"], "mother" if pair["a"]["hanzi"] == "妈" else "horse")
                first[reps] = pair["a"]["pinyin"]
                self.assertEqual(back["typed_diff"]["exact_match"], first[reps] == "mā")
        self.assertEqual(first[0], "mā")
        self.assertEqual(first[1], "mǎ")
        self.assertEqual({first[reps] for reps in range(2, 12)}, set(words))

    def test_rating_a_swapped_tone_pair_grades_the_audible_slot(self) -> None:
        card = add_card(
            self.deck, kind="tone_pair", front="Compare", back="A / B", now=self.NOW,
            audio={"lang": "zh-CN", "text": "妈", "text_b": "马", "pinyin": "mā", "pinyin_b": "mǎ"},
        )
        card.reps = 1
        self.store.save(self.deck)
        self.rate(card, RATING_GOOD, typed="ma3")
        self.assertEqual(self.store.load("zh").get_card(card.id).recent_mistakes, [])

    def test_language_fronts_withhold_authored_prompts_audio_and_context(self) -> None:
        self.init_course("--strategy", "language")
        audio = {"lang": "zh-CN", "text": "水", "pinyin": "shuǐ", "text_b": "睡", "pinyin_b": "shuì"}
        for kind in ("audio_listen", "tone_pair", "basic", "cloze", "audio_produce"):
            with self.subTest(kind=kind):
                text = "wǒ hē {{c1::SECRET}}" if kind == "cloze" else "PROMPT"
                card = add_card(
                    self.deck, kind=kind, front=text, back="SECRET", audio=dict(audio), subskill_id="aspect",
                    now=self.NOW, enforce_script_policy=False,
                )
                front = self.front_of(card)
                self.assertFalse(front["allow_context_before_reveal"])
                self.assertNotIn("SECRET", json.dumps(front))
                self.assertEqual(front["can_record"], kind in ("cloze", "audio_produce"))
                self.assertEqual(front["prompt"], "PROMPT" if kind in ("basic", "audio_produce") else "")
                if kind in ("audio_listen", "tone_pair"):
                    # Listen asks for meaning, so only tone pairs take typed pinyin.
                    self.assertEqual(front["audio"]["allow_typed"], kind == "tone_pair")
                    self.assertEqual(front["audio"]["input_mode"], "pinyin")
                elif kind == "audio_produce":
                    self.assertFalse(front["audio"]["allow_typed"])
                    self.assertIsNone(front["audio"]["url_a"])
                else:
                    self.assertIsNone(front["audio"])
                back = self.request(f"/api/cards/zh/{card.id}/reveal", {})["back"]
                self.assertIn("slot=a", back["audio_url_a"])

    def test_non_language_audio_keeps_its_prompt_without_pinyin_input(self) -> None:
        self.init_course()
        for lang in ("", "zh-CN", "en-US"):
            with self.subTest(lang=lang):
                clip = {"file": "clip-1.wav", "lang": lang}
                listen = add_card(
                    self.deck, kind="audio_listen", front="Name the interval", back="M3", audio=dict(clip), now=self.NOW
                )
                front = self.front_of(listen)
                self.assertEqual(front["prompt"], "Name the interval")
                self.assertEqual(front["audio"]["input_mode"], "text")
                self.assertFalse(front["audio"]["allow_typed"])
                basic = add_card(self.deck, kind="basic", front="Hear it", back="M3", audio=dict(clip), now=self.NOW)
                front = self.front_of(basic)
                self.assertTrue(front["audio"]["available"])
                self.assertTrue(front["allow_context_before_reveal"])

    def test_cold_recording_requires_model_audio(self) -> None:
        produce = add_card(self.deck, kind="audio_produce", front="Say tea", back="茶", now=self.NOW)
        cloze = add_card(self.deck, kind="cloze", front="I {{c1::drink}} tea.", back="drink", now=self.NOW)
        for card in (produce, cloze):
            with self.subTest(kind=card.kind):
                self.assertFalse(self.front_of(card)["can_record"])

    def test_orphan_language_deck_still_hides_blind_prompt(self) -> None:
        self.deck.default_lang = "zh-CN"
        self.deck.script_policy = "spoken_first"
        listen = add_card(
            self.deck, kind="audio_listen", front="Say shuǐ (water)", back="water",
            audio={"lang": "zh-CN", "text": "水", "hanzi": "水", "pinyin": "shuǐ", "english": "water"},
            now=self.NOW,
        )
        front = self.front_of(listen)
        self.assertEqual(front["prompt"], "")
        self.assertFalse(front["allow_context_before_reveal"])
        self.assertNotIn("shuǐ", json.dumps(front, ensure_ascii=False))

    def test_duplicate_rate_retry_and_cross_card_undo_are_rejected(self) -> None:
        first, second = self.add_cards(2)
        state = self.request("/api/state")
        reps = state["current"]["reps"]
        self.request(f"/api/cards/zh/{first.id}/rate", {"rating": RATING_AGAIN, "expected_reps": reps})
        # Identical HTTP retry carries stale expected_reps -> 409 Conflict instead of burning both attempts
        self.request(f"/api/cards/zh/{first.id}/rate", {"rating": RATING_AGAIN, "expected_reps": reps}, status=409)
        self.assertEqual(self.store.load("zh").get_card(first.id).reps, 1)

        # If another card is reviewed via CLI, web Undo refuses to undo that other card
        deck = self.store.load("zh")
        _, entry = review_card(deck, second.id, rating=RATING_GOOD, source="cli", now=self.NOW)
        self.store.commit_review(deck, entry)
        self.request("/api/undo", {}, status=400)
        self.assertEqual(self.store.load("zh").get_card(second.id).reps, 1)

    def test_scene_front_built_by_the_template_reaches_the_api_without_leaking(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        def line(text: str, meaning: str) -> dict:
            return {"text": text, "reading": "", "meaning": meaning}

        turns = [
            {"them": line("Ist das Tee?", "Is that tea?"), "reply": line("Das ist Kaffee.", "That is coffee.")},
            {"them": line("Kaffee?", "Coffee?"), "reply": line("Tee.", "Tea.")},
        ]
        add_scene(self.deck, situation="At a cafe", turns=turns, taught="ist das Tee Kaffee", now=self.NOW)
        self.store.save(self.deck)
        scene = self.request("/api/state?course=zh")["scene"]
        html = self.request("/")
        source = "".join(
            html[html.index(start):html.index(end)]
            for start, end in (("function cardPath", "function queueParams"), ("function sceneCard", "function focusText"))
        )
        script = f"""{source}
        const card = sceneCard({json.dumps(scene)});
        console.log(JSON.stringify([card, cardPath(card, "reveal"), cardPath(card, "answer"), cardPath({{slug: "zh", id: "c"}}, "rate")]));"""
        out = subprocess.run([node, "-"], input=script, text=True, capture_output=True, check=True, timeout=5).stdout
        card, reveal, answer, rate = json.loads(out)
        self.assertEqual(rate, "/api/cards/zh/c/rate")
        self.assertEqual((card["front"]["prompt"], card["turn"], card["total"]), ("At a cafe", 0, 2))
        for secret in ("Ist das", "Kaffee", "tea", "side=reply"):
            self.assertNotIn(secret, out)
        self.assertEqual(self.request(reveal, {"typed": "", "turn": card["turn"]})["reply"]["pinyin"], "Das ist Kaffee.")
        body = {"turn": 0, "result": "not_caught", "course": "zh", "overflow": 1, "ignore_collapse": 0}
        with patch.object(self.app, "get_state", wraps=self.app.get_state) as state:
            self.assertEqual(self.request(answer, body)["scene"]["turn"], 1)
        self.assertTrue(state.call_args.kwargs["overflow"])
        self.request(answer, body, status=409)

    def test_template_controls_and_inline_script(self) -> None:
        html = self.request("/")
        for control in (
            "card-anchor", ".cloze-gap", "cloze-translation", "cloze-cue", "spoken-first", "ruby-position: under", "rubyPinyin", "cloze_inline_hanzi",
            "reveal-listen", "collapse-guard", "Time for a break?", "stop-today", "continue-anyway",
            "course-select", "theme-toggle", "slow-toggle", "record-toggle", "play-self", "play-comparison",
            '"Compare"', "Record again", "What does it mean?", "Compare A and B", "Say it aloud",
            "I understood and answered", "I didn’t catch it", "I caught it but couldn’t answer",
            "One possible reply, not the only one", "Show a possible reply", "Listen, then answer out loud", "leave-scene",
            "syncBlindRatingGuard", "expected_reps", 'target.matches("button, a, summary")',
            "@media (hover: none) and (pointer: coarse) { kbd { display: none; } }",
        ):
            self.assertIn(control, html)
        for removed in ("sound-toggle", "undo-toast", "play-model", "createOscillator", "A → B", "cloze-anchor", "interval-"):
            self.assertNotIn(removed, html)
        strip = html[html.index('<div id="progress-strip"'):html.index('<main id="room"')]
        self.assertIn('id="undo-button"', strip)
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertTrue(scripts)
        if node := shutil.which("node"):
            for script in scripts:
                subprocess.run([node, "--check", "-"], input=script, text=True, check=True, timeout=5)
