"""Atomic per-course flashcard persistence, append-only revlog, and dynamic card lifecycle."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from ..files import atomic_write, exclusive_lock
from ..language_plan import default_script_policy, infer_target_lang, recommended_card_pace, resolve_course_lang
from ..models import Session, parse_utc_iso, utc_now_iso
from ..storage import DEFAULT_STATE_DIR, sanitize_slug
from .audio import parse_pinyin_syllable, split_pinyin_tokens
from .fsrs import (
    MAX_DIFFICULTY,
    MIN_DIFFICULTY,
    RATING_AGAIN,
    RATING_GOOD,
    VALID_RATINGS,
    schedule_review,
    study_day_key,
)
from .models import CARD_KINDS, CARD_STATUSES, FSRS_STATES, Card, CardDeck

MAX_RECENT_MISTAKES = 8
CLOZE_SPAN_RE = re.compile(r"\{\{c\d+::(.*?)(?:::(.*?))?\}\}", re.DOTALL)
MAX_CLOZE_UNITS = 14
MAX_GLOSS_WORDS = 12
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
_NON_LATIN_SCRIPT_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af\u0400-\u04ff\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f\u0590-\u05ff]"
)
_NUMBERED_SENSES_RE = re.compile(r"(?:^|\s)1[.)、](?!\d).*?[\s;；,，。]2[.)、](?!\d)", re.DOTALL)
_GRAMMAR_SPOILER_RE = re.compile(
    r"(?<!\w)(?:completed|(?:past|present|future)[\s-]+tense|perfekt|präteritum|preterite|imperfect|subjunctive"
    r"|negation|aspect|particle|plural|passive|dative|accusative|genitive|nominative|conjugation|infinitive)(?!\w)",
    re.IGNORECASE,
)
_CLAUSE_RE = re.compile(r"[，。！？；：、,.!?;:…]+")
# 一 keeps its first tone in dates, floors and digits, so only check it before these.
# 点 and 年 are left out: 一点 is also one o'clock, and 一年级 is first grade.
_YI_CHANGES_BEFORE = frozenset(
    "个杯些下次位块件张本瓶碗口条只家天样起定直会共切半边双份遍分辆百千万亿座支把台部套段句封顿场趟群堆生般向齐"
)
_YI_ORDINAL_AFTER = frozenset("第十百千零二三四五六七八九周期")
PairedWord = tuple[str, str, list[tuple[str, int]]]  # characters, pinyin as written, (character, tone) per syllable
_ANCHOR_MARKS = " \t\n↧⇠→⊙〰↫"
STUDY_DAY_START = time(4)  # matches the study_day_key rollover
PHRASE_KINDS = {"listen": "audio_listen", "speak": "audio_produce", "cloze": "cloze"}


def _blank_count(front: str) -> int:
    return len(CLOZE_SPAN_RE.findall(front)) + CLOZE_SPAN_RE.sub("", front).count("___")


def _has_multiple_blanks(front: str) -> bool:
    return _blank_count(front) > 1


def is_buried_on_day(buried_until: Optional[str], today_key: str) -> bool:
    """Check whether a UTC-ISO (or legacy YYYY-MM-DD) burial marker still covers today's study day."""
    if not buried_until:
        return False
    if "T" in buried_until:
        dt = parse_utc_iso(buried_until)
        if dt is not None:
            return study_day_key(dt) >= today_key
    return buried_until >= today_key


def _invalidate_undo_for(deck: CardDeck, card_id: str) -> None:
    snap = deck.last_undo
    if not snap:
        return
    affected = {snap.get("card_id")} | {sib_id for sib_id, _ in snap.get("buried_siblings", [])}
    if card_id in affected:
        deck.last_undo = None


def tone_pair_swapped(card: Card) -> bool:
    """Flip A/B across repeats so learners cannot memorize which slot holds which tone."""
    if card.kind != "tone_pair" or card.reps <= 0:
        return False
    if card.reps == 1:
        return True
    return (hashlib.sha256(f"{card.id}:{card.reps}".encode()).digest()[0] & 1) == 1


def typed_target(card: Card) -> tuple[str, str]:
    """Pinyin and sandhi that typed recall is graded against: whatever slot A currently plays."""
    audio = card.audio or {}
    if tone_pair_swapped(card):
        return str(audio.get("pinyin_b") or ""), ""
    return str(audio.get("pinyin") or ""), str(audio.get("sandhi_pinyin") or "")


def _single_cloze_span(front: str) -> Optional[re.Match[str]]:
    return CLOZE_SPAN_RE.search(front) if _blank_count(front) == 1 else None


def _is_blanked_answer(text: str, front: str, back: str) -> bool:
    """True when a visible cue equals an answer it should help recall (`back` answers a bare ___)."""
    key = unicodedata.normalize("NFC", text).strip(_ANCHOR_MARKS).casefold()
    answers = [m.group(1) for m in CLOZE_SPAN_RE.finditer(front)] or [back]
    return bool(key) and key in {unicodedata.normalize("NFC", a).strip().casefold() for a in answers}


def fill_cloze_text(front: str, back: str) -> str:
    """Return the complete cloze sentence with its blank filled in."""
    return CLOZE_SPAN_RE.sub(lambda m: m.group(1), front).replace("___", back)


