"""What reaches the tutor after reviews, and which Mandarin lines the engine refuses to teach."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from tutor_engine.advisor import next_action
from tutor_engine.cards.fsrs import RATING_AGAIN, RATING_GOOD
from tutor_engine.cards.server import serialize_front_card
from tutor_engine.cards.signals import course_card_signals
from tutor_engine.cards.store import CardStore, add_card, edit_card, lint_mandarin_line, mint_phrase, review_card
from tutor_engine.language_plan import infer_target_lang
from tutor_engine.models import Session, Subskill

NOW = datetime(2026, 12, 20, 20, tzinfo=timezone.utc)


class TestMandarinLine(unittest.TestCase):
    def test_accepts_spoken_readings(self) -> None:
        for text, reading in (
            ("我不去。", "wǒ bú qù."),
            ("我不喝茶。", "wǒ bù hē chá."),
            ("你是不是老师？", "nǐ shì bu shì lǎoshī?"),
            ("我想买一杯茶。", "wǒ xiǎng mǎi yì bēi chá."),
            ("一个人", "yí ge rén"),
            ("一月一号", "yīyuè yī hào"),
            ("十一点", "shíyī diǎn"),
            ("第一次", "dìyī cì"),
            ("星期一天气好", "xīngqīyī tiānqì hǎo"),
            ("不，去吧。", "bù, qù ba."),
            ("看一看", "kàn yi kàn"),
            ("一会儿见", "yíhuìr jiàn"),
            ("下午一点见。", "xiàwǔ yī diǎn jiàn."),
            ("我妹妹上一年级。", "wǒ mèimei shàng yī niánjí."),
            ("礼拜一下午我有课。", "lǐbàiyī xiàwǔ wǒ yǒu kè."),
            ("万一下雨怎么办？", "wànyī xiàyǔ zěnme bàn?"),
            ("要不现在走吧。", "yàobù xiànzài zǒu ba."),
            ("你认识不认识他？", "nǐ rènshi bù rènshi tā?"),
            ("王一下午来。", "Wáng Yī xiàwǔ lái."),
            ("我有5G手机。", "wǒ yǒu 5G shǒujī."),
            ("儿子不在。", "érzi bú zài."),
        ):
            self.assertEqual(lint_mandarin_line(text, reading), [], text)

    def test_rejects_readings_nobody_says(self) -> None:
        for text, reading, said in (
            ("我不去。", "wǒ bù qù.", "bú"),
            ("我想买一杯茶。", "wǒ xiǎng mǎi yī bēi chá.", "yì"),
            ("一个人", "yī gè rén", "yí"),
            ("一样", "yì yàng", "yí"),
            ("我不去那儿。", "wǒ bù qù nàr.", "bú"),
            ("这不太OK。", "zhè bù tài OK.", "bú"),
            ("不去", "Bù qù", "bú"),
            ("一共", "yīgòng", "yí"),
            ("一百块", "yī bǎi kuài", "yì"),
            ("我不去。", "wo bu qu.", "tone marks"),
            ("我喝茶。", "hǎo", "does not fit"),
            ("你好，我不去。", "nǐ hǎo wǒ bù qù.", "pauses"),
            ("他从不去。", "tā cóngbù qù.", "bú"),
            ("这不太“OK”。", "zhè bù tài \"OK\".", "bú"),
        ):
            self.assertIn(said, " ".join(lint_mandarin_line(text, reading)), text)

    def test_needs_characters_and_written_out_numbers(self) -> None:
        self.assertIn("Chinese characters", lint_mandarin_line("wǒ bú qù", "wǒ bú qù")[0])
        self.assertIn("pinyin", lint_mandarin_line("你喝茶吗？", "你喝茶吗？")[0])
        self.assertIn("digits", lint_mandarin_line("我要3个", "wǒ yào sān ge")[0])


class TestTutorView(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.store = CardStore(tmp.name)
        self.deck = self.store.load("zh", create_if_missing=True)
        self.deck.default_lang, self.deck.script_policy = "zh-CN", "spoken_first"
        self.session = Session(
            slug="zh",
            topic="Mandarin",
            created_at="",
            updated_at="",
            strategy="language",
            phase="teaching",
            turn=7,
            subskills=[Subskill(id="tones", name="Tones", short_name="Tones", level=1)],
            current_focus="tones",
        )

    def mint(self, text="我不去。", reading="wǒ bú qù.", meaning="I'm not going."):
        return mint_phrase(self.deck, text=text, reading=reading, meaning=meaning, subskill_id="tones", now=NOW)

    def review(self, card, rating, day=0):
        _, entry = review_card(self.deck, card.id, rating=rating, now=NOW + timedelta(days=day))
        self.store.commit_review(self.deck, entry)

    def signals(self, day=0):
        return course_card_signals(self.dir, self.session, now=NOW + timedelta(days=day))

    def test_phrase_refuses_citation_tones_and_missing_characters(self) -> None:
        with self.assertRaisesRegex(ValueError, "bú"):
            self.mint(reading="wǒ bù qù.")
        with self.assertRaisesRegex(ValueError, "Chinese characters"):
            self.mint(text="wǒ bú qù.", reading="")
        self.assertEqual(self.deck.cards, [])

    def test_every_way_of_making_a_card_gets_the_same_check(self) -> None:
        audio = {"text": "我不去。", "lang": "zh-CN", "pinyin": "wǒ bù qù.", "english": "x"}
        with self.assertRaisesRegex(ValueError, "bú"):
            add_card(self.deck, kind="audio_listen", front="Listen", back="x", audio=audio)
        add_card(self.deck, kind="audio_listen", front="Listen", back="x", audio={**audio, "sandhi_pinyin": "wǒ bú qù."})
        _, speak = self.mint(text="我喝茶。", reading="wǒ hē chá.", meaning="I drink tea.")
        with self.assertRaisesRegex(ValueError, "does not fit"):
            edit_card(self.deck, speak.id, reason="x", audio_patch={"pinyin": "wǒ hē"})

    def test_a_miss_stays_visible_after_the_card_recovers(self) -> None:
        self.store.save(self.deck)
        _, speak = self.mint()
        self.review(speak, RATING_AGAIN)
        self.review(speak, RATING_GOOD)
        miss = self.signals(day=1)["recent_misses"][0]
        self.assertEqual((miss["id"], miss["misses"]), (speak.id, 1))
        self.assertEqual(self.signals(day=4)["recent_misses"], [])

    def test_a_phrase_they_cannot_say_is_not_known(self) -> None:
        self.store.save(self.deck)
        listen, speak = self.mint()
        for day in (0, 3, 9):
            self.review(listen, RATING_GOOD, day)
        self.assertEqual(len(self.signals(day=10)["known_chunks"]), 1)
        self.review(speak, RATING_AGAIN, 10)
        self.review(speak, RATING_GOOD, 10)  # the same-day retry does not prove it
        self.assertEqual(self.signals(day=11)["known_chunks"], [])
        self.review(speak, RATING_GOOD, 13)
        self.assertEqual(len(self.signals(day=13)["known_chunks"]), 1)

    def test_misses_before_an_edit_are_forgotten(self) -> None:
        self.store.save(self.deck)
        _, speak = self.mint()
        self.review(speak, RATING_AGAIN)
        edit_card(self.deck, speak.id, front="I am not going.", reason="unclear", now=NOW + timedelta(hours=1))
        self.store.save(self.deck)
        self.assertEqual(self.signals(day=1)["recent_misses"], [])

    def test_other_languages_skip_the_mandarin_check(self) -> None:
        deck = self.store.load("ko", create_if_missing=True)
        deck.script_policy = "spoken_first"
        self.assertEqual(infer_target_lang("Conversational Arabic"), "ar-SA")
        self.assertTrue(mint_phrase(deck, text="안녕하세요", reading="annyeonghaseyo", meaning="hello", lang="ko-KR"))

    def test_listen_cards_are_named_for_the_tutor(self) -> None:
        self.mint()
        self.store.save(self.deck)
        self.assertEqual(self.signals()["context_seeds"][0]["front"], "Listen: 我不去。")

    def test_skill_rates_count_the_first_try_each_day(self) -> None:
        self.deck.default_lang, self.deck.script_policy = "de-DE", ""
        self.store.save(self.deck)
        for i in range(8):
            listen, speak = self.mint(text=f"Satz {i}", reading="", meaning="x")
            for card in (listen, speak):
                self.review(card, RATING_AGAIN, day=-5)  # first sight is not recall
            self.review(listen, RATING_GOOD, day=0)
            if i == 6:
                self.assertEqual(self.signals()["skill_pass_rates"], {})
            self.review(speak, RATING_AGAIN if i < 6 else RATING_GOOD, day=1)
            self.review(speak, RATING_GOOD, day=1)
        self.assertEqual(self.signals(day=1)["skill_pass_rates"], {"listen": 1.0, "speak": 0.25})

    def test_clips_count_before_the_first_card_exists(self) -> None:
        self.deck.last_speak_turn = 7
        self.store.save(self.deck)
        self.assertFalse(next_action(self.session, state_dir=self.dir).get("listen_due"))

    def test_listen_cards_ask_for_meaning_without_a_pinyin_box(self) -> None:
        listen, _ = self.mint()
        front = serialize_front_card(listen, course_topic="", subskill_name="", now_dt=NOW, is_language=True)
        self.assertFalse(front["front"]["audio"]["allow_typed"])


if __name__ == "__main__":
    unittest.main()
