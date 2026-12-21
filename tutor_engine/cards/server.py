"""Zero-dependency local HTTP server for The Listening Room flashcard & audio reviewer."""

from __future__ import annotations

import json
import re
import socket
import threading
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
from .fsrs import RATING_LABELS, preview_intervals, study_day_key
from .models import Card
from .queue import build_daily_queue, is_card_eligible_now
from .store import CLOZE_SPAN_RE, CardStore, flag_card, review_card, undo_last_review

TEMPLATE_PATH = Path(__file__).resolve().parent / "reviewer_template.html"


def _parse_cloze_segments(front: str) -> list[dict[str, Any]]:
    """Split a cloze sentence into text / blank segments WITHOUT exposing the answer pre-reveal."""
    if CLOZE_SPAN_RE.search(front):
        segments: list[dict[str, Any]] = []
        pos = 0
        for m in CLOZE_SPAN_RE.finditer(front):
            if m.start() > pos:
                segments.append({"type": "text", "value": front[pos : m.start()]})
            hint_text = (m.group(2) or "").strip()
            segments.append({"type": "blank", "hint": hint_text})
            pos = m.end()
        if pos < len(front):
            segments.append({"type": "text", "value": front[pos:]})
        return segments
    if "___" in front:
        parts = front.split("___")
        segments = []
        for idx, part in enumerate(parts):
            if part:
                segments.append({"type": "text", "value": part})
            if idx < len(parts) - 1:
                segments.append({"type": "blank", "hint": ""})
        return segments
    # Never fall through to raw text on a malformed cloze front
    return [{"type": "blank", "hint": ""}]


