"""Zero-dependency local HTTP server for The Listening Room flashcard & audio reviewer."""

from __future__ import annotations

import json
import re
import socket
import threading
import unicodedata
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

from ..models import parse_utc_iso
from ..storage import SessionStore, sanitize_slug
from .audio import (
    DEFAULT_ELEVENLABS_MODEL,
    DEFAULT_QWEN_MODEL,
    QwenTTSWorker,
    _detect_qwen_python,
    active_tts_backend,
    audio_cache_path,
    diff_pinyin,
    load_tts_config,
    pick_voices,
    synthesize_wav,
    tts_status,
)
from .fsrs import RATING_LABELS, study_day_key
from .models import Card
from .queue import build_daily_queue, intraday_stuck_cards, is_card_eligible_now
from .scenes import answer_scene_turn, get_scene_turn, undo_scene_turn, waiting_scene
from .store import (
    CLOZE_SPAN_RE,
    CardStore,
    flag_card,
    review_card,
    tone_pair_swapped,
    typed_target,
    undo_last_review,
)

TEMPLATE_PATH = Path(__file__).resolve().parent / "reviewer_template.html"
_TRUE_VALUES = ("1", "true", "yes")
_CLOZE_BLANK_RE = re.compile(CLOZE_SPAN_RE.pattern + r"|___", CLOZE_SPAN_RE.flags)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_HAN_RE = re.compile(r"[\u3005\u3007\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_WORD_RE = re.compile(r"[^\W_]+")
_TONE_MARKS = "\u0300\u0301\u0304\u030c"
# Keep in step with pinyinSyllableRe in reviewer_template.html.
_PINYIN_SYLLABLE_RE = re.compile(
    r"(?:zh|ch|sh|[bpmfdtnlgkhjqxrzcsyw])?"
    r"(?:iao|iou|uai|uei|io(?=ng)|ia|ie|iu|ua|ue|ui|uo|üe|ai|ei|ao|ou|er|[aeiouü])"
    r"(?:ng(?![aeiouü])|n(?![aeiouü]))?(?:r(?![aeiouü]))?",
    re.IGNORECASE,
)


def _parse_cloze_segments(front: str, *, back: Optional[str] = None) -> tuple[list[dict[str, str]], str]:
    """Keep cues outside the sentence. Only a reveal supplies the back, which also fills legacy ___ gaps."""
    segments: list[dict[str, str]] = []
    cues = []
    pos = 0
    for match in _CLOZE_BLANK_RE.finditer(front):
        if match.start() > pos:
            segments.append({"type": "text", "value": front[pos : match.start()]})
        answer, hint = match.groups()
        if back is None:
            segments.append({"type": "blank"})
            cue = (hint or "").strip()
            if cue:
                cues.append(cue)
        else:
            segments.append({"type": "fill", "value": back if answer is None else answer})
        pos = match.end()
    if not segments:
        # Never expose raw text from a malformed cloze.
        segments.append({"type": "blank"} if back is None else {"type": "text", "value": back})
    elif pos < len(front):
        segments.append({"type": "text", "value": front[pos:]})
    return segments, " · ".join(cues)


def _strip_tones(text: str) -> str:
    plain = "".join(ch for ch in unicodedata.normalize("NFD", text) if ch not in _TONE_MARKS)
    return unicodedata.normalize("NFC", plain)


def _split_pinyin_syllables(text: str) -> list[str]:
    """Mirror splitPinyinWord in reviewer_template.html; a word that is not pinyin comes back whole."""
    syllables: list[str] = []
    for word in _WORD_RE.findall(unicodedata.normalize("NFC", text)):
        plain = _strip_tones(word)
        parts: list[str] = []
        pos = 0
        while len(plain) == len(word) and pos < len(plain):
            match = _PINYIN_SYLLABLE_RE.match(plain, pos)
            if match is None:
                break
            end = match.end()
            while end - pos > 1 and sum(ch in _TONE_MARKS for ch in unicodedata.normalize("NFD", word[pos:end])) > 1:
                end -= 1
            parts.append(word[pos:end])
            pos = end
        syllables.extend(parts if pos == len(word) else [word])
    return syllables


def _attach_cloze_hanzi(segments: list[dict[str, str]], *, full_front: str, back: str, hanzi: str) -> bool:
    """Give each visible pinyin segment its own characters, or change nothing unless every one aligns.

    SECURITY: blanks consume their characters here but never carry them.
    """
    chars = [ch for ch in unicodedata.normalize("NFC", hanzi) if ch.isalnum()]
    filled, _ = _parse_cloze_segments(full_front, back=back)
    if not chars or len(filled) != len(segments) or not all(_HAN_RE.match(ch) for ch in chars):
        return False
    slices = []
    pos = 0
    for seg in filled:
        start = pos
        for syllable in _split_pinyin_syllables(seg["value"]):
            plain = _strip_tones(syllable).lower()
            if not _PINYIN_SYLLABLE_RE.fullmatch(plain):
                return False
            erhua = plain != "er" and plain.endswith("r") and chars[pos + 1 : pos + 2] in (["儿"], ["兒"])
            pos += 2 if erhua else 1
        slices.append("".join(chars[start:pos]))
    if pos != len(chars):
        return False
    for seg, sliced in zip(segments, slices):
        if seg["type"] != "blank":
            seg["hanzi"] = sliced
    return True


def _is_pinyin_cloze(card: Card, lang: str) -> bool:
    return card.kind == "cloze" and lang.lower().startswith("zh") and not _CJK_RE.search(card.front)


def _clean_anchor(raw: str) -> str:
    return re.sub(r"^[\s↧⇠→⊙〰↫]+|[\s↧⇠→⊙〰↫]+$", "", raw)


def _sentence_key(text: str) -> str:
    norm = unicodedata.normalize("NFC", text)
    return "".join(ch for ch in norm if not ch.isspace() and not unicodedata.category(ch).startswith("P"))


def _revised_label(card: Card, now_dt: datetime) -> str:
    if not card.revisions:
        return ""
    last_at = parse_utc_iso(card.revisions[-1].get("at"))
    if last_at is None:
        return "Revised"
    delta_days = max(0.0, (now_dt - last_at).total_seconds() / 86400.0)
    if delta_days < 1.0:
        return "Revised today"
    if delta_days < 2.0:
        return "Revised yesterday"
    return f"Revised {int(delta_days)}d ago"


def _voice_index_for_card(card: Card) -> int:
    """Rotate voices deterministically across reps so learners never overfit one speaker."""
    return (sum(ord(ch) for ch in card.id) + card.reps) % 6


def serialize_front_card(
    card: Card,
    *,
    course_topic: str,
    subskill_name: str,
    now_dt: datetime,
    is_language: bool = False,
) -> dict[str, Any]:
    """Serialize strictly unrevealed front payload.

    SECURITY / BLIND INVARIANT:
    For `audio_listen` and `tone_pair`, ZERO answer text, hanzi, pinyin, english,
    spoiler filenames, or spoiler lineage are included here. Language courses also
    withhold authored blind prompts, `basic` audio, and the subskill context.
    """
    blind = card.is_blind_audio()
    audio_meta = card.audio or {}
    has_audio = bool(audio_meta.get("text") or audio_meta.get("file"))
    has_audio_b = bool(audio_meta.get("text_b") or audio_meta.get("file_b"))
    lang = str(audio_meta.get("lang") or "")
    audio_lang = lang or "zh-CN"
    v_idx = _voice_index_for_card(card)

    audio_front: Optional[dict[str, Any]] = None
    is_mandarin = audio_lang.lower().startswith("zh")
    input_mode = "pinyin" if (is_mandarin and (is_language or not audio_meta.get("file"))) else "text"
    front_audio_kinds = ("contrast",) if is_language else ("basic", "contrast")
    if blind or (has_audio and card.kind in front_audio_kinds):
        slots = ["a", "b"] if (card.kind == "tone_pair" and has_audio_b) else (["a"] if has_audio else [])
        audio_front = {
            "available": has_audio,
            "slots": slots,
            "autoplay": blind,
            "allow_typed": card.kind == "tone_pair" and (is_language or is_mandarin),
            "input_mode": input_mode,
            "lang": audio_lang,
            "url_a": f"/api/audio/{card.slug}/{card.id}?slot=a&v={v_idx}" if "a" in slots else None,
            "url_b": f"/api/audio/{card.slug}/{card.id}?slot=b&v={v_idx}" if "b" in slots else None,
        }
    elif card.kind == "audio_produce":
        # Cold production cards MUST NOT expose target audio before reveal; the learner speaks instead.
        audio_front = {
            "available": False,
            "slots": [],
            "autoplay": False,
            "allow_typed": False,
            "input_mode": input_mode,
            "lang": audio_lang,
            "url_a": None,
            "url_b": None,
        }

    contrast_front = None
    if card.kind == "contrast" and card.contrast:
        contrast_front = {
            "left_label": card.contrast.get("left_label", "A"),
            "left_body": card.contrast.get("left_body", ""),
            "right_label": card.contrast.get("right_label", "B"),
            "right_body": card.contrast.get("right_body", ""),
        }

    prompt_text = card.front
    anchor = "" if blind else _clean_anchor(card.anchor)
    cloze_segments = None
    cloze_cue = ""
    anchor_inline = False
    translation = str(audio_meta.get("english") or "").strip() if card.kind == "cloze" else ""
    if card.kind == "cloze":
        # Never leak raw {{c1::answer}} spans in front.prompt; cloze_segments owns the masked view.
        prompt_text = ""
        cloze_segments, cloze_cue = _parse_cloze_segments(card.front)
        anchor_inline = bool(anchor) and any(
            seg["type"] == "text" and anchor in seg["value"] for seg in cloze_segments
        )
    elif blind and is_language:
        prompt_text = ""
    elif blind and not prompt_text:
        prompt_text = "Listen carefully" if card.kind == "audio_listen" else "Compare audio A and B"
    hint_clean = card.hint.strip().casefold()
    dup_hint = hint_clean and hint_clean in {cloze_cue.strip().casefold(), translation.casefold()}
    hint = "" if blind or dup_hint else card.hint
    if _is_pinyin_cloze(card, lang):
        front_lang = "zh-Latn"
        hanzi = str(audio_meta.get("hanzi") or "")
        _attach_cloze_hanzi(cloze_segments or [], full_front=card.front, back=card.back, hanzi=hanzi)
    else:
        front_lang = lang or ("zh" if _CJK_RE.search(card.front) else "")

    return {
        "id": card.id,
        "slug": card.slug,
        "course_topic": course_topic,
        "kind": card.kind,
        "subskill_id": card.subskill_id if not blind else None,
        "subskill_name": subskill_name if not blind else "",
        "fsrs_state": card.fsrs_state,
        "reps": card.reps,
        "lapses": card.lapses,
        "leech": card.leech,
        "flagged": card.is_flagged(),
        "flag_note": "" if blind else ((card.flag or {}).get("note", "") if card.is_flagged() else ""),
        "has_revisions": False if blind else bool(card.revisions),
        "revised_label": "" if blind else _revised_label(card, now_dt),
        "tags": [] if blind else list(card.tags),
        "front": {
            "prompt": prompt_text,
            "lang": front_lang,
            "anchor": anchor,
            "anchor_inline": anchor_inline,
            "translation": translation,
            "hint": hint,
            "cloze_segments": cloze_segments,
            "cloze_cue": cloze_cue,
            "contrast": contrast_front,
            "audio": audio_front,
            "can_record": card.kind in ("audio_produce", "cloze") and has_audio,
            "allow_context_before_reveal": not (blind or is_language),
        },
    }


def serialize_reveal_payload(
    card: Card,
    *,
    course_topic: str,
    subskill_name: str,
    typed: str = "",
    script_policy: str = "",
    now_dt: Optional[datetime] = None,
) -> dict[str, Any]:
    """Serialize full back payload, tone diff, lineage, and exact predicted FSRS intervals."""
    now_dt = now_dt or datetime.now(timezone.utc)
    audio_meta = card.audio or {}
    lang = str(audio_meta.get("lang") or "")
    hanzi = str(audio_meta.get("hanzi") or "")
    pinyin = str(audio_meta.get("pinyin") or "")
    sandhi_pinyin = str(audio_meta.get("sandhi_pinyin") or "")

    cloze_filled = None
    cloze_matches_hanzi = False
    cloze_matches_pinyin = False
    cloze_inline_hanzi = False
    if card.kind == "cloze":
        cloze_filled, _ = _parse_cloze_segments(card.front, back=card.back)
        sentence = "".join(seg["value"] for seg in cloze_filled)
        cloze_matches_hanzi = bool(hanzi) and _sentence_key(hanzi) == _sentence_key(sentence)
        cloze_matches_pinyin = bool(pinyin) and _sentence_key(pinyin).casefold() == _sentence_key(sentence).casefold()
        cloze_inline_hanzi = _is_pinyin_cloze(card, lang) and _attach_cloze_hanzi(
            cloze_filled, full_front=card.front, back=card.back, hanzi=hanzi
        )

    typed_diff = None
    target, target_sandhi = typed_target(card)
    if typed.strip() and target and (lang.lower().startswith("zh") or not lang):
        typed_diff = diff_pinyin(target, typed, sandhi_pinyin=target_sandhi or None)

    contrast_reveal = None
    if card.kind == "contrast" and card.contrast:
        contrast_reveal = {
            "left_label": card.contrast.get("left_label", "A"),
            "left_note": card.contrast.get("left_note", ""),
            "right_label": card.contrast.get("right_label", "B"),
            "right_note": card.contrast.get("right_note", ""),
        }

    tone_pair_reveal = None
    if card.kind == "tone_pair":
        tone_pair_reveal = {
            "a": {
                "hanzi": audio_meta.get("hanzi_a") or audio_meta.get("hanzi") or audio_meta.get("text") or "",
                "pinyin": audio_meta.get("pinyin_a") or pinyin,
                "english": audio_meta.get("english_a") or audio_meta.get("english") or "",
            },
            "b": {
                "hanzi": audio_meta.get("hanzi_b") or audio_meta.get("text_b") or "",
                "pinyin": audio_meta.get("pinyin_b") or "",
                "english": audio_meta.get("english_b") or "",
            },
        }
        if tone_pair_swapped(card):
            tone_pair_reveal = {"a": tone_pair_reveal["b"], "b": tone_pair_reveal["a"]}

    v_idx = _voice_index_for_card(card)
    has_audio_a = bool(audio_meta.get("text") or audio_meta.get("file"))
    has_audio_b = bool(audio_meta.get("text_b") or audio_meta.get("file_b"))

    return {
        "back": {
            "answer": card.back,
            "anchor": _clean_anchor(card.anchor),
            "hanzi": hanzi,
            "pinyin": pinyin,
            "sandhi_pinyin": sandhi_pinyin,
            "english": str(audio_meta.get("english") or ""),
            "literal": str(audio_meta.get("literal") or ""),
            "explanation": card.explanation,
            "hint": card.hint,
            "cloze_filled": cloze_filled,
            "cloze_matches_hanzi": cloze_matches_hanzi,
            "cloze_matches_pinyin": cloze_matches_pinyin,
            "cloze_inline_hanzi": cloze_inline_hanzi,
            "script_policy": script_policy,
            "contrast_reveal": contrast_reveal,
            "tone_pair": tone_pair_reveal,
            "typed": typed.strip(),
            "typed_diff": typed_diff,
            "flag_note": (card.flag or {}).get("note", "") if card.is_flagged() else "",
            "audio_url_a": f"/api/audio/{card.slug}/{card.id}?slot=a&v={v_idx}" if has_audio_a else None,
            "audio_url_b": f"/api/audio/{card.slug}/{card.id}?slot=b&v={v_idx}" if has_audio_b else None,
            "lineage": {
                "course": course_topic,
                "subskill": subskill_name or (card.subskill_id or "Unlinked"),
                "subskill_unlinked": card.subskill_unlinked,
                "facet": card.facet_id,
                "misconception": card.misconception_id,
                "origin_wrong": card.origin_wrong_answer,
                "revised_label": _revised_label(card, now_dt),
                "revisions": card.revisions[-3:],
            },
        },
        "can_record": card.kind in ("audio_listen", "audio_produce", "tone_pair") or has_audio_a,
    }


class ReviewerApp:
    """Thread-safe controller backing the Listening Room HTTP API."""

    def __init__(self, state_dir: Path | str, *, default_course: Optional[str] = None) -> None:
        self.state_dir = Path(state_dir)
        self.default_course = sanitize_slug(default_course) if default_course else "all"
        self.card_store = CardStore(self.state_dir)
        self.session_store = SessionStore(self.state_dir)
        self._lock = threading.Lock()
        self._session_flagged = 0
        self._session_leeches = 0
        self._last_undo_slug: Optional[str] = None
        self._last_undo_scene: Optional[tuple[str, str]] = None
        self._last_undo_card_id: Optional[str] = None
        self._last_undo_leech = False
        self._skipped_courses: set[str] = set()
        self._worker_lock = threading.Lock()
        self._qwen_worker: Optional[QwenTTSWorker] = None

    def _get_qwen_worker(self) -> Optional[QwenTTSWorker]:
        with self._worker_lock:
            if self._qwen_worker is not None:
                return self._qwen_worker
            cfg = load_tts_config(self.state_dir)
            py_bin = _detect_qwen_python(cfg.get("python"))
            if not py_bin:
                return None
            model_id = str(cfg.get("model") or DEFAULT_QWEN_MODEL)
            self._qwen_worker = QwenTTSWorker(py_bin, model_id)
            return self._qwen_worker

    def close(self) -> None:
        with self._worker_lock:
            if self._qwen_worker is not None:
                self._qwen_worker.close()
                self._qwen_worker = None

    def _course_and_subskill(self, slug: str, subskill_id: Optional[str]) -> tuple[str, str]:
        topic = slug
        sub_name = subskill_id or ""
        try:
            sess = self.session_store.load(slug)
            topic = sess.topic
            if subskill_id:
                try:
                    sub_name = sess.get_subskill(subskill_id).name
                except KeyError:
                    pass
        except (FileNotFoundError, ValueError):
            pass
        return topic, sub_name

    def _is_language(self, slug: str) -> bool:
        try:
            return self.session_store.load(slug).strategy == "language"
        except (FileNotFoundError, ValueError):
            # If the session file is absent, still protect persisted language decks from blind-prompt leaks.
            try:
                deck = self.card_store.load(slug)
                return bool(deck.default_lang or deck.script_policy)
            except (FileNotFoundError, ValueError):
                return False

    def get_state(
        self, *, course: Optional[str] = None, overflow: bool = False, ignore_collapse: bool = False
    ) -> dict[str, Any]:
        with self._lock:
            now_dt = datetime.now(timezone.utc)
            selected = course or self.default_course
            q = build_daily_queue(
                self.state_dir,
                course_slug=None if selected == "all" else selected,
                exclude_slugs=self._skipped_courses if selected == "all" else None,
                include_overflow=overflow,
                ignore_collapse_guard=ignore_collapse,
                now=now_dt,
            )
            cards = q["cards"]
            current_payload = None
            # The conversation comes after the cards, but a card falling due never cuts into one that has started.
            scene = None
            if not q["collapse_guard"]:
                scene = self._scene_front(q)
                if cards and not (scene and self._last_undo_scene == (scene["slug"], scene["id"])):
                    scene = None
            if cards and not scene and not q["collapse_guard"]:
                top = cards[0]
                topic = q["course_topics"].get(top.slug, top.slug)
                sub_name = q["subskill_names"].get((top.slug, top.subskill_id or ""), top.subskill_id or "")
                current_payload = serialize_front_card(
                    top,
                    course_topic=topic,
                    subskill_name=sub_name,
                    now_dt=now_dt,
                    is_language=self._is_language(top.slug),
                )

            return {
                "courses": [
                    {**c, "skipped_today": c["slug"] in self._skipped_courses}
                    for c in q["courses"]
                ],
                "selected_course": q["selected_course"],
                "queue": {
                    "total_due": q["total_due"],
                    "capped_count": len(cards),
                    "remaining": len(cards),
                    "overflow_available": q["overflow_available"],
                    "overflow_minutes": q["overflow_minutes"],
                    "est_minutes": q["est_minutes"],
                    "completed_today": q["completed_today"],
                    "reentry_mode": q["reentry_mode"],
                    "collapse_guard": q["collapse_guard"],
                    "intraday_stuck": q["intraday_stuck"],
                    "retention_30d": q["retention_30d"],
                    "retention_samples": q["retention_samples"],
                    "flagged_in_session": self._session_flagged,
                    "leeches_in_session": self._session_leeches,
                    "can_undo": bool(self._last_undo_slug or self._last_undo_scene),
                },
                "current": current_payload,
                "scene": scene,
            }

    def _scene_front(self, q: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Serialize the open turn of a waiting scene. Only the situation is visible; the line itself is audio."""
        selected = q["selected_course"]
        for course in q["courses"]:
            slug = course["slug"]
            hidden = slug in self._skipped_courses if selected == "all" else slug != selected
            if hidden:
                continue
            scene = waiting_scene(self.card_store.load(slug))
            if scene is None:
                continue
            turn = len(scene["results"])
            return {
                "slug": slug,
                "id": scene["id"],
                "course_topic": course["topic"],
                "situation": scene["situation"],
                "turn": turn,
                "total": len(scene["turns"]),
                "audio_url": f"/api/scene-audio/{slug}/{scene['id']}?turn={turn}&side=them",
            }
        return None

    def reveal_scene(self, slug: str, scene_id: str, *, turn: int) -> dict[str, Any]:
        with self._lock:
            clean = sanitize_slug(slug)
            deck = self.card_store.load(clean)
            scene, lines = get_scene_turn(deck, scene_id, turn)
            return {
                side: {
                    "hanzi": line["text"] if line["reading"] else "",
                    "pinyin": line["reading"] or line["text"],
                    "english": line["meaning"],
                    "lang": scene["lang"],
                    "audio_url": f"/api/scene-audio/{clean}/{scene_id}?turn={turn}&side={side}",
                }
                for side, line in lines.items()
            }

    def answer_scene(
        self,
        slug: str,
        scene_id: str,
        *,
        turn: int,
        result: str,
        course: Optional[str] = None,
        overflow: bool = False,
        ignore_collapse: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            clean = sanitize_slug(slug)
            deck = self.card_store.load(clean)
            scene = answer_scene_turn(deck, scene_id, turn, result)
            self.card_store.save(deck)
            self._last_undo_slug = self._last_undo_card_id = None
            self._last_undo_scene = (clean, scene_id)
        state = self.get_state(course=course, overflow=overflow, ignore_collapse=ignore_collapse)
        state["last_action"] = {"scene_id": scene_id, "slug": clean, "result": result}
        if scene["finished_at"]:
            hard = any(r in ("not_caught", "no_answer") for r in scene["results"])
            state["scene_done"] = {"hard": hard, "heard": set(scene["results"]) != {"no_sound"}}
        return state

    def scene_audio(self, slug: str, scene_id: str, *, turn: int, side: str) -> Optional[bytes]:
        """Two steady voices per scene: one for them, another for the reply."""
        clean = sanitize_slug(slug)
        scene = next((s for s in self.card_store.load(clean).scenes if s["id"] == scene_id), None)
        if scene is None or side not in ("them", "reply") or not 0 <= turn < len(scene["turns"]):
            raise ValueError("Invalid scene audio path.")
        voice = int(scene_id.split("-")[1]) + (side == "reply")
        return self._synthesize(clean, scene["turns"][turn][side]["text"], lang=scene["lang"], voice_index=voice)

    def toggle_skip_course(self, slug: str) -> None:
        clean = sanitize_slug(slug)
        with self._lock:
            if clean in self._skipped_courses:
                self._skipped_courses.remove(clean)
            else:
                self._skipped_courses.add(clean)

    def reveal(self, slug: str, card_id: str, *, typed: str = "") -> dict[str, Any]:
        with self._lock:
            clean = sanitize_slug(slug)
            session = None
            try:
                session = self.session_store.load(clean)
            except (FileNotFoundError, ValueError):
                pass
            deck = self.card_store.load(clean, session=session)
            card = deck.get_card(card_id)
            topic, sub_name = self._course_and_subskill(clean, card.subskill_id)
            policy = deck.script_policy or (
                str((session.language_plan or {}).get("script_policy") or "") if session is not None else ""
            )
            return serialize_reveal_payload(
                card,
                course_topic=topic,
                subskill_name=sub_name,
                typed=typed,
                script_policy=policy,
            )

    def rate(
        self,
        slug: str,
        card_id: str,
        *,
        rating: int,
        typed: str = "",
        ms: int = 0,
        audio_replays: int = 0,
        expected_reps: Optional[int] = None,
        course: Optional[str] = None,
        overflow: bool = False,
        ignore_collapse: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            clean = sanitize_slug(slug)
            session = None
            try:
                session = self.session_store.load(clean)
            except (FileNotFoundError, ValueError):
                pass
            deck = self.card_store.load(clean, session=session)
            card = deck.get_card(card_id)
            if expected_reps is not None and card.reps != expected_reps:
                raise RuntimeError(f"Card '{card_id}' was already rated (stale duplicate submission).")
            now_dt = datetime.now(timezone.utc)
            today_key = study_day_key(now_dt)
            if not is_card_eligible_now(card, now_dt, today_key):
                raise RuntimeError(f"Card '{card_id}' is not currently due (duplicate or already scheduled).")
            stuck = intraday_stuck_cards(deck, self.card_store.read_effective_revlog(clean), today_key)
            if any(c.id == card.id for c in stuck):
                raise RuntimeError(f"Card '{card_id}' is paused for the rest of today.")
            typed_mismatch = False
            target, target_sandhi = typed_target(card)
            if typed.strip() and target:
                d = diff_pinyin(target, typed, sandhi_pinyin=target_sandhi or None)
                typed_mismatch = not d["exact_match"]

            updated_card, revlog = review_card(
                deck,
                card_id,
                rating=rating,
                source="web",
                typed=typed,
                ms=ms,
                audio_replays=audio_replays,
                typed_mismatch=typed_mismatch,
                now=now_dt,
            )
            self.card_store.commit_review(deck, revlog)
            leech_hit = bool(revlog.get("leech_triggered"))
            if leech_hit:
                self._session_leeches += 1
            self._last_undo_scene = None
            self._last_undo_slug = clean
            self._last_undo_card_id = updated_card.id
            self._last_undo_leech = leech_hit

        state = self.get_state(course=course, overflow=overflow, ignore_collapse=ignore_collapse)
        state["last_action"] = {
            "card_id": updated_card.id,
            "slug": clean,
            "rating": rating,
            "rated_label": RATING_LABELS.get(rating, str(rating)),
            "leech_triggered": bool(revlog.get("leech_triggered")),
            "scheduled_days": updated_card.scheduled_days,
        }
        return state

    def flag(self, slug: str, card_id: str, *, note: str = "") -> dict[str, Any]:
        with self._lock:
            clean = sanitize_slug(slug)
            deck = self.card_store.load(clean)
            was_flagged = deck.get_card(card_id).is_flagged()
            card = flag_card(deck, card_id, note=note)
            self.card_store.save(deck)
            if not was_flagged:
                self._session_flagged += 1
            return {"ok": True, "card_id": card.id, "flagged": True, "note": (card.flag or {}).get("note", "")}

    def undo(
        self, *, course: Optional[str] = None, overflow: bool = False, ignore_collapse: bool = False
    ) -> dict[str, Any]:
        with self._lock:
            if self._last_undo_scene:
                slug, scene_id = self._last_undo_scene
                self._last_undo_scene = None
                deck = self.card_store.load(slug)
                undo_scene_turn(deck, scene_id)
                self.card_store.save(deck)
            else:
                self._undo_card()
        state = self.get_state(course=course, overflow=overflow, ignore_collapse=ignore_collapse)
        state["undone"] = True
        return state

    def _undo_card(self) -> None:
        slug = self._last_undo_slug
        expected_id = self._last_undo_card_id
        if not slug:
            raise ValueError("Nothing to undo.")
        deck = self.card_store.load(slug)
        try:
            entry = undo_last_review(deck, expected_card_id=expected_id)
        except ValueError:
            self._last_undo_slug = None
            self._last_undo_card_id = None
            self._last_undo_leech = False
            raise
        if entry is None:
            self._last_undo_slug = None
            self._last_undo_card_id = None
            raise ValueError("Nothing to undo.")
        self.card_store.commit_review(deck, entry)
        if self._last_undo_leech:
            self._session_leeches = max(0, self._session_leeches - 1)
        self._last_undo_slug = None
        self._last_undo_card_id = None
        self._last_undo_leech = False

    def audio_bytes(self, slug: str, card_id: str, *, slot: str = "a", voice_index: int = 0) -> Optional[bytes]:
        if slot not in ("a", "b"):
            raise ValueError(f"Invalid audio slot: {slot!r}")
        clean = sanitize_slug(slug)
        deck = self.card_store.load(clean)
        card = deck.get_card(card_id)
        if tone_pair_swapped(card):
            slot = "b" if slot == "a" else "a"
        audio_meta = card.audio or {}
        # Prefer pre-recorded opaque clip (native language clip or music ear-training audio)
        clip_name = str((audio_meta.get("file_b") if slot == "b" else audio_meta.get("file")) or "").strip()
        if clip_name:
            safe_name = Path(clip_name).name
            if safe_name != clip_name or not safe_name.endswith(".wav"):
                raise ValueError("Invalid stored audio clip reference.")
            audio_root = (self.state_dir / "audio" / clean).resolve()
            clip_path = (audio_root / safe_name).resolve()
            if clip_path.parent != audio_root or not clip_path.exists():
                return None
            return clip_path.read_bytes()
        text = str((audio_meta.get("text_b") if slot == "b" else audio_meta.get("text")) or "").strip()
        if not text:
            return None
        return self._synthesize(
            clean,
            text,
            lang=str(audio_meta.get("lang") or "zh-CN"),
            voice_index=voice_index,
            custom_voices=audio_meta.get("voices"),
            rate=float(audio_meta.get("rate") or 1.0),
            context=str(audio_meta.get("context") or ""),
        )

    def _synthesize(
        self,
        slug: str,
        text: str,
        *,
        lang: str,
        voice_index: int,
        custom_voices: Any = None,
        rate: float = 1.0,
        context: str = "",
    ) -> Optional[bytes]:
        backend = active_tts_backend(lang, state_dir=self.state_dir)
        if backend == "none":
            return None
        cfg = load_tts_config(self.state_dir)
        default_model = (
            DEFAULT_ELEVENLABS_MODEL
            if backend == "elevenlabs"
            else (DEFAULT_QWEN_MODEL if backend == "mlx_qwen" else "")
        )
        model_id = str(cfg.get("model") or default_model)
        if isinstance(custom_voices, list) and custom_voices:
            voice = str(custom_voices[voice_index % len(custom_voices)])
        else:
            avail = pick_voices(lang, backend=backend, state_dir=self.state_dir)
            voice = avail[voice_index % len(avail)] if avail else ""
        wav_path = audio_cache_path(
            self.state_dir,
            slug,
            text=text,
            lang=lang,
            voice=voice,
            rate=rate,
            backend=backend,
            model=model_id,
            context=context,
        )
        worker = self._get_qwen_worker() if backend == "mlx_qwen" else None
        generated = synthesize_wav(
            text,
            wav_path,
            lang=lang,
            voice=voice or None,
            voice_index=voice_index,
            rate=rate,
            context=context or None,
            state_dir=self.state_dir,
            backend=backend,
            qwen_worker=worker,
        )
        if generated is None or not generated.exists():
            return None
        return generated.read_bytes()


def _make_handler(app: ReviewerApp):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _check_post_security(self) -> Optional[tuple[int, str]]:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return (415, "POST requests require Content-Type: application/json.")
            origin = (self.headers.get("Origin") or "").strip()
            host = (self.headers.get("Host") or "").strip()
            if origin:
                parsed_origin = urlparse(origin)
                origin_host = parsed_origin.netloc.lower()
                allowed_hosts = {host.lower()} if host else set()
                if host.startswith("127.0.0.1:"):
                    allowed_hosts.add("localhost:" + host.split(":", 1)[1])
                elif host.startswith("localhost:"):
                    allowed_hosts.add("127.0.0.1:" + host.split(":", 1)[1])
                if origin_host not in allowed_hosts:
                    return (403, "Cross-origin POST rejected.")
            return None

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            if length > 1_000_000:
                raise ValueError("Request body too large.")
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object.")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    if not TEMPLATE_PATH.exists():
                        self._send_json({"error": "Reviewer template not found."}, status=500)
                        return
                    html = TEMPLATE_PATH.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html)
                    return

                if path == "/api/state":
                    course = (qs.get("course") or [None])[0]
                    overflow = (qs.get("overflow") or ["0"])[0] in _TRUE_VALUES
                    ignore_collapse = (qs.get("ignore_collapse") or ["0"])[0] in _TRUE_VALUES
                    self._send_json(app.get_state(course=course, overflow=overflow, ignore_collapse=ignore_collapse))
                    return

                if path.startswith(("/api/audio/", "/api/scene-audio/")):
                    parts = [unquote(p) for p in path.split("/")[3:] if p]
                    if len(parts) != 2:
                        self._send_json({"error": "Invalid audio path."}, status=400)
                        return
                    slug, item_id = parts
                    if path.startswith("/api/scene-audio/"):
                        side = (qs.get("side") or [""])[0]
                        wav = app.scene_audio(slug, item_id, turn=int((qs.get("turn") or ["-1"])[0]), side=side)
                    else:
                        slot = (qs.get("slot") or ["a"])[0]
                        wav = app.audio_bytes(slug, item_id, slot=slot, voice_index=int((qs.get("v") or ["0"])[0]))
                    if wav is None:
                        self._send_json({"error": "Audio unavailable on this host."}, status=404)
                        return
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "audio/wav")
                    self.send_header("Content-Length", str(len(wav)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(wav)
                    return

                self._send_json({"error": "Not found."}, status=404)
            except (KeyError, ValueError, FileNotFoundError) as exc:
                self._send_json({"error": str(exc)}, status=400)
            except Exception:  # pragma: no cover
                # Never echo raw exception strings (could contain subprocess argv/blind audio text)
                self._send_json({"error": "Internal server error."}, status=500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            sec_err = self._check_post_security()
            if sec_err is not None:
                self._send_json({"error": sec_err[1]}, status=sec_err[0])
                return
            try:
                body = self._read_json()
                ignore_collapse = str(body.get("ignore_collapse")).lower() in _TRUE_VALUES
                if path == "/api/undo":
                    course = body.get("course")
                    overflow = bool(body.get("overflow", False))
                    self._send_json(app.undo(course=course, overflow=overflow, ignore_collapse=ignore_collapse))
                    return

                if path == "/api/skip-course":
                    slug = str(body.get("slug") or "")
                    app.toggle_skip_course(slug)
                    self._send_json(app.get_state(course=body.get("course"), overflow=bool(body.get("overflow", False))))
                    return

                if path.startswith("/api/scenes/"):
                    parts = [unquote(p) for p in path[len("/api/scenes/") :].split("/") if p]
                    turn = body.get("turn")
                    if len(parts) != 3 or isinstance(turn, bool) or not isinstance(turn, int):
                        raise ValueError("Invalid scene request.")
                    slug, scene_id, action = parts
                    if action == "reveal":
                        self._send_json(app.reveal_scene(slug, scene_id, turn=turn))
                        return
                    if action == "answer":
                        self._send_json(
                            app.answer_scene(
                                slug,
                                scene_id,
                                turn=turn,
                                result=str(body.get("result") or ""),
                                course=body.get("course"),
                                overflow=bool(body.get("overflow", False)),
                                ignore_collapse=ignore_collapse,
                            )
                        )
                        return

                if path.startswith("/api/cards/"):
                    parts = [unquote(p) for p in path[len("/api/cards/") :].split("/") if p]
                    if len(parts) != 3:
                        self._send_json({"error": "Invalid card endpoint."}, status=400)
                        return
                    slug, card_id, action = parts
                    if action == "reveal":
                        self._send_json(app.reveal(slug, card_id, typed=str(body.get("typed") or "")))
                        return
                    if action == "rate":
                        raw_rating = body.get("rating")
                        if isinstance(raw_rating, bool) or not isinstance(raw_rating, int):
                            raise ValueError("Rating must be an integer 1..4.")
                        raw_ms = body.get("ms", 0)
                        raw_replays = body.get("audio_replays", 0)
                        raw_reps = body.get("expected_reps")
                        if isinstance(raw_ms, bool) or isinstance(raw_replays, bool) or isinstance(raw_reps, bool):
                            raise ValueError("Numeric telemetry fields cannot be boolean.")
                        if raw_reps is not None and not isinstance(raw_reps, int):
                            raise ValueError("expected_reps must be an integer.")
                        self._send_json(
                            app.rate(
                                slug,
                                card_id,
                                rating=raw_rating,
                                typed=str(body.get("typed") or ""),
                                ms=int(raw_ms or 0),
                                audio_replays=int(raw_replays or 0),
                                expected_reps=raw_reps,
                                course=body.get("course"),
                                overflow=bool(body.get("overflow", False)),
                                ignore_collapse=ignore_collapse,
                            )
                        )
                        return
                    if action == "flag":
                        self._send_json(app.flag(slug, card_id, note=str(body.get("note") or "")))
                        return

                self._send_json({"error": "Not found."}, status=404)
            except (KeyError, ValueError, FileNotFoundError, TypeError) as exc:
                self._send_json({"error": str(exc)}, status=400)
            except RuntimeError as exc:
                self._send_json({"error": str(exc)}, status=409)
            except Exception:  # pragma: no cover
                self._send_json({"error": "Internal server error."}, status=500)

    return Handler


def create_reviewer_server(
    state_dir: Path | str,
    *,
    course_slug: Optional[str] = None,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> tuple[ThreadingHTTPServer, ReviewerApp]:
    app = ReviewerApp(state_dir, default_course=course_slug)
    server = ThreadingHTTPServer((host, port), _make_handler(app))
    return server, app


def _lan_ip() -> Optional[str]:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return None


def serve_reviewer(
    state_dir: Path | str,
    *,
    course_slug: Optional[str] = None,
    port: int = 8765,
    lan: bool = False,
    open_browser: bool = True,
) -> int:
    host = "0.0.0.0" if lan else "127.0.0.1"
    server, app = create_reviewer_server(state_dir, course_slug=course_slug, host=host, port=port)
    actual_port = server.server_address[1]
    local_url = f"http://127.0.0.1:{actual_port}/"
    print(f"Elenchus Listening Room running at {local_url}")
    status = tts_status(state_dir)
    if status["needs_onboarding"]:
        print("TTS: none configured (run './tutor cards tts-status' or ask your tutor to set up a neural TTS backend).")
    else:
        extra = f" ({status['model']})" if status.get("model") else ""
        print(f"TTS: {status['active_backend']}{extra}")
    if lan:
        ip = _lan_ip()
        if ip:
            print(f"LAN / phone URL: http://{ip}:{actual_port}/")
    print("Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(local_url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        app.close()
        server.server_close()
    return 0
