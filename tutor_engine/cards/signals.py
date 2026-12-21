"""Read-only card signals surfaced to Elenchus's mentor advisor and verbose status.

HARD INVARIANT: Cards NEVER mutate Session subskill levels or count as promotion evidence.
This module strictly reads `state/<slug>-cards.json` and returns advisory mentor signals.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..models import Session
from .fsrs import study_day_key
from .models import RETIRE_MIN_STABILITY_DAYS, RETIRE_MIN_SUBSKILL_LEVEL, Card
from .queue import dedupe_due_siblings, is_card_eligible_now
from .store import CardStore


def card_summary(card: Card) -> dict[str, Any]:
    return {
        "id": card.id,
        "kind": card.kind,
        "subskill_id": card.subskill_id,
        "subskill_unlinked": card.subskill_unlinked,
        "front": card.front[:100],
        "lapses": card.lapses,
        "stability": round(card.stability, 1),
        "leech": card.leech,
        "flagged": card.is_flagged(),
        "flag_note": (card.flag or {}).get("note", "") if card.is_flagged() else "",
        "recent_mistakes": card.recent_mistakes[-3:],
    }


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
    if not active:
        return None

    sub_by_id = {s.id: s for s in session.subskills}
    due = dedupe_due_siblings([c for c in active if is_card_eligible_now(c, now_dt, today_key)], now_dt)
    flagged = [c for c in active if c.is_flagged()]
    leeches = [c for c in active if c.leech]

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
        for c in active
        if c.subskill_id == focus_id or (focus_id is None and c.subskill_id in active_branch_ids)
    ]
    if not seed_pool:
        seed_pool = [c for c in active if c.subskill_id in active_branch_ids]
    seed_pool.sort(key=lambda c: (not c.leech, not c.is_due(now_dt), -c.lapses, -c.difficulty))
    context_seeds = seed_pool[:4]

    # Known-chunk inventory (<= 30 active practiced items) so language clips stay at ~95% known vocab
    known_chunks: list[str] = []
    seen_chunks: set[str] = set()
    for c in sorted(active, key=lambda item: (-item.stability, -item.reps)):
        if c.reps < 1 and c.stability < 1.0:
            continue
        label = ""
        if c.audio and (c.audio.get("hanzi") or c.audio.get("text")):
            hz = str(c.audio.get("hanzi") or c.audio.get("text") or "").strip()
            py = str(c.audio.get("pinyin") or "").strip()
            label = f"{hz} ({py})" if py and hz else (hz or py)
        else:
            label = c.front[:40].strip()
        if label and label not in seen_chunks:
            seen_chunks.add(label)
            known_chunks.append(label)
        if len(known_chunks) >= 30:
            break

    return {
        "total_active": len(active),
        "due_count": len(due),
        "flagged": [card_summary(c) for c in flagged],
        "leeches": [card_summary(c) for c in leeches],
        "retire_candidates": [card_summary(c) for c in retire_candidates],
        "context_seeds": [card_summary(c) for c in context_seeds],
        "known_chunks": known_chunks,
        "last_speak_turn": deck.last_speak_turn,
        "last_speak_at": deck.last_speak_at,
        "triage_recommended": bool(flagged or leeches),
    }


def format_signals_line(signals: Optional[dict[str, Any]]) -> Optional[str]:
    """One-line mentor digest for `map --verbose` / `resume` / `next`."""
    if not signals:
        return None
    parts = [f"{signals['total_active']} active", f"{signals['due_count']} due"]
    if signals["flagged"]:
        parts.append(f"{len(signals['flagged'])} flagged")
    if signals["leeches"]:
        parts.append(f"{len(signals['leeches'])} leeches")
    if signals["retire_candidates"]:
        parts.append(f"{len(signals['retire_candidates'])} retire-ready")
    line = "Cards: " + " | ".join(parts)
    if signals["triage_recommended"]:
        ids = list(dict.fromkeys(c["id"] for c in (signals["flagged"] + signals["leeches"])))[:4]
        line += f"  [CARD_TRIAGE: run './tutor cards inbox <slug>' to inspect {', '.join(ids)}]"
    return line