def _fill_cloze(front: str, back: str) -> list[dict[str, Any]]:
    """Return revealed cloze segments with the filled span highlighted."""
    if CLOZE_SPAN_RE.search(front):
        segments: list[dict[str, Any]] = []
        pos = 0
        for m in CLOZE_SPAN_RE.finditer(front):
            if m.start() > pos:
                segments.append({"type": "text", "value": front[pos : m.start()]})
            segments.append({"type": "fill", "value": m.group(1)})
            pos = m.end()
        if pos < len(front):
            segments.append({"type": "text", "value": front[pos:]})
        return segments
    if "___" in front:
        parts = front.split("___")
        segments = []
        for idx, part in enumerate(parts):
            if part:
                segments.append({"type": "text", "value": part})
            if idx < len(parts) - 1:
                segments.append({"type": "fill", "value": back})
        return segments
    return [{"type": "text", "value": back}]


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
) -> dict[str, Any]:
    """Serialize strictly unrevealed front payload.

    SECURITY / BLIND INVARIANT:
    For `audio_listen` and `tone_pair`, ZERO answer text, hanzi, pinyin, english,
    spoiler filenames, or spoiler lineage are included here.
    """
    blind = card.is_blind_audio()
    audio_meta = card.audio or {}
    has_audio = bool(audio_meta.get("text") or audio_meta.get("file"))
    has_audio_b = bool(audio_meta.get("text_b") or audio_meta.get("file_b"))
    lang = str(audio_meta.get("lang") or "zh-CN")
    v_idx = _voice_index_for_card(card)

    audio_front: Optional[dict[str, Any]] = None
    is_mandarin = lang.lower().startswith("zh")
    if card.kind in ("audio_listen", "tone_pair") or (has_audio and card.kind in ("basic", "contrast")):
        slots = ["a", "b"] if (card.kind == "tone_pair" and has_audio_b) else (["a"] if has_audio else [])
        audio_front = {
            "available": has_audio,
            "slots": slots,
            "autoplay": card.kind in ("audio_listen", "tone_pair"),
            "allow_typed": card.kind in ("audio_listen", "tone_pair"),
            "input_mode": "pinyin" if is_mandarin else "text",
            "lang": lang,
            "url_a": f"/api/audio/{card.slug}/{card.id}?slot=a&v={v_idx}" if "a" in slots else None,
            "url_b": f"/api/audio/{card.slug}/{card.id}?slot=b&v={v_idx}" if "b" in slots else None,
        }
    elif card.kind == "audio_produce":
        # Cold production cards MUST NOT expose target audio before reveal; allow typed recall only.
        audio_front = {
            "available": False,
            "slots": [],
            "autoplay": False,
            "allow_typed": True,
            "input_mode": "pinyin" if is_mandarin else "text",
            "lang": lang,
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
    if card.kind == "cloze":
        # Never leak raw {{c1::answer}} spans in front.prompt; cloze_segments owns the masked view.
        prompt_text = ""
    elif blind and not prompt_text:
        prompt_text = "Listen carefully" if card.kind == "audio_listen" else "Compare audio A and B"

    return {
        "id": card.id,
        "slug": card.slug,
        "course_topic": course_topic,
        "kind": card.kind,
        "subskill_id": card.subskill_id if not blind else None,
        "subskill_name": subskill_name if not blind else "",
        "fsrs_state": card.fsrs_state,
        "lapses": card.lapses,
        "leech": card.leech,
        "flagged": card.is_flagged(),
        "flag_note": "" if blind else ((card.flag or {}).get("note", "") if card.is_flagged() else ""),
        "has_revisions": False if blind else bool(card.revisions),
        "revised_label": "" if blind else _revised_label(card, now_dt),
        "tags": [] if blind else list(card.tags),
        "front": {
            "prompt": prompt_text,
            "hint": "" if blind else card.hint,
            "cloze_segments": _parse_cloze_segments(card.front) if card.kind == "cloze" else None,
            "contrast": contrast_front,
            "audio": audio_front,
            "allow_context_before_reveal": not blind,
        },
    }


def serialize_reveal_payload(
    card: Card,
    *,
    course_topic: str,
    subskill_name: str,
    typed: str = "",
    desired_retention: float = 0.90,
    now_dt: Optional[datetime] = None,
) -> dict[str, Any]:
    """Serialize full back payload, tone diff, lineage, and exact predicted FSRS intervals."""
    now_dt = now_dt or datetime.now(timezone.utc)
    audio_meta = card.audio or {}
    lang = str(audio_meta.get("lang") or "")
    pinyin = str(audio_meta.get("pinyin") or "")
    sandhi_pinyin = str(audio_meta.get("sandhi_pinyin") or "")

    typed_diff = None
    if typed.strip() and pinyin and (lang.lower().startswith("zh") or not lang):
        typed_diff = diff_pinyin(pinyin, typed, sandhi_pinyin=sandhi_pinyin or None)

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

    v_idx = _voice_index_for_card(card)
    has_audio_a = bool(audio_meta.get("text") or audio_meta.get("file"))
    has_audio_b = bool(audio_meta.get("text_b") or audio_meta.get("file_b"))

    return {
        "back": {
            "answer": card.back,
            "hanzi": str(audio_meta.get("hanzi") or ""),
            "pinyin": pinyin,
            "sandhi_pinyin": sandhi_pinyin,
            "english": str(audio_meta.get("english") or ""),
            "literal": str(audio_meta.get("literal") or ""),
            "explanation": card.explanation,
            "hint": card.hint,
            "cloze_filled": _fill_cloze(card.front, card.back) if card.kind == "cloze" else None,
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
        "intervals": preview_intervals(card.memory_state(), now=now_dt, desired_retention=desired_retention),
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
        self._session_completed = 0
        self._session_flagged = 0
        self._session_leeches = 0
        self._last_undo_slug: Optional[str] = None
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

    def get_state(self, *, course: Optional[str] = None, overflow: bool = False) -> dict[str, Any]:
        with self._lock:
            now_dt = datetime.now(timezone.utc)
            selected = course or self.default_course
            q = build_daily_queue(
                self.state_dir,
                course_slug=None if selected == "all" else selected,
                exclude_slugs=self._skipped_courses if selected == "all" else None,
                include_overflow=overflow,
                now=now_dt,
            )
            cards = q["cards"]
            current_payload = None
            if cards:
                top = cards[0]
                topic = q["course_topics"].get(top.slug, top.slug)
                sub_name = q["subskill_names"].get((top.slug, top.subskill_id or ""), top.subskill_id or "")
                current_payload = serialize_front_card(
                    top,
                    course_topic=topic,
                    subskill_name=sub_name,
                    now_dt=now_dt,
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
                    "completed_today": self._session_completed,
                    "retention_30d": q["retention_30d"],
                    "retention_samples": q["retention_samples"],
                    "flagged_in_session": self._session_flagged,
                    "leeches_in_session": self._session_leeches,
                    "can_undo": self._last_undo_slug is not None,
                },
                "current": current_payload,
            }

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
            return serialize_reveal_payload(
                card,
                course_topic=topic,
                subskill_name=sub_name,
                typed=typed,
                desired_retention=deck.desired_retention,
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
        course: Optional[str] = None,
        overflow: bool = False,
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
            now_dt = datetime.now(timezone.utc)
            today_key = study_day_key(now_dt)
            if not is_card_eligible_now(card, now_dt, today_key):
                raise RuntimeError(f"Card '{card_id}' is not currently due (duplicate or already scheduled).")
            typed_mismatch = False
            audio_meta = card.audio or {}
            if typed.strip() and audio_meta.get("pinyin"):
                d = diff_pinyin(
                    str(audio_meta["pinyin"]),
                    typed,
                    sandhi_pinyin=str(audio_meta.get("sandhi_pinyin") or "") or None,
                )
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
            self.card_store.save(deck)
            self.card_store.append_revlog(clean, revlog)
            self._session_completed += 1
            leech_hit = bool(revlog.get("leech_triggered"))
            if leech_hit:
                self._session_leeches += 1
            self._last_undo_slug = clean
            self._last_undo_leech = leech_hit

        state = self.get_state(course=course, overflow=overflow)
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

    def undo(self, *, course: Optional[str] = None, overflow: bool = False) -> dict[str, Any]:
        with self._lock:
            slug = self._last_undo_slug
            if not slug:
                raise ValueError("Nothing to undo.")
            deck = self.card_store.load(slug)
            entry = undo_last_review(deck)
            if entry is None:
                self._last_undo_slug = None
                raise ValueError("Nothing to undo.")
            self.card_store.save(deck)
            self.card_store.append_revlog(slug, entry)
            self._session_completed = max(0, self._session_completed - 1)
            if self._last_undo_leech:
                self._session_leeches = max(0, self._session_leeches - 1)
            self._last_undo_slug = None
            self._last_undo_leech = False
        state = self.get_state(course=course, overflow=overflow)
        state["undone"] = True
        return state

    def audio_bytes(self, slug: str, card_id: str, *, slot: str = "a", voice_index: int = 0) -> Optional[bytes]:
        if slot not in ("a", "b"):
            raise ValueError(f"Invalid audio slot: {slot!r}")
        clean = sanitize_slug(slug)
        deck = self.card_store.load(clean)
        card = deck.get_card(card_id)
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
        lang = str(audio_meta.get("lang") or "zh-CN")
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
        custom_voices = audio_meta.get("voices")
        if isinstance(custom_voices, list) and custom_voices:
            voice = str(custom_voices[voice_index % len(custom_voices)])
        else:
            avail = pick_voices(lang, backend=backend, state_dir=self.state_dir)
            voice = avail[voice_index % len(avail)] if avail else ""
        rate = float(audio_meta.get("rate") or 1.0)
        context = str(audio_meta.get("context") or "")
        wav_path = audio_cache_path(
            self.state_dir,
            clean,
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
                    overflow = (qs.get("overflow") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(app.get_state(course=course, overflow=overflow))
                    return

                if path.startswith("/api/audio/"):
                    parts = [unquote(p) for p in path[len("/api/audio/") :].split("/") if p]
                    if len(parts) != 2:
                        self._send_json({"error": "Invalid audio path."}, status=400)
                        return
                    slug, card_id = parts
                    slot = (qs.get("slot") or ["a"])[0]
                    v_idx = int((qs.get("v") or ["0"])[0])
                    wav = app.audio_bytes(slug, card_id, slot=slot, voice_index=v_idx)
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
                if path == "/api/undo":
                    course = body.get("course")
                    overflow = bool(body.get("overflow", False))
                    self._send_json(app.undo(course=course, overflow=overflow))
                    return

                if path == "/api/skip-course":
                    slug = str(body.get("slug") or "")
                    app.toggle_skip_course(slug)
                    self._send_json(app.get_state(course=body.get("course"), overflow=bool(body.get("overflow", False))))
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
                        if isinstance(raw_ms, bool) or isinstance(raw_replays, bool):
                            raise ValueError("Numeric telemetry fields cannot be boolean.")
                        self._send_json(
                            app.rate(
                                slug,
                                card_id,
                                rating=raw_rating,
                                typed=str(body.get("typed") or ""),
                                ms=int(raw_ms or 0),
                                audio_replays=int(raw_replays or 0),
                                course=body.get("course"),
                                overflow=bool(body.get("overflow", False)),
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