def lint_cloze_atomicity(
    front: str,
    back: str,
    *,
    anchor: str = "",
    audio: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Return violations of the one-target, one-short-sentence cloze rule.

    `audio` is never length-checked: a clip may legitimately carry extra spoken context.
    """
    violations: list[str] = []
    if _has_multiple_blanks(front):
        violations.append("multiple blanks (all blanks are graded together; use one card per target)")

    senses = [s for s in re.split(r"[;；]", back) if s.strip()]
    if _NUMBERED_SENSES_RE.search(back) or len(senses) > 2:
        violations.append("--back lists multiple dictionary senses (keep only the sense used in the sentence)")
    if len(back.split()) > MAX_GLOSS_WORDS:
        violations.append(f"--back exceeds {MAX_GLOSS_WORDS} words")

    sentence = fill_cloze_text(front.replace(anchor.strip(), "") if anchor.strip() else front, back)
    cjk_count = len(_CJK_CHAR_RE.findall(sentence))
    word_count = sum(any(ch.isalnum() for ch in tok) for tok in _CJK_CHAR_RE.sub(" ", sentence).split())
    if cjk_count > MAX_CLOZE_UNITS:
        violations.append(f"sentence has {cjk_count} CJK characters (max {MAX_CLOZE_UNITS})")
    if word_count > MAX_CLOZE_UNITS:
        violations.append(f"sentence has {word_count} words (max {MAX_CLOZE_UNITS})")
    if _is_blanked_answer(anchor, front, back):
        violations.append(f"anchor '{anchor.strip()}' is an answer spoiler (it equals the blanked answer)")
    return violations


def lint_cloze_cue(front: str, hint: str = "", back: str = "", *, check_grammar: bool = True) -> list[str]:
    """Return cues that give away the answer or name the grammar rule instead of giving a lexical base."""
    cues = [m.group(2) for m in CLOZE_SPAN_RE.finditer(front or "") if m.group(2)] + [hint or ""]
    violations = [
        f"cue '{cue.strip()}' is an answer spoiler (it equals the blanked answer)"
        for cue in cues
        if _is_blanked_answer(cue, front or "", back)
    ]
    if check_grammar:
        violations += [
            f"cue '{cue.strip()}' is a grammar spoiler ('{match.group(0)}' names the grammar being tested)"
            for cue in cues
            if (match := _GRAMMAR_SPOILER_RE.search(unicodedata.normalize("NFC", cue)))
        ]
    return violations


def _enforce_cloze_cue(front: str, hint: str, back: str, *, check_grammar: bool) -> None:
    violations = lint_cloze_cue(front, hint, back, check_grammar=check_grammar)
    if violations:
        raise ValueError(
            f"Cloze cue rejected: {'; '.join(violations)}. "
            "Use a lexical cue like 'gehen' or 'Use qù (to go)', or mint with --force."
        )


def _enforce_atomic_cloze(
    front: str,
    back: str,
    *,
    anchor: str = "",
    audio: Optional[dict[str, Any]] = None,
    hint: str = "",
    enforce_cue_lint: bool = False,
) -> None:
    violations = lint_cloze_atomicity(front, back, anchor=anchor, audio=audio)
    if violations:
        raise ValueError(f"Cloze card is not atomic: {'; '.join(violations)}. Rewrite it, or mint with --force.")
    _enforce_cloze_cue(front, hint, back, check_grammar=enforce_cue_lint)


def lint_language_card_completeness(kind: str, audio: Optional[dict[str, Any]]) -> list[str]:
    """Return what a language card still needs: 'audio' and/or 'english'."""
    if kind not in PHRASE_KINDS.values():
        return []
    meta = audio or {}
    missing: list[str] = []
    if not any(str(meta.get(k) or "").strip() for k in ("text", "file")):
        missing.append("audio")
    if kind != "audio_produce" and not str(meta.get("english") or "").strip():
        missing.append("english")
    return missing


def _clauses(line: str) -> list[str]:
    return [clause for clause in _CLAUSE_RE.split(line) if clause.strip()]


def pair_words(text: str, reading: str) -> list[Optional[list[PairedWord]]]:
    """Match each pinyin word to its characters, clause by clause.

    A clause that cannot be matched one to one is None.
    """
    clauses, readings = _clauses(text), _clauses(reading)
    if len(clauses) != len(readings):
        return [None] * len(clauses)
    paired: list[Optional[list[PairedWord]]] = []
    for clause, spoken in zip(clauses, readings):
        loanwords = {word.casefold() for word in re.findall(r"[A-Za-z0-9]+", clause)}
        chars = _CJK_CHAR_RE.findall(clause)
        words, pos = [], 0
        for word in filter(None, re.split(r"[\s\-\"“”‘’()（）《》]+", spoken)):
            if word.casefold() in loanwords:
                continue
            start, units = pos, []
            for base, tone in map(parse_pinyin_syllable, split_pinyin_tokens(word)):
                units.append(("".join(chars[pos : pos + 1]), tone))
                pos += 1
                if base.endswith("r") and base != "er" and chars[pos : pos + 1] == ["儿"]:
                    pos += 1
            words.append(("".join(chars[start:pos]), word, units))
        paired.append(words if pos == len(chars) else None)
    return paired


def lint_mandarin_line(text: str, reading: str) -> list[str]:
    """Check that a spoken Mandarin line has characters to show and a reading that matches how it is said."""
    if not _CJK_CHAR_RE.search(text):
        return ["needs its Chinese characters (--text or --script), for the voice and for reading exposure"]
    if not reading.strip() or _CJK_CHAR_RE.search(reading):
        return ["needs its pinyin (--reading), so a learner who misses it can see how it sounds"]
    if re.search(r"(?<![A-Za-z0-9])[0-9]+(?![A-Za-z0-9])", text):
        return ["writes numbers as digits; write them as characters so each one lines up with its pinyin"]
    if len(_clauses(text)) != len(_clauses(reading)):
        return ["pauses in different places from its pinyin; use the same commas and stops in both"]
    paired = pair_words(text, reading)
    if None in paired:
        clause = _clauses(text)[paired.index(None)].strip()
        return [f"has pinyin that does not fit {clause}; write one syllable for each character"]
    tones = [tone for words in paired for *_, word in words for _, tone in word]
    if len(tones) > 1 and not any(tones):
        return ["has no tone marks in its pinyin"]
    problems: list[str] = []
    for words in paired:
        units = [unit for *_, word in words for unit in word]
        chars = [char for char, _ in units]
        # 礼拜一, 万一, 要不 and names like 王一 end here, so the next character does not change them. 从不 does change.
        word_ends = [
            k == len(word) - 1 and (hanzi == "要不" or word[k][0] == "一" and (k > 0 or n > 0 and pinyin[0].isupper()))
            for n, (hanzi, pinyin, word) in enumerate(words)
            for k in range(len(word))
        ]
        for i in range(len(units) - 1):
            before, after = chars[i - 1] if i else "", chars[i + 1]
            (char, tone), next_tone = units[i], units[i + 1][1]
            a_not_a = any(i >= n and chars[i - n : i] == chars[i + 1 : i + 1 + n] for n in (1, 2))
            if word_ends[i]:
                continue
            if char == "不" and next_tone in (1, 2, 3, 4) and not a_not_a:
                said = 2 if next_tone == 4 else 4
            elif char == "一" and after in _YI_CHANGES_BEFORE and before not in _YI_ORDINAL_AFTER:
                said = 2 if next_tone == 4 or after == "个" else 4 if next_tone in (1, 2, 3) else tone
            else:
                continue
            if tone not in (0, 5, said):
                marked = {("不", 2): "bú", ("不", 4): "bù", ("一", 2): "yí", ("一", 4): "yì"}[(char, said)]
                problems.append(f"is said {marked} in {char}{after}; write the reading the way it sounds")
    return problems


def _enforce_spoken_audio(deck: CardDeck, kind: str, audio: Optional[dict[str, Any]]) -> None:
    """Hold every spoken-first language card to the same check, however it was made."""
    meta = audio or {}
    if deck.script_policy == "spoken_first" and kind in PHRASE_KINDS.values() and spoken_text(meta):
        said = str(meta.get("sandhi_pinyin") or meta.get("pinyin") or "")
        enforce_spoken_line(resolve_course_lang(None, deck, meta.get("lang")), spoken_text(meta), said, where="This card")


def enforce_spoken_line(lang: str, text: str, reading: str, *, where: str = "This phrase") -> None:
    if not lang.lower().startswith("zh"):
        return
    problems = lint_mandarin_line(text, reading)
    if problems:
        raise ValueError(f"{where} {'; '.join(problems)}.")


def spoken_text(audio: Optional[dict[str, Any]]) -> str:
    """Return the target-language text a card's slot A teaches."""
    meta = audio or {}
    return str(meta.get("hanzi") or meta.get("text") or "").strip()


def _enforce_language_completeness(kind: str, audio: Optional[dict[str, Any]]) -> None:
    missing = lint_language_card_completeness(kind, audio)
    if missing:
        labels = {"audio": "model audio (--audio-text or --audio-file)", "english": "an English meaning (--english)"}
        raise ValueError(
            f"Incomplete language card: '{kind}' needs {' and '.join(labels[m] for m in missing)}. "
            "Mint with './tutor cards phrase', fill the audio_text and english fields of a split --child, or pass --force."
        )


def lint_spoken_first_front(
    *,
    kind: str,
    front: str,
    anchor: str = "",
    hint: str = "",
    contrast: Optional[dict[str, str]] = None,
) -> list[str]:
    """Check that a spoken-first course never puts unreadable non-Latin target script on card fronts."""
    violations: list[str] = []
    if _NON_LATIN_SCRIPT_RE.search(front or ""):
        violations.append("--front contains non-Latin target script")
    if _NON_LATIN_SCRIPT_RE.search(anchor or ""):
        violations.append("--anchor contains non-Latin target script")
    if _NON_LATIN_SCRIPT_RE.search(hint or ""):
        violations.append("--hint contains non-Latin target script")
    if kind == "contrast" and contrast:
        for field in ("left_label", "left_body", "right_label", "right_body"):
            if _NON_LATIN_SCRIPT_RE.search(str(contrast.get(field) or "")):
                violations.append(f"--contrast {field} contains non-Latin target script")
    return violations


def _enforce_spoken_first_front(
    deck: CardDeck,
    *,
    kind: str,
    front: str,
    anchor: str = "",
    hint: str = "",
    contrast: Optional[dict[str, str]] = None,
) -> None:
    if deck.script_policy != "spoken_first":
        return
    violations = lint_spoken_first_front(kind=kind, front=front, anchor=anchor, hint=hint, contrast=contrast)
    if violations:
        raise ValueError(
            f"Spoken-first course ('{deck.slug}') cannot put unreadable non-Latin script on card fronts "
            f"({'; '.join(violations)}). Use Pinyin/romanization or English on the front and put native script "
            f"in --hanzi / --audio-text for passive reveal on the back, or switch to literacy mode with "
            f"'./tutor plan {deck.slug} --goal <goal> --script literacy' (or mint with --force)."
        )


def _validate_card_payload(
    *,
    kind: str,
    front: str,
    contrast: Optional[dict[str, str]],
    audio: Optional[dict[str, Any]],
    allow_multi_blank: bool = False,
) -> None:
    if kind not in CARD_KINDS:
        raise ValueError(f"Invalid card kind '{kind}'. Must be one of {CARD_KINDS}.")
    if kind == "cloze" and not CLOZE_SPAN_RE.search(front) and "___" not in front:
        raise ValueError("Cloze cards must include a valid '{{c1::...}}' span or '___' blank in --front.")
    if kind == "cloze" and not allow_multi_blank and _has_multiple_blanks(front):
        raise ValueError("Cloze cards must have exactly one blank (multiple blanks are graded together); split it into separate cards.")
    if kind == "contrast" and not contrast:
        raise ValueError("Contrast cards require --left and --right contrast fields.")
    if kind in ("audio_listen", "tone_pair") and (not audio or not (audio.get("text") or audio.get("file"))):
        raise ValueError(f"'{kind}' cards require --audio-text or --audio-file.")
    if kind == "tone_pair" and not (audio and (audio.get("text_b") or audio.get("file_b"))):
        raise ValueError("tone_pair cards require both slot A (--audio-text/--audio-file) and slot B (--audio-text-b/--audio-file-b).")


def _encode_deck(deck: CardDeck) -> bytes:
    return (json.dumps(deck.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")


class CardStore:
    """Owns `state/cards/<slug>.json` and append-only `state/cards/<slug>-revlog.jsonl`.

    Storing cards under `state/cards/` keeps them completely isolated from top-level
    `state/<slug>.json` session scans (no false 'damaged session' warnings or slug collisions).
    """

    def __init__(self, state_dir: Path | str | None = None) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else DEFAULT_STATE_DIR
        self.cards_dir = self.state_dir / "cards"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def deck_path(self, slug: str) -> Path:
        return self.cards_dir / f"{sanitize_slug(slug)}.json"

    def revlog_path(self, slug: str) -> Path:
        return self.cards_dir / f"{sanitize_slug(slug)}-revlog.jsonl"

    def _backup_path(self, slug: str) -> Path:
        return self.cards_dir / ".backups" / f"{sanitize_slug(slug)}.json"

    def _lock_path(self, slug: str) -> Path:
        return self.state_dir / ".locks" / f"cards-{sanitize_slug(slug)}.lock"

    @contextmanager
    def lock(self, slug: str) -> Iterator[None]:
        with exclusive_lock(self._lock_path(slug)):
            yield

    def exists(self, slug: str) -> bool:
        return self.deck_path(slug).exists()

    def list_slugs(self) -> list[str]:
        slugs: list[str] = []
        if not self.cards_dir.exists():
            return slugs
        for path in sorted(self.cards_dir.glob("*.json")):
            if not path.is_file():
                continue
            slug = path.stem
            if slug:
                slugs.append(slug)
        return slugs

    def load(self, slug: str, *, session: Optional[Session] = None, create_if_missing: bool = False) -> CardDeck:
        clean = sanitize_slug(slug)
        path = self.deck_path(clean)
        if not path.exists():
            if create_if_missing:
                now = utc_now_iso()
                deck = CardDeck(slug=clean, created_at=now, updated_at=now)
                if session is not None and isinstance(session.language_plan, dict):
                    pace = recommended_card_pace(
                        str(session.language_plan.get("goal") or "tutor"),
                        session.language_plan.get("phase"),
                        int(session.language_plan.get("daily_minutes") or 30),
                    )
                    deck.desired_retention = float(pace["desired_retention"])
                    deck.daily_cap = int(pace["daily_cap"])
                    deck.new_cap = int(pace["new_cap"])
                    deck.daily_minutes_cap = int(pace["daily_minutes_cap"])
                    deck.default_lang = str(session.language_plan.get("target_lang") or "")
                    deck.script_policy = str(session.language_plan.get("script_policy") or "")
                _resolve_language_defaults(deck, session)
                return deck
            raise FileNotFoundError(f"No cards deck found for course '{clean}'.")
        raw = path.read_bytes()
        data = json.loads(raw)
        deck = CardDeck.from_dict(data)
        if deck.slug != clean:
            raise ValueError(f"Expected card deck '{clean}', found '{deck.slug}'.")
        for card in deck.cards:
            if card.kind not in CARD_KINDS:
                raise ValueError(f"Invalid card kind {card.kind!r} on '{card.id}'.")
            if card.status not in CARD_STATUSES:
                raise ValueError(f"Invalid card status {card.status!r} on '{card.id}'.")
            if card.fsrs_state not in FSRS_STATES:
                raise ValueError(f"Invalid FSRS state {card.fsrs_state!r} on '{card.id}'.")
            if not (MIN_DIFFICULTY <= float(card.difficulty) <= MAX_DIFFICULTY):
                raise ValueError(f"Invalid difficulty {card.difficulty!r} on '{card.id}' (must be 1..10).")
            if float(card.stability) < 0.0:
                raise ValueError(f"Invalid stability {card.stability!r} on '{card.id}' (must be >= 0).")
        deck._loaded_digest = hashlib.sha256(raw).digest()
        if session is not None:
            reconcile_subskills(deck, session)
            _resolve_language_defaults(deck, session)
        return deck

    def save(self, deck: CardDeck) -> Path:
        clean = sanitize_slug(deck.slug)
        path = self.deck_path(clean)
        with self.lock(clean):
            if path.exists():
                disk_bytes = path.read_bytes()
                disk_digest = hashlib.sha256(disk_bytes).digest()
                if deck._loaded_digest is None or deck._loaded_digest != disk_digest:
                    raise RuntimeError(
                        f"Card deck '{clean}' changed on disk since it was loaded; refusing stale overwrite."
                    )
                atomic_write(self._backup_path(clean), disk_bytes)
            deck.updated_at = utc_now_iso()
            encoded = _encode_deck(deck)
            atomic_write(path, encoded)
            deck._loaded_digest = hashlib.sha256(encoded).digest()
        return path

    def _encode_revlog_line(self, entry: dict[str, Any]) -> str:
        return (
            json.dumps(entry, ensure_ascii=False)
            .replace("\u2028", "\\u2028")
            .replace("\u2029", "\\u2029")
            + "\n"
        )

    def append_revlog(self, slug: str, entry: dict[str, Any]) -> None:
        clean = sanitize_slug(slug)
        path = self.revlog_path(clean)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = self._encode_revlog_line(entry)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()

    def commit_review(self, deck: CardDeck, entry: dict[str, Any]) -> Path:
        """Atomically persist deck + revlog together so a failed revlog write never commits a review."""
        clean = sanitize_slug(deck.slug)
        path = self.deck_path(clean)
        rpath = self.revlog_path(clean)
        with self.lock(clean):
            disk_bytes: Optional[bytes] = None
            if path.exists():
                disk_bytes = path.read_bytes()
                disk_digest = hashlib.sha256(disk_bytes).digest()
                if deck._loaded_digest is None or deck._loaded_digest != disk_digest:
                    raise RuntimeError(
                        f"Card deck '{clean}' changed on disk since it was loaded; refusing stale overwrite."
                    )
            rpath.parent.mkdir(parents=True, exist_ok=True)
            prev_size = rpath.stat().st_size if rpath.exists() else 0
            line = self._encode_revlog_line(entry)
            with rpath.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            try:
                if disk_bytes is not None:
                    atomic_write(self._backup_path(clean), disk_bytes)
                deck.updated_at = utc_now_iso()
                encoded = _encode_deck(deck)
                atomic_write(path, encoded)
                deck._loaded_digest = hashlib.sha256(encoded).digest()
            except Exception:
                try:
                    with rpath.open("r+b") as handle:
                        handle.truncate(prev_size)
                except OSError:
                    pass
                raise
        return path

    def read_revlog(self, slug: str) -> list[dict[str, Any]]:
        clean = sanitize_slug(slug)
        path = self.revlog_path(clean)
        if not path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8").split("\n"):
            line = raw.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
        return entries

    def read_effective_revlog(self, slug: str) -> list[dict[str, Any]]:
        """Return rated reviews, cancelling each undo against the latest prior review of the same card."""
        kept: list[dict[str, Any]] = []
        for entry in self.read_revlog(slug):
            if entry.get("undone"):
                for idx in range(len(kept) - 1, -1, -1):
                    if kept[idx].get("card_id") == entry.get("card_id"):
                        kept.pop(idx)
                        break
            elif entry.get("source") != "undo" and entry.get("rating") in VALID_RATINGS:
                kept.append(entry)
        return kept


def _resolve_language_defaults(deck: CardDeck, session: Optional[Session]) -> None:
    """Fill locale and script policy from known/inferred course language (never guessing zh-CN for unknown topics)."""
    if session is None or session.strategy != "language":
        return
    plan = session.language_plan or {}
    known_lang = (
        deck.default_lang
        or str(plan.get("target_lang") or "").strip()
        or (infer_target_lang(session.topic) or "")
    )
    if known_lang:
        if not deck.default_lang:
            deck.default_lang = known_lang
        if not deck.script_policy:
            deck.script_policy = str(plan.get("script_policy") or "") or default_script_policy(known_lang)
    elif not deck.script_policy and plan.get("script_policy"):
        deck.script_policy = str(plan["script_policy"])


def reconcile_subskills(deck: CardDeck, session: Session) -> list[str]:
    """Validate card subskill references against live Session without ever deleting cards."""
    valid_ids = {s.id for s in session.subskills}
    orphaned: list[str] = []
    for card in deck.cards:
        if card.subskill_id and card.subskill_id not in valid_ids:
            card.subskill_unlinked = True
            orphaned.append(card.id)
        elif card.subskill_id and card.subskill_id in valid_ids:
            card.subskill_unlinked = False
    return orphaned


DEFAULT_MINT_CAP_EARLY = 3
DEFAULT_MINT_CAP_STANDARD = 5


def count_mints_today(deck: CardDeck, *, now: Optional[datetime] = None) -> int:
    """Count distinct card mints created during the current study day (sibling pairs count as 1)."""
    now_dt = now or datetime.now(timezone.utc)
    today_key = study_day_key(now_dt)
    seen_groups: set[str] = set()
    count = 0
    for card in deck.cards:
        if card.status == "retired":
            continue
        created_dt = parse_utc_iso(card.created_at)
        if created_dt is None or study_day_key(created_dt) != today_key:
            continue
        if card.sibling_group:
            if card.sibling_group in seen_groups:
                continue
            seen_groups.add(card.sibling_group)
        count += 1
    return count


def check_mint_budget(
    deck: CardDeck,
    *,
    session: Optional[Session] = None,
    sibling_group: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Optional[str]:
    """Return MINT_BUDGET_EXHAUSTED message if today's per-sitting mint budget is full, else None."""
    now_dt = now or datetime.now(timezone.utc)
    today_key = study_day_key(now_dt)
    # Adding the second sibling of an already-minted pair today consumes 0 extra budget
    if sibling_group:
        for card in deck.cards:
            if card.sibling_group == sibling_group and card.status != "retired":
                created_dt = parse_utc_iso(card.created_at)
                if created_dt is not None and study_day_key(created_dt) == today_key:
                    return None
    cap = DEFAULT_MINT_CAP_STANDARD
    if session is not None and session.strategy == "language":
        active = session.active_subskills()
        avg_lvl = (sum(s.level for s in active) / len(active)) if active else 0.0
        cap = DEFAULT_MINT_CAP_EARLY if avg_lvl < 2.0 else DEFAULT_MINT_CAP_STANDARD
    used = count_mints_today(deck, now=now_dt)
    if used >= cap:
        return (
            f"MINT_BUDGET_EXHAUSTED: {used}/{cap} card mints already used today for '{deck.slug}' "
            "(prevents flashcard spam; pass --force only if the learner explicitly requested bulk seeding)."
        )
    return None


def next_study_day_start(now: datetime) -> datetime:
    """Return the start of the next local study day in UTC."""
    tomorrow = date.fromisoformat(study_day_key(now)) + timedelta(days=1)
    return datetime.combine(tomorrow, STUDY_DAY_START).astimezone(timezone.utc)


def add_card(
    deck: CardDeck,
    *,
    kind: str,
    front: str,
    back: str,
    subskill_id: Optional[str] = None,
    facet_id: Optional[str] = None,
    misconception_id: Optional[str] = None,
    sibling_group: Optional[str] = None,
    hint: str = "",
    explanation: str = "",
    tags: Optional[list[str]] = None,
    contrast: Optional[dict[str, str]] = None,
    audio: Optional[dict[str, Any]] = None,
    origin_wrong_answer: str = "",
    created_turn: int = 0,
    anchor: str = "",
    wave: Optional[int] = None,
    next_day: bool = False,
    enforce_atomic_cloze: bool = True,
    enforce_script_policy: bool = True,
    enforce_cue_lint: bool = False,
    enforce_language_completeness: bool = False,
    now: Optional[datetime] = None,
) -> Card:
    _validate_card_payload(
        kind=kind, front=front, contrast=contrast, audio=audio, allow_multi_blank=not enforce_atomic_cloze
    )
    if kind == "cloze" and enforce_atomic_cloze:
        _enforce_atomic_cloze(
            front, back, anchor=anchor, audio=audio, hint=hint, enforce_cue_lint=enforce_cue_lint
        )
    if enforce_script_policy:
        _enforce_spoken_first_front(deck, kind=kind, front=front, anchor=anchor, hint=hint, contrast=contrast)
        _enforce_spoken_audio(deck, kind, audio)
    if enforce_language_completeness:
        _enforce_language_completeness(kind, audio)

    now_dt = now or datetime.now(timezone.utc)
    now_iso = now_dt.replace(microsecond=0).isoformat()
    card = Card(
        id=deck.allocate_id(),
        slug=deck.slug,
        kind=kind,
        front=front.strip(),
        back=back.strip(),
        created_at=now_iso,
        updated_at=now_iso,
        subskill_id=subskill_id,
        facet_id=facet_id,
        misconception_id=misconception_id,
        sibling_group=sibling_group,
        hint=hint.strip(),
        explanation=explanation.strip(),
        tags=[t.strip() for t in (tags or []) if t.strip()],
        contrast=contrast,
        audio=audio,
        created_turn=created_turn,
        origin_wrong_answer=origin_wrong_answer.strip(),
        due_at=next_study_day_start(now_dt).isoformat() if next_day else now_iso,
        anchor=anchor.strip(),
        wave=wave,
    )
    today_key = study_day_key(now_dt)
    if sibling_group and any(
        sib.sibling_group == sibling_group
        and sib.status != "retired"
        and (reviewed_at := parse_utc_iso(sib.last_review_at)) is not None
        and study_day_key(reviewed_at) == today_key
        for sib in deck.cards
    ):
        card.buried_until = today_key
    deck.cards.append(card)
    return card


def phrase_sibling_group(audio_text: str) -> str:
    """Return one stable sibling key per spoken phrase, so later kinds of the same phrase stay siblings."""
    key = " ".join(unicodedata.normalize("NFC", audio_text).casefold().split())
    return f"phrase-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]}"


def _gap_front(sentence: str, gap: str, cue: str) -> str:
    """Blank the first whole-word match of `gap`, or its first substring match for unspaced scripts and affixes."""
    if any(mark in part for part in (sentence, gap, cue) for mark in ("{{", "}}", "::", "___")):
        raise ValueError("Pass plain text to --text, --gap, and --cue; the engine adds the cloze markup.")
    match = re.search(rf"(?<!\w){re.escape(gap)}(?!\w)", sentence) or re.search(re.escape(gap), sentence)
    if match is None:
        raise ValueError(f"--gap {gap!r} does not appear in {sentence!r}.")
    span = f"{{{{c1::{gap}::{cue}}}}}" if cue else f"{{{{c1::{gap}}}}}"
    return sentence[: match.start()] + span + sentence[match.end() :]


def mint_phrase(
    deck: CardDeck,
    *,
    text: str,
    meaning: str,
    reading: str = "",
    script: str = "",
    gap: str = "",
    cue: str = "",
    anchor: str = "",
    explanation: str = "",
    subskill_id: Optional[str] = None,
    facet_id: Optional[str] = None,
    misconception_id: Optional[str] = None,
    wave: Optional[int] = None,
    lang: str = "",
    kinds: Optional[list[str]] = None,
    tags: Optional[list[str]] = None,
    origin_wrong_answer: str = "",
    created_turn: int = 0,
    next_day: bool = False,
    enforce_limits: bool = True,
    now: Optional[datetime] = None,
) -> list[Card]:
    """Mint sibling-grouped listen/speak/cloze cards for one phrase (all or nothing).

    `enforce_limits=False` skips the content lints; the daily mint budget is the caller's job.
    """
    text, meaning, reading, script, gap, cue, anchor = (
        unicodedata.normalize("NFC", v or "").strip() for v in (text, meaning, reading, script, gap, cue, anchor)
    )
    if not text or not meaning:
        raise ValueError("A phrase needs non-empty --text and --meaning.")
    if kinds is None:
        kinds = list(PHRASE_KINDS) if gap else ["listen", "speak"]
    kinds = list(dict.fromkeys(kinds))
    if not kinds or any(k not in PHRASE_KINDS for k in kinds):
        raise ValueError(f"--kinds must be a comma-separated subset of {','.join(PHRASE_KINDS)}.")
    if "cloze" in kinds and not gap:
        raise ValueError("A cloze card needs --gap (the part of the sentence to blank).")
    if "cloze" not in kinds and (gap or cue or anchor):
        raise ValueError("--gap, --cue, and --anchor only apply when a cloze card is minted.")

    audio_text = script or text
    spoken_text = reading or text
    text_is_native = bool(_NON_LATIN_SCRIPT_RE.search(text))
    if (
        enforce_limits
        and deck.script_policy == "spoken_first"
        and _NON_LATIN_SCRIPT_RE.search(spoken_text)
        and set(kinds) & {"speak", "cloze"}
    ):
        raise ValueError(
            f"Spoken-first course ('{deck.slug}') needs a romanized --reading for speak and cloze cards "
            '(e.g. --reading "zuótiān wǒ qù le Běijīng.").'
        )
    if enforce_limits and deck.script_policy == "spoken_first":
        enforce_spoken_line(resolve_course_lang(None, deck, lang), audio_text, spoken_text)
    audio = {
        "text": audio_text,
        "lang": resolve_course_lang(None, deck, lang),
        "hanzi": script or (text if text_is_native else ""),
        "pinyin": reading or (text if script and not text_is_native else ""),
        "english": meaning,
    }
    content = {
        "listen": {"front": "Listen", "back": meaning},
        "speak": {"front": meaning, "back": spoken_text},
    }
    if "cloze" in kinds:
        content["cloze"] = {"front": _gap_front(spoken_text, gap, cue), "back": gap, "anchor": anchor}

    card_count, next_card_num = len(deck.cards), deck.next_card_num
    try:
        return [
            add_card(
                deck,
                kind=PHRASE_KINDS[k],
                **content[k],
                subskill_id=subskill_id,
                facet_id=facet_id,
                misconception_id=misconception_id,
                sibling_group=phrase_sibling_group(audio_text),
                explanation=explanation,
                tags=tags,
                audio=dict(audio),
                origin_wrong_answer=origin_wrong_answer,
                created_turn=created_turn,
                wave=wave,
                next_day=next_day,
                enforce_atomic_cloze=enforce_limits,
                enforce_script_policy=enforce_limits,
                enforce_cue_lint=enforce_limits,
                enforce_language_completeness=enforce_limits,
                now=now,
            )
            for k in kinds
        ]
    except ValueError:
        del deck.cards[card_count:]
        deck.next_card_num = next_card_num
        raise


def edit_card(
    deck: CardDeck,
    card_id: str,
    *,
    reason: str,
    front: Optional[str] = None,
    back: Optional[str] = None,
    hint: Optional[str] = None,
    explanation: Optional[str] = None,
    audio_patch: Optional[dict[str, Any]] = None,
    contrast_patch: Optional[dict[str, str]] = None,
    resolve_flag: bool = False,
    clear_leech: bool = False,
    anchor: Optional[str] = None,
    wave: Optional[int] = None,
    enforce_atomic_cloze: bool = True,
    enforce_script_policy: bool = True,
    enforce_cue_lint: bool = False,
    enforce_language_completeness: bool = False,
    now: Optional[datetime] = None,
) -> Card:
    if not reason or not reason.strip():
        raise ValueError("Editing a card requires a non-empty --reason for revision history.")
    card = deck.get_card(card_id)
    next_front = front.strip() if front is not None else card.front
    next_back = back.strip() if back is not None else card.back
    if card.kind == "cloze" and (front is not None or back is not None) and (span := _single_cloze_span(next_front)):
        # The inline span and `back` are one answer: an edit to either side carries over to the other
        if front is None:
            next_front = next_front[: span.start(1)] + next_back + next_front[span.end(1) :]
            span = _single_cloze_span(next_front)
        elif back is None:
            next_back = span.group(1).strip()
        if span is None or span.group(1).strip() != next_back:
            raise ValueError(
                f"Conflicting cloze answers: --front blanks {span.group(1).strip() if span else next_front!r} "
                f"but --back is {next_back!r}. Make them match, or pass only one of them."
            )
    next_anchor = anchor.strip() if anchor is not None else card.anchor
    next_hint = hint.strip() if hint is not None else card.hint
    next_audio = dict(card.audio or {})
    if audio_patch:
        next_audio.update({k: v for k, v in audio_patch.items() if v is not None})
    next_contrast = dict(card.contrast or {})
    if contrast_patch:
        next_contrast.update({k: v for k, v in contrast_patch.items() if v is not None})
    _validate_card_payload(
        kind=card.kind,
        front=next_front,
        contrast=next_contrast or None,
        audio=next_audio or None,
        allow_multi_blank=(front is None) or (not enforce_atomic_cloze),  # legacy multi-blank cards stay editable
    )
    if card.kind == "cloze" and enforce_atomic_cloze and (front is not None or back is not None or anchor is not None):
        _enforce_atomic_cloze(
            next_front,
            next_back,
            anchor=next_anchor,
            audio=next_audio or None,
            hint=next_hint,
            enforce_cue_lint=enforce_cue_lint,
        )
    elif card.kind == "cloze" and enforce_atomic_cloze and hint is not None:
        # Judge only the new hint, so a legacy inline cue cannot block the edit
        uncued_front = CLOZE_SPAN_RE.sub(lambda m: f"{{{{c1::{m.group(1)}}}}}", next_front)
        _enforce_cloze_cue(uncued_front, next_hint, next_back, check_grammar=enforce_cue_lint)
    if enforce_script_policy and (
        next_front != card.front
        or any(v is not None for v in (front, anchor, hint, contrast_patch))
    ):
        _enforce_spoken_first_front(
            deck,
            kind=card.kind,
            front=next_front,
            anchor=next_anchor,
            hint=next_hint,
            contrast=next_contrast or None,
        )
    if enforce_script_policy and audio_patch:
        _enforce_spoken_audio(deck, card.kind, next_audio)
    # Triage-only edits (resolve flag, clear leech, move wave) stay possible on incomplete legacy cards
    if enforce_language_completeness and (
        audio_patch or any(v is not None for v in (front, back, hint, explanation, anchor))
    ):
        _enforce_language_completeness(card.kind, next_audio)

    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    _invalidate_undo_for(deck, card.id)
    card.revisions.append(
        {
            "at": now_iso,
            "reason": reason.strip(),
            "prev_front": card.front,
            "prev_back": card.back,
            "prev_spoken": spoken_text(card.audio),
        }
    )
    card.front = next_front
    card.back = next_back
    if hint is not None:
        card.hint = hint.strip()
    if explanation is not None:
        card.explanation = explanation.strip()
    if audio_patch:
        card.audio = next_audio
    if contrast_patch:
        card.contrast = next_contrast
    if anchor is not None:
        card.anchor = anchor.strip()
    if wave is not None:
        card.wave = wave
    if resolve_flag and card.flag:
        card.flag["resolved"] = True
        card.flag["resolved_at"] = now_iso
    if clear_leech:
        card.leech = False
        card.leech_diagnosed_at = now_iso
    card.updated_at = now_iso
    return card


def split_card(
    deck: CardDeck,
    card_id: str,
    *,
    children: list[dict[str, Any]],
    reason: str,
    enforce_atomic_cloze: bool = True,
    enforce_script_policy: bool = True,
    enforce_cue_lint: bool = False,
    enforce_language_completeness: bool = False,
    now: Optional[datetime] = None,
) -> tuple[Card, list[Card]]:
    """Atomically retire an overloaded card and replace it with 2+ focused child cards."""
    if len(children) < 2:
        raise ValueError("Splitting a card requires at least 2 child specs.")
    if not reason or not reason.strip():
        raise ValueError("Splitting a card requires a non-empty --reason.")
    parent = deck.get_card(card_id)
    now_dt = now or datetime.now(timezone.utc)
    # A legacy anchor in unreadable script must not block repairing a spoken-first card
    keep_anchor = not (deck.script_policy == "spoken_first" and _NON_LATIN_SCRIPT_RE.search(parent.anchor))

    # Validate ALL children before mutating deck (atomic all-or-nothing)
    resolved_specs: list[dict[str, Any]] = []
    for spec in children:
        child_kind = spec.get("kind")
        if not child_kind:
            if spec.get("audio") and parent.kind in ("audio_listen", "audio_produce", "tone_pair"):
                child_kind = parent.kind
            elif spec.get("contrast"):
                child_kind = "contrast"
            elif parent.kind in ("basic", "cloze"):
                child_kind = parent.kind
            elif enforce_language_completeness and parent.kind in ("audio_listen", "audio_produce"):
                child_kind = parent.kind
            else:
                child_kind = "basic"
        _validate_card_payload(
            kind=child_kind,
            front=str(spec.get("front") or ""),
            contrast=spec.get("contrast"),
            audio=spec.get("audio"),
            allow_multi_blank=not enforce_atomic_cloze,
        )
        anchor = spec.get("anchor")
        if anchor is None:
            anchor = parent.anchor if keep_anchor and parent.kind == child_kind == "cloze" else ""
            if _is_blanked_answer(anchor, str(spec.get("front") or ""), str(spec.get("back") or "")):
                anchor = ""
        if child_kind == "cloze" and enforce_atomic_cloze:
            _enforce_atomic_cloze(
                str(spec["front"]),
                str(spec["back"]),
                anchor=anchor,
                audio=spec.get("audio"),
                hint=str(spec.get("hint") or ""),
                enforce_cue_lint=enforce_cue_lint,
            )
        if enforce_script_policy:
            _enforce_spoken_first_front(
                deck,
                kind=child_kind,
                front=str(spec.get("front") or ""),
                anchor=anchor,
                hint=str(spec.get("hint") or ""),
                contrast=spec.get("contrast"),
            )
        if enforce_language_completeness:
            _enforce_language_completeness(child_kind, spec.get("audio"))
        resolved_specs.append({**spec, "kind": child_kind, "anchor": anchor})

    # Retire the parent first so its own review today does not bury every replacement
    retire_card(deck, card_id, reason=f"split: {reason.strip()}", now=now_dt)
    created: list[Card] = []
    for spec in resolved_specs:
        child = add_card(
            deck,
            kind=spec["kind"],
            front=spec["front"],
            back=spec["back"],
            subskill_id=parent.subskill_id,
            facet_id=parent.facet_id,
            misconception_id=parent.misconception_id,
            sibling_group=spec.get("sibling_group") or parent.sibling_group or f"split-{parent.id}",
            hint=spec.get("hint", ""),
            explanation=spec.get("explanation", ""),
            tags=list(parent.tags),
            audio=spec.get("audio"),
            contrast=spec.get("contrast"),
            origin_wrong_answer=parent.origin_wrong_answer,
            created_turn=parent.created_turn,
            wave=parent.wave,
            anchor=spec["anchor"],
            enforce_atomic_cloze=enforce_atomic_cloze,
            enforce_script_policy=enforce_script_policy,
            now=now_dt,
        )
        created.append(child)
    parent.superseded_by = ",".join(c.id for c in created)
    return parent, created


def retire_card(
    deck: CardDeck,
    card_id: str,
    *,
    reason: str,
    superseded_by: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Card:
    if not reason or not reason.strip():
        raise ValueError("Retiring a card requires a non-empty --reason.")
    card = deck.get_card(card_id)
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    _invalidate_undo_for(deck, card.id)
    card.status = "retired"
    card.retired_at = now_iso
    card.retired_reason = reason.strip()
    card.superseded_by = superseded_by
    card.leech = False
    if card.flag:
        card.flag["resolved"] = True
    card.updated_at = now_iso
    return card


def flag_card(
    deck: CardDeck,
    card_id: str,
    *,
    note: str = "",
    now: Optional[datetime] = None,
) -> Card:
    card = deck.get_card(card_id)
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    card.flag = {
        "flagged_at": now_iso,
        "note": note.strip(),
        "resolved": False,
    }
    card.updated_at = now_iso
    return card


def review_card(
    deck: CardDeck,
    card_id: str,
    *,
    rating: int,
    source: str = "web",
    typed: str = "",
    ms: int = 0,
    audio_replays: int = 0,
    typed_mismatch: bool = False,
    now: Optional[datetime] = None,
) -> tuple[Card, dict[str, Any]]:
    """Apply an FSRS-6 review, bury same-day siblings, record undo snapshot & revlog entry."""
    if rating not in VALID_RATINGS:
        raise ValueError(f"Rating must be one of {VALID_RATINGS}, got {rating!r}.")
    card = deck.get_card(card_id)
    if card.status != "active":
        raise ValueError(f"Card '{card_id}' is '{card.status}' and cannot be reviewed.")

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    now_iso = now_dt.replace(microsecond=0).isoformat()
    today_key = study_day_key(now_dt)

    # Snapshot prior state for single-step atomic Undo
    buried_siblings: list[tuple[str, Optional[str]]] = []
    undo_snapshot = {
        "card_id": card.id,
        "card_before": card.to_dict(),
        "buried_siblings": buried_siblings,
        "created_at": now_iso,
    }

    prev_state = card.memory_state()
    outcome = schedule_review(
        prev_state,
        rating,
        now=now_dt,
        desired_retention=deck.desired_retention,
        fuzz_seed=f"{card.id}:{card.reps}",
    )

    card.fsrs_state = outcome.fsrs_state
    card.stability = outcome.stability
    card.difficulty = outcome.difficulty
    card.reps = outcome.reps
    card.lapses = outcome.lapses
    card.scheduled_days = outcome.scheduled_days
    card.last_review_at = now_iso
    card.due_at = outcome.due_at.replace(microsecond=0).isoformat()
    card.buried_until = None
    if outcome.leech_triggered:
        card.leech = True
    card.updated_at = now_iso

    # Record concrete mistakes for leech surgery (on Again, or if typed mismatch occurred!)
    if rating == RATING_AGAIN or typed_mismatch:
        card.recent_mistakes.append(
            {
                "at": now_iso,
                "typed": typed.strip(),
                "rating": rating,
                "ms": max(0, int(ms)),
                "audio_replays": max(0, int(audio_replays)),
                "source": source,
                "typed_mismatch": bool(typed_mismatch),
            }
        )
        if len(card.recent_mistakes) > MAX_RECENT_MISTAKES:
            card.recent_mistakes = card.recent_mistakes[-MAX_RECENT_MISTAKES:]

    # Bury active siblings for the rest of today's study day (stored as UTC ISO so timezone shifts stay consistent)
    if card.sibling_group:
        for sib in deck.cards:
            if sib.id != card.id and sib.status == "active" and sib.sibling_group == card.sibling_group:
                buried_siblings.append((sib.id, sib.buried_until))
                sib.buried_until = now_iso

    deck.last_undo = undo_snapshot

    revlog_entry = {
        "ts": now_iso,
        "card_id": card.id,
        "slug": deck.slug,
        "rating": rating,
        "source": source,
        "fsrs_state_before": prev_state.fsrs_state,
        "elapsed_days": outcome.elapsed_days,
        "scheduled_days": outcome.scheduled_days,
        "stability_before": prev_state.stability,
        "stability_after": outcome.stability,
        "difficulty_after": outcome.difficulty,
        "retrievability": outcome.retrievability,
        "lapses": outcome.lapses,
        "leech_triggered": outcome.leech_triggered,
        "ms": max(0, int(ms)),
        "typed": typed.strip(),
        "audio_replays": max(0, int(audio_replays)),
        "undone": False,
    }
    return card, revlog_entry


def credit_card_from_chat(
    deck: CardDeck,
    card_id: str,
    *,
    session: Optional[Session] = None,
    effective_revlog: Optional[list[dict[str, Any]]] = None,
    note: str = "",
    now: Optional[datetime] = None,
) -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Grant Good-equivalent FSRS credit when learner produces an item cold in Socratic chat.

    Enforces anti-parroting: refuses credit if the parent subskill was just explained
    within 2 turns, or if the card was already credited within the last 10 turns,
    or if the card is buried today, not yet due, or paused by the intraday failure limit.
    """
    card = deck.get_card(card_id)
    if card.status != "active":
        return False, f"Card '{card_id}' is '{card.status}', cannot credit.", None

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today_key = study_day_key(now_dt)

    turn = session.turn if session is not None else 0
    if session is not None:
        if (
            card.last_chat_credit_turn is not None
            and turn >= card.last_chat_credit_turn
            and (turn - card.last_chat_credit_turn) <= 10
        ):
            return (
                False,
                f"Anti-parroting guard: card '{card_id}' was already credited at turn {card.last_chat_credit_turn} (wait >10 turns).",
                None,
            )
        if card.subskill_id:
            try:
                sub = session.get_subskill(card.subskill_id)
                if sub.just_explained_turn is not None and turn >= sub.just_explained_turn and (turn - sub.just_explained_turn) <= 2:
                    return (
                        False,
                        f"Anti-parroting guard: subskill '{sub.id}' was explained at turn {sub.just_explained_turn}; test cold later.",
                        None,
                    )
            except KeyError:
                pass
    elif card.last_review_at:
        # Standalone deck without a session: enforce 60-second anti-spam cooldown
        last_dt = parse_utc_iso(card.last_review_at)
        if last_dt is not None and (now_dt - last_dt).total_seconds() < 60.0:
            return False, f"Anti-parroting guard: card '{card_id}' was just reviewed/credited; wait before crediting again.", None

    if is_buried_on_day(card.buried_until, today_key):
        return False, f"Card '{card_id}' is buried for today (a sibling was already reviewed); credit it another day.", None
    if card.fsrs_state in ("learning", "relearning") and effective_revlog:
        fails_today = sum(
            1
            for e in effective_revlog
            if e.get("card_id") == card.id
            and e.get("rating") == RATING_AGAIN
            and (ts := parse_utc_iso(e.get("ts"))) is not None
            and study_day_key(ts) == today_key
        )
        if fails_today >= 2:
            return False, f"Card '{card_id}' is paused for repair today after {fails_today} failed attempts.", None
    if not card.is_due(now_dt):
        return False, f"Card '{card_id}' is not due until {card.due_at}; early credit would inflate its schedule.", None

    card, revlog_entry = review_card(
        deck,
        card_id,
        rating=RATING_GOOD,
        source="chat_credit",
        typed=note,
        now=now_dt,
    )
    card.last_chat_credit_turn = turn
    return True, f"Credited '{card.id}' (Good -> next due in {card.scheduled_days:.0f}d).", revlog_entry


def undo_last_review(deck: CardDeck, *, expected_card_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    """Atomically revert the most recent review on this deck."""
    snap = deck.last_undo
    if not snap:
        return None
    card_id = snap["card_id"]
    if expected_card_id is not None and card_id != expected_card_id:
        raise ValueError("Another card was reviewed more recently; refusing to undo a different card.")
    restored = Card.from_dict(snap["card_before"])
    for idx, existing in enumerate(deck.cards):
        if existing.id == card_id:
            # Reviews never touch flags, so any difference from the snapshot was flagged afterwards
            restored.flag = existing.flag
            deck.cards[idx] = restored
            break
    for sib_id, prev_buried in snap.get("buried_siblings", []):
        try:
            sib = deck.get_card(sib_id)
            sib.buried_until = prev_buried
        except KeyError:
            pass
    deck.last_undo = None
    return {
        "ts": utc_now_iso(),
        "card_id": card_id,
        "slug": deck.slug,
        "undone": True,
        "source": "undo",
    }
