"""Conversations must be unheard, built from met words, blind before reveal, and reported to the tutor."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tutor_engine.cards.fsrs import RATING_GOOD
from tutor_engine.cards.scenes import _tokens, _unmet_words, add_scene, answer_scene_turn, scene_signals, waiting_scene
from tutor_engine.cards.server import ReviewerApp
from tutor_engine.cards.store import CardStore, mint_phrase, review_card
from tutor_engine.cli import main

NOW = datetime(2026, 12, 20, 20, tzinfo=timezone.utc)


def line(text: str, reading: str, meaning: str) -> dict[str, str]:
    return {"text": text, "reading": reading, "meaning": meaning}


TEA = [
    {"them": line("你想喝茶吗？", "nǐ xiǎng hē chá ma?", "Do you want tea?"), "reply": line("我想喝茶。", "wǒ xiǎng hē chá.", "I want tea.")},
    {"them": line("你买一杯吗？", "nǐ mǎi yì bēi ma?", "Buying one cup?"), "reply": line("我买一杯。", "wǒ mǎi yì bēi.", "I'll buy one.")},
]


class TestScenes(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.store = CardStore(tmp.name)
        self.deck = self.store.load("zh", create_if_missing=True)
        self.deck.default_lang, self.deck.script_policy = "zh-CN", "spoken_first"
        for text, reading, meaning in (
            ("我想买一杯茶。", "wǒ xiǎng mǎi yì bēi chá.", "I want to buy a cup of tea."),
            ("我不喝。", "wǒ bù hē.", "I don't drink it."),
        ):
            cards = mint_phrase(self.deck, text=text, reading=reading, meaning=meaning, now=NOW)
            review_card(self.deck, cards[0].id, rating=RATING_GOOD, now=NOW)
        self.store.save(self.deck)

    def add(self, turns=TEA, **kw):
        return add_scene(self.deck, situation="At a tea shop", turns=turns, now=NOW, **kw)

    def test_accepts_unheard_lines_made_of_met_words(self) -> None:
        self.assertEqual(self.add()["new_words"], ["你", "吗"])

    def test_rejects_a_line_the_learner_has_heard(self) -> None:
        heard = [{"them": line("我想买一杯茶", "wǒ xiǎng mǎi yì bēi chá", "x"), "reply": TEA[0]["reply"]}, TEA[1]]
        with self.assertRaisesRegex(ValueError, "already heard"):
            self.add(heard)
        self.add()
        with self.assertRaisesRegex(ValueError, "still waiting"):
            self.add()
        for turn in (0, 1):
            answer_scene_turn(self.deck, "s-001", turn, "ok", now=NOW)
        with self.assertRaisesRegex(ValueError, "already heard"):
            self.add()

    def test_rejects_unmet_words_until_they_are_taught(self) -> None:
        hot = [TEA[0], {"them": line("热的还是冰的？", "rè de háishi bīng de?", "Hot or iced?"), "reply": line("热的。", "rè de.", "Hot.")}]
        with self.assertRaisesRegex(ValueError, "热 的 还是 冰"):
            self.add(hot)
        self.assertEqual(self.deck.scenes, [])
        self.assertEqual(self.add(hot, taught="热的 还是 冰的")["new_words"], ["你", "吗"])

    def test_unreviewed_cards_do_not_count_as_met(self) -> None:
        mint_phrase(self.deck, text="热的还是冰的", reading="rè de háishi bīng de", meaning="hot or iced", now=NOW)
        with self.assertRaisesRegex(ValueError, "unmet"):
            self.add([TEA[0], {"them": line("是热的还是冰的？", "shì rè de háishi bīng de?", "Hot or iced?"), "reply": TEA[1]["reply"]}])

    def test_spoken_first_needs_a_romanized_reading(self) -> None:
        with self.assertRaisesRegex(ValueError, "romanized reading"):
            self.add([TEA[0], {"them": line("你买一杯吗？", "", "Buying one?"), "reply": TEA[1]["reply"]}])

    def test_spaced_languages_count_words(self) -> None:
        deck = self.store.load("de", create_if_missing=True)
        deck.default_lang = "de-DE"
        for text in ("Ich möchte einen Kaffee.", "Das ist gut."):
            review_card(deck, mint_phrase(deck, text=text, meaning="x", now=NOW)[0].id, rating=RATING_GOOD, now=NOW)
        turns = [
            {"them": line("Ist das Kaffee?", "", "Is that coffee?"), "reply": line("Das ist Kaffee.", "", "That is coffee.")},
            {"them": line("Möchte ich das?", "", "Do I want that?"), "reply": line("Gut!", "", "Good!")},
        ]
        self.assertEqual(add_scene(deck, situation="Cafe", turns=turns, now=NOW)["new_words"], [])

    def test_signals_report_which_skill_failed(self) -> None:
        self.assertFalse(scene_signals(self.deck, known_count=4, now=NOW)["due"])
        self.assertTrue(scene_signals(self.deck, known_count=5, now=NOW)["due"])
        self.add()
        self.assertFalse(scene_signals(self.deck, known_count=5, now=NOW)["due"])
        answer_scene_turn(self.deck, "s-001", 0, "not_caught", now=NOW)
        with self.assertRaises(RuntimeError):
            answer_scene_turn(self.deck, "s-001", 0, "ok", now=NOW)
        answer_scene_turn(self.deck, "s-001", 1, "no_answer", now=NOW)
        sig = scene_signals(self.deck, known_count=5, now=NOW)
        self.assertEqual((sig["last"]["not_caught"], sig["last"]["no_answer"]), (["你想喝茶吗？"], ["你买一杯吗？"]))
        self.assertFalse(sig["due"])
        self.assertTrue(scene_signals(self.deck, known_count=5, now=NOW + timedelta(days=1))["due"])

    def test_silent_audio_is_never_counted_against_the_learner(self) -> None:
        self.add()
        answer_scene_turn(self.deck, "s-001", 0, "no_sound", now=NOW)
        answer_scene_turn(self.deck, "s-001", 1, "ok", now=NOW)
        last = scene_signals(self.deck, known_count=5, now=NOW)["last"]
        self.assertEqual((last["ok"], last["total"], last["not_caught"]), (1, 1, []))

    def test_a_conversation_nobody_heard_can_be_queued_again(self) -> None:
        self.add()
        for turn in (0, 1):
            answer_scene_turn(self.deck, "s-001", turn, "no_sound", now=NOW)
        sig = scene_signals(self.deck, known_count=5, now=NOW)
        self.assertEqual((sig["last"], sig["due"]), (None, True))
        self.assertEqual(self.add()["new_words"], ["你", "吗"])

    def test_knowing_the_characters_is_not_knowing_the_word(self) -> None:
        for text, reading in (("马", "mǎ"), ("上", "shàng"), ("东", "dōng"), ("西", "xī"), ("小", "xiǎo"), ("心", "xīn"), ("你去吗", "nǐ qù ma")):
            card = mint_phrase(self.deck, text=text, reading=reading, meaning="x", kinds=["listen"], enforce_limits=False, now=NOW)[0]
            review_card(self.deck, card.id, rating=RATING_GOOD, now=NOW)
        turns = [
            {"them": line("你马上去吗？", "nǐ mǎshàng qù ma?", "Going now?"), "reply": line("小心！", "xiǎoxīn!", "Careful!")},
            {"them": line("买东西吗？", "mǎi dōngxi ma?", "Shopping?"), "reply": line("不买。", "bù mǎi.", "No.")},
        ]
        with self.assertRaisesRegex(ValueError, "马上 小心 东西"):
            self.add(turns)
        for text, reading in (("他骑马上班。", "tā qímǎ shàngbān."), ("我不去。", "wǒ bú qù.")):
            card = mint_phrase(self.deck, text=text, reading=reading, meaning="x", now=NOW)[0]
            review_card(self.deck, card.id, rating=RATING_GOOD, now=NOW)
        words = [line("马上不去。", "mǎshàng búqù.", "x")]
        self.assertEqual(_unmet_words(self.deck, words, "zh-CN", ""), ["马上"])
        self.assertEqual(_unmet_words(self.deck, words, "zh-CN", "马上"), [])

    def test_vowel_signs_stay_with_their_word(self) -> None:
        self.assertEqual(_tokens("मैं हिन्दी सीखता हूँ", "hi-IN"), ["मैं", "हिन्दी", "सीखता", "हूँ"])
        self.assertEqual(_tokens("ที่นี่", "th-TH"), ["ที่", "นี่"])

    def test_a_reply_they_saw_is_not_unheard(self) -> None:
        self.add()
        for turn in (0, 1):
            answer_scene_turn(self.deck, "s-001", turn, "ok", now=NOW)
        with self.assertRaisesRegex(ValueError, "already heard"):
            self.add([{"them": TEA[1]["reply"], "reply": TEA[0]["reply"]}, TEA[1]])

    def test_stopping_partway_still_tells_the_tutor(self) -> None:
        self.add()
        answer_scene_turn(self.deck, "s-001", 0, "not_caught", now=NOW)
        sig = scene_signals(self.deck, known_count=5, now=NOW)
        self.assertEqual((sig["last"]["not_caught"], sig["last"]["total"], sig["last"]["stopped_early"]), (["你想喝茶吗？"], 1, True))
        self.assertFalse(sig["due"])

    def test_a_card_falling_due_does_not_cut_into_a_conversation(self) -> None:
        self.add()
        self.store.save(self.deck)
        app = ReviewerApp(self.dir, default_course="zh")
        self.addCleanup(app.close)
        with patch("tutor_engine.cards.server.datetime") as clock:
            clock.now.return_value = NOW
            app.answer_scene("zh", "s-001", turn=0, result="ok")
            clock.now.return_value = NOW + timedelta(days=1)
            state = app.get_state()
            self.assertEqual((state["current"], state["scene"]["turn"]), (None, 1))
            self.assertIsNotNone(app.answer_scene("zh", "s-001", turn=1, result="ok")["current"])

    def test_loanwords_count_once(self) -> None:
        self.assertEqual(_tokens("这里有Wi-Fi吗？OK", "zh-CN"), ["这", "里", "有", "wi-fi", "吗", "ok"])

    def test_replacing_a_started_conversation_keeps_its_answers(self) -> None:
        self.add()
        answer_scene_turn(self.deck, "s-001", 0, "not_caught", now=NOW)
        fresh = [{"them": line("你喝不喝茶？", "nǐ hē bu hē chá?", "Tea or not?"), "reply": line("喝。", "hē.", "Yes.")}, TEA[1]]
        self.add(fresh, replace=True)
        self.assertEqual([(s["id"], s["results"], len(s["turns"])) for s in self.deck.scenes], [("s-001", ["not_caught"], 1), ("s-002", [], 2)])
        self.assertEqual(scene_signals(self.deck, known_count=5, now=NOW)["last"]["not_caught"], ["你想喝茶吗？"])

    def test_undo_reopens_the_last_turn_and_never_a_card(self) -> None:
        self.add()
        self.store.save(self.deck)
        app = ReviewerApp(self.dir, default_course="zh")
        self.addCleanup(app.close)
        app._last_undo_slug, app._last_undo_card_id = "zh", self.deck.cards[0].id
        reps = [c.reps for c in self.deck.cards]
        with patch("tutor_engine.cards.server.datetime") as clock:
            clock.now.return_value = NOW
            app.answer_scene("zh", "s-001", turn=0, result="ok")
            app.answer_scene("zh", "s-001", turn=1, result="not_caught")
            state = app.undo()
            self.assertEqual((state["scene"]["turn"], state["queue"]["can_undo"]), (1, False))
            with self.assertRaisesRegex(ValueError, "Nothing to undo"):
                app.undo()
            app.answer_scene("zh", "s-001", turn=1, result="ok")
            deck = self.store.load("zh")
            add_scene(deck, situation="Again", turns=[
                {"them": line("你喝不喝茶？", "nǐ hē bu hē chá?", "Tea or not?"), "reply": line("喝。", "hē.", "Yes.")},
                {"them": line("你不买吗？", "nǐ bù mǎi ma?", "Not buying?"), "reply": line("不买。", "bù mǎi.", "No.")},
            ], now=NOW)
            self.store.save(deck)
            with self.assertRaisesRegex(ValueError, "Nothing to undo"):
                app.undo()
        self.assertEqual(waiting_scene(self.store.load("zh"))["id"], "s-002")
        self.assertEqual([c.reps for c in self.store.load("zh").cards], reps)

    def test_reviewer_plays_it_after_cards_without_leaking_the_line(self) -> None:
        self.add()
        self.store.save(self.deck)
        app = ReviewerApp(self.dir, default_course="zh")
        self.addCleanup(app.close)
        with patch("tutor_engine.cards.server.datetime") as clock:
            clock.now.return_value = NOW + timedelta(days=1)
            state = app.get_state()
            self.assertIsNotNone(state["current"])
            self.assertIsNone(state["scene"])
            clock.now.return_value = NOW  # today's siblings are buried, so no card is left
            scene = app.get_state()["scene"]
            self.assertEqual((scene["turn"], scene["total"], scene["situation"]), (0, 2, "At a tea shop"))
            wire = json.dumps(scene, ensure_ascii=False)
            for secret in ("你想喝茶吗", "nǐ xiǎng", "Do you want tea", "I want tea"):
                self.assertNotIn(secret, wire)
            self.assertEqual(app.reveal_scene("zh", "s-001", turn=0)["them"]["hanzi"], "你想喝茶吗？")
            with self.assertRaises(RuntimeError):
                app.reveal_scene("zh", "s-001", turn=1)
            self.assertEqual(app.answer_scene("zh", "s-001", turn=0, result="ok")["scene"]["turn"], 1)
            done = app.answer_scene("zh", "s-001", turn=1, result="no_answer")
        self.assertIsNone(done["scene"])
        self.assertEqual(done["scene_done"], {"hard": True, "heard": True})
        self.assertIsNone(waiting_scene(self.store.load("zh")))

    def test_answers_leave_cards_and_schedules_alone(self) -> None:
        self.add()
        before = [c.to_dict() for c in self.deck.cards]
        answer_scene_turn(self.deck, "s-001", 0, "not_caught", now=NOW)
        self.assertEqual(before, [c.to_dict() for c in self.deck.cards])

    def test_cli_round_trip_reaches_the_tutor(self) -> None:
        def run(*args: str) -> tuple[int, str]:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                code = main(["--state-dir", self.dir, *args])
            return code, out.getvalue()

        code, out = run("init", "zh", "--topic", "Mandarin", "--mode", "exact", "--strategy", "language", "--subskill", "a:Alpha:x")
        self.assertEqual(code, 0, out)
        code, out = run("place", "zh", "a=1")
        self.assertEqual(code, 0, out)
        path = Path(self.dir) / "scene.json"
        path.write_text(json.dumps({"situation": "At a tea shop", "turns": TEA}, ensure_ascii=False), encoding="utf-8")
        code, out = run("cards", "scene", "zh", "--file", str(path))
        self.assertEqual(code, 0, out)
        deck = self.store.load("zh")
        answer_scene_turn(deck, "s-001", 0, "not_caught")
        answer_scene_turn(deck, "s-001", 1, "ok")
        self.store.save(deck)
        self.assertIn("heard but not understood: 你想喝茶吗？", run("next", "zh")[1])


if __name__ == "__main__":
    unittest.main()
