"""Read-only card signals surfaced to Elenchus's mentor advisor and verbose status.

HARD INVARIANT: Cards NEVER mutate Session subskill levels or count as promotion evidence.
This module strictly reads `state/<slug>-cards.json` and returns advisory mentor signals.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ..models import Session, parse_utc_iso
from .fsrs import RATING_AGAIN, study_day_key
from .models import RETIRE_MIN_STABILITY_DAYS, RETIRE_MIN_SUBSKILL_LEVEL, Card, CardDeck
from .queue import due_cards_now, intraday_stuck_cards, pass_rate_window
from .scenes import scene_signals
from .store import (
    CardStore,
    fill_cloze_text,
    lint_language_card_completeness,
    lint_spoken_first_front,
    spoken_text,
)

MAX_KNOWN_CHUNKS = 30
MAX_CHUNK_CHARS = 40
MIN_KNOWN_PASS_DAYS = 2
RECENT_MISS_DAYS = 3
MIN_SKILL_SAMPLES = 8


def card_label(card: Card) -> str:
    """Name a card for the tutor. Audio fronts are blank for the learner, so show what the card plays."""
    if card.kind == "audio_listen" and spoken_text(card.audio):
        return f"Listen: {spoken_text(card.audio)}"
    if card.kind == "tone_pair":
        audio = card.audio or {}
        return f"Tone pair: {spoken_text(audio)} / {audio.get('hanzi_b') or audio.get('text_b') or '?'}"
    return card.front


def card_summary(card: Card) -> dict[str, Any]:
    return {
        "id": card.id,
        "kind": card.kind,
        "subskill_id": card.subskill_id,
        "subskill_unlinked": card.subskill_unlinked,
        "front": card_label(card)[:100],
        "lapses": card.lapses,
        "stability": round(card.stability, 1),
        "leech": card.leech,
        "flagged": card.is_flagged(),
        "flag_note": (card.flag or {}).get("note", "") if card.is_flagged() else "",
        "recent_mistakes": card.recent_mistakes[-3:],
    }


def _target_text(card: Card) -> tuple[str, str]:
    """Return (target-language text, reading); empty when the card only has an arbitrary prompt."""
    text = spoken_text(card.audio)
    if text:
        return text, str((card.audio or {}).get("pinyin") or "").strip()
    if card.kind == "cloze":
        front = card.front.replace(card.anchor, "") if card.anchor else card.front
        return " ".join(fill_cloze_text(front, card.back).split()), ""
    return "", ""


def _last_content_edit(card: Card) -> Optional[datetime]:
    """When the card last came to teach its current content; None if it always has."""
    spoken = spoken_text(card.audio)
    for rev in reversed(card.revisions):
        if (
            rev.get("prev_front", card.front) != card.front
            or rev.get("prev_back", card.back) != card.back
            or (rev.get("prev_spoken") or spoken) != spoken  # voicing a silent card keeps its content
        ):
            return parse_utc_iso(rev.get("at"))
    return None


def _known_chunks(deck: CardDeck, reviews: list[dict[str, Any]]) -> list[str]:
    """Inventory of cards recalled on 2+ study days (most stable first), then mature imported seeds."""
    failed_last: dict[Any, tuple[str, bool]] = {}  # a same-day retry does not undo a miss
    edited_at = {c.id: at for c in deck.active_cards() if (at := _last_content_edit(c)) is not None}
    pass_days: dict[Any, set[str]] = {}
    for e in reviews:
        ts = parse_utc_iso(e.get("ts"))
        if ts is not None:
            day, failed = failed_last.get(e.get("card_id"), ("", False))
            today = study_day_key(ts)
            failed_last[e.get("card_id")] = (today, e["rating"] == RATING_AGAIN or (failed and day == today))
        edit = edited_at.get(e.get("card_id"))
        if e["rating"] > RATING_AGAIN and ts is not None and (edit is None or ts >= edit):
            pass_days.setdefault(e.get("card_id"), set()).add(study_day_key(ts))

    def last_review_failed(card: Card) -> bool:
        if card.id in failed_last:
            return failed_last[card.id][1]
        last_mistake = card.recent_mistakes[-1] if card.recent_mistakes else {}
        return last_mistake.get("rating") == RATING_AGAIN and last_mistake.get("at") == card.last_review_at

    def recalled_across_days(card: Card) -> bool:
        if card.id in failed_last:
            return len(pass_days.get(card.id, ())) >= MIN_KNOWN_PASS_DAYS
        return card.id not in edited_at and card.reps >= 2 and card.stability >= 3.0  # migrated snapshot without a revlog

    entries: list[tuple[str, str]] = []
    unproven: set[str] = set()
    failing: set[str] = set()
    for card in sorted(deck.active_cards(), key=lambda c: (-c.stability, -c.reps)):
        text, reading = _target_text(card)
        if last_review_failed(card):
            failing.add(text)
        if card.fsrs_state == "review" and not card.leech and not last_review_failed(card):
            if recalled_across_days(card):
                entries.append((text, reading))
        elif card.reps:
            unproven.add(text)
    for seed in sorted(deck.known_seeds, key=lambda s: -float(s.get("ivl_days") or 0)):
        text = str(seed.get("text") or "").strip()
        if text not in unproven:
            entries.append((text, str(seed.get("reading") or "").strip()))

    chunks: dict[str, str] = {}
    for text, reading in entries:
        if text and len(text) <= MAX_CHUNK_CHARS and text not in chunks and text not in failing:
            chunks[text] = f"{text} ({reading})" if reading else text
        if len(chunks) >= MAX_KNOWN_CHUNKS:
            break
    return list(chunks.values())


def _recent_misses(deck: CardDeck, reviews: list[dict[str, Any]], today_key: str) -> list[dict[str, Any]]:
    """Cards missed in the last few study days, most-missed first, including ones recovered since.

    Misses from before a card's content was edited say nothing about the card as it is now.
    """
    by_id = {c.id: c for c in deck.active_cards()}
    edited_at = {cid: at for cid, c in by_id.items() if (at := _last_content_edit(c)) is not None}
    since = (date.fromisoformat(today_key) - timedelta(days=RECENT_MISS_DAYS - 1)).isoformat()
    misses = Counter(
        e.get("card_id")
        for e in reviews
        if e["rating"] == RATING_AGAIN
        and (ts := parse_utc_iso(e.get("ts")))
        and study_day_key(ts) >= since
        and ts >= edited_at.get(e.get("card_id"), ts)
    )
    return [{**card_summary(by_id[cid]), "misses": n} for cid, n in misses.most_common() if cid in by_id]


def _skill_pass_rates(deck: CardDeck, reviews: list[dict[str, Any]], now: datetime) -> dict[str, float]:
    """First-try pass rate per day over 14 days for hearing and for speaking, once both have enough reviews.

    The day a card is first seen is left out: nothing had been learned yet, so it cannot be recall.
    """
    kind_of = {c.id: c.kind for c in deck.cards}
    since = study_day_key(now - timedelta(days=14))
    first: dict[tuple[Any, str], Optional[bool]] = {}
    for e in reviews:
        ts = parse_utc_iso(e.get("ts"))
        if ts is not None and study_day_key(ts) >= since and e.get("source") != "chat_credit":
            passed = None if e.get("fsrs_state_before") == "new" else e["rating"] > RATING_AGAIN
            first.setdefault((e.get("card_id"), study_day_key(ts)), passed)
    rates: dict[str, float] = {}
    for skill, kind in (("listen", "audio_listen"), ("speak", "audio_produce")):
        tries = [ok for (cid, _), ok in first.items() if ok is not None and kind_of.get(cid) == kind]
        if len(tries) < MIN_SKILL_SAMPLES:
            return {}
        rates[skill] = round(sum(tries) / len(tries), 2)
    return rates


def _incomplete_cards(cards: list[Card], script_policy: str = "") -> list[dict[str, Any]]:
    """List language cards that fail the mint lints: missing audio or English, or an unreadable spoken-first front."""
    out: list[dict[str, Any]] = []
    for card in cards:
        missing = lint_language_card_completeness(card.kind, card.audio)
        if script_policy == "spoken_first" and lint_spoken_first_front(
            kind=card.kind, front=card.front, anchor=card.anchor, hint=card.hint, contrast=card.contrast
        ):
            missing.append("unreadable_front")
        if missing:
            out.append({**card_summary(card), "missing": missing})
    return out


def triage_card_ids(signals: dict[str, Any], limit: int = 4) -> list[str]:
    """Return distinct flagged, leech, stuck, and unreadable card ids, in that order."""
    unreadable = [c for c in signals["incomplete"] if "unreadable_front" in c["missing"]]
    cards = signals["flagged"] + signals["leeches"] + signals["intraday_stuck"] + unreadable
    return list(dict.fromkeys(c["id"] for c in cards))[:limit]


def course_card_signals(
    state_dir: Path | str,
    session: Session,
    *,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """Return read-only SRS triage/context signals for a course, or None if no cards exist."""
    store = CardStore(state_dir)
    if not store.exists(session.slug):
        return None
    try:
        deck = store.load(session.slug, session=session)
    except (FileNotFoundError, ValueError):
        return None

    now_dt = now or datetime.now(timezone.utc)
    today_key = study_day_key(now_dt)
    active = deck.active_cards()
    if not active and not deck.known_seeds and not deck.scenes and deck.last_speak_turn is None:
        return None

    sub_by_id = {s.id: s for s in session.subskills}
    reviews = store.read_effective_revlog(session.slug)
    stuck = intraday_stuck_cards(deck, reviews, today_key)
    stuck_ids = {c.id for c in stuck}
    unlocked = [c for c in active if not deck.is_staged(c)]
    due = due_cards_now([c for c in unlocked if c.id not in stuck_ids], now_dt, today_key)
    pass_rate, pass_samples = pass_rate_window(store, session.slug, now=now_dt)
    flagged = [c for c in active if c.is_flagged()]
    leeches = [c for c in active if c.leech]
    incomplete = _incomplete_cards(active, deck.script_policy) if session.strategy == "language" else []

    retire_candidates: list[Card] = []
    for c in active:
        if c.stability < RETIRE_MIN_STABILITY_DAYS:
            continue
        if c.subskill_id and c.subskill_id in sub_by_id:
            if sub_by_id[c.subskill_id].level >= max(RETIRE_MIN_SUBSKILL_LEVEL, session.target_level):
                retire_candidates.append(c)

    # High-value seeds for current focus (or active branch) to weave into live Socratic drills
    focus_id = session.current_focus
    active_branch_ids = {s.id for s in session.active_subskills()}
    seed_pool = [
        c
        for c in unlocked
        if c.subskill_id == focus_id or (focus_id is None and c.subskill_id in active_branch_ids)
    ]
    if not seed_pool:
        seed_pool = [c for c in unlocked if c.subskill_id in active_branch_ids]
    seed_pool.sort(key=lambda c: (not c.leech, not c.is_due(now_dt), -c.lapses, -c.difficulty))
    context_seeds = seed_pool[:4]
    known_chunks = _known_chunks(deck, reviews)

    return {
        "total_active": len(active),
        "due_count": len(due),
        "flagged": [card_summary(c) for c in flagged],
        "leeches": [card_summary(c) for c in leeches],
        "retire_candidates": [card_summary(c) for c in retire_candidates],
        "context_seeds": [card_summary(c) for c in context_seeds],
        "intraday_stuck": [card_summary(c) for c in stuck],
        "incomplete": incomplete,
        "known_chunks": known_chunks,
        "recent_misses": _recent_misses(deck, reviews, today_key),
        "skill_pass_rates": _skill_pass_rates(deck, reviews, now_dt),
        "scene": scene_signals(deck, known_count=len(known_chunks), now=now_dt) if session.strategy == "language" else None,
        "known_seeds_count": len(deck.known_seeds),
        "pass_rate_14d": pass_rate,
        "pass_samples_14d": pass_samples,
        "last_speak_turn": deck.last_speak_turn,
        "last_speak_at": deck.last_speak_at,
        "triage_recommended": bool(
            flagged or leeches or stuck or any("unreadable_front" in c["missing"] for c in incomplete)
        ),
    }


def format_signals_line(signals: Optional[dict[str, Any]]) -> Optional[str]:
    """One-line mentor digest for `map --verbose` / `resume` / `next`."""
    if not signals or not (signals["total_active"] or signals["known_seeds_count"]):
        return None
    parts = [f"{signals['total_active']} active", f"{signals['due_count']} due"]
    if signals["flagged"]:
        parts.append(f"{len(signals['flagged'])} flagged")
    if signals["leeches"]:
        parts.append(f"{len(signals['leeches'])} leeches")
    if signals["retire_candidates"]:
        parts.append(f"{len(signals['retire_candidates'])} retire-ready")
    if signals.get("intraday_stuck"):
        parts.append(f"{len(signals['intraday_stuck'])} stuck today (see cards inbox)")
    line = "Cards: " + " | ".join(parts)
    if signals["triage_recommended"]:
        line += f"  [CARD_TRIAGE: run './tutor cards inbox <slug>' to inspect {', '.join(triage_card_ids(signals))}]"
    return line
