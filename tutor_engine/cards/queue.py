"""Time-boxed cross-course daily review queue, sibling filtering, and 30-day retention stats."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ..models import parse_utc_iso
from ..storage import SessionStore
from .fsrs import retrievability, study_day_key
from .models import Card
from .store import CardStore

DEFAULT_DAILY_CAP = 20
DEFAULT_NEW_CAP = 8
MIN_RETENTION_SAMPLES = 10
LEARN_AHEAD_MINUTES = 20


def is_card_eligible_now(card: Card, now_dt: datetime, today_key: str) -> bool:
    """Return True if an active card is unburied and due now (including learn-ahead for intraday steps)."""
    if card.status != "active" or _is_buried_today(card, today_key):
        return False
    if card.fsrs_state in ("learning", "relearning"):
        return card.is_due(now_dt + timedelta(minutes=LEARN_AHEAD_MINUTES))
    return card.is_due(now_dt)


def dedupe_due_siblings(cards: list[Card], now_dt: datetime) -> list[Card]:
    """Sort by urgency and keep only the highest-priority card per (slug, sibling_group)."""
    ordered = sorted(cards, key=lambda c: _card_urgency(c, now_dt))
    seen: set[tuple[str, str]] = set()
    out: list[Card] = []
    for card in ordered:
        if card.sibling_group:
            key = (card.slug, card.sibling_group)
            if key in seen:
                continue
            seen.add(key)
        out.append(card)
    return out


def _est_seconds_for_card(card: Card) -> int:
    if card.kind in ("audio_listen", "audio_produce", "tone_pair"):
        return 30
    if card.kind == "contrast":
        return 25
    return 18


def _is_buried_today(card: Card, today_key: str) -> bool:
    return bool(card.buried_until and card.buried_until >= today_key)


def _card_urgency(card: Card, now_dt: datetime) -> tuple[int, float, float]:
    """Sort key: intraday learning first, then lowest retrievability / most overdue reviews, then new."""
    if card.fsrs_state in ("learning", "relearning"):
        due_dt = parse_utc_iso(card.due_at) or now_dt
        return (0, (due_dt - now_dt).total_seconds(), 0.0)
    if card.fsrs_state == "review":
        last_dt = parse_utc_iso(card.last_review_at) or now_dt
        elapsed = max(0.0, (now_dt - last_dt).total_seconds() / 86400.0)
        r_now = retrievability(elapsed, max(card.stability, 0.05))
        return (1, r_now, -elapsed)
    # New cards last
    return (2, float(card.created_turn), 0.0)


def compute_retention_30d(card_store: CardStore, slugs: list[str], now_dt: datetime) -> tuple[Optional[float], int]:
    """Compute trailing 30-day review recall rate (excluding learning/new/undone entries)."""
    cutoff = now_dt - timedelta(days=30)
    # Track undone card timestamps conservatively by cancelling matching prior review on same card
    passed = 0
    total = 0
    for slug in slugs:
        entries = card_store.read_revlog(slug)
        kept: list[dict[str, Any]] = []
        for entry in entries:
            if entry.get("undone"):
                cid = entry.get("card_id")
                for idx in range(len(kept) - 1, -1, -1):
                    if kept[idx].get("card_id") == cid:
                        kept.pop(idx)
                        break
                continue
            kept.append(entry)
        for entry in kept:
            ts = parse_utc_iso(entry.get("ts"))
            if ts is None or ts < cutoff:
                continue
            if entry.get("source") == "undo":
                continue
            # Exclude new and intraday learning/relearning steps (mature review recall only)
            state_before = entry.get("fsrs_state_before")
            if state_before is not None:
                if state_before != "review":
                    continue
            elif float(entry.get("stability_before") or 0.0) <= 0.0:
                continue
            rating = entry.get("rating")
            if rating not in (1, 2, 3, 4):
                continue
            total += 1
            if rating >= 2:
                passed += 1
    if total < MIN_RETENTION_SAMPLES:
        return None, total
    return round(passed / total, 4), total


def _interleave_by_course_and_subskill(cards: list[Card]) -> list[Card]:
    """Gently spread cards from the same course/subskill without destroying learning priority."""
    learning = [c for c in cards if c.fsrs_state in ("learning", "relearning")]
    rest = [c for c in cards if c.fsrs_state not in ("learning", "relearning")]
    if len(rest) <= 2:
        return learning + rest

    ordered: list[Card] = []
    pool = list(rest)
    while pool:
        last_key = (ordered[-1].slug, ordered[-1].subskill_id) if ordered else None
        pick_idx = 0
        if last_key is not None:
            for idx, cand in enumerate(pool):
                if (cand.slug, cand.subskill_id) != last_key:
                    pick_idx = idx
                    break
        ordered.append(pool.pop(pick_idx))
    return learning + ordered


def build_daily_queue(
    state_dir: Path | str,
    *,
    course_slug: Optional[str] = None,
    exclude_slugs: Optional[set[str]] = None,
    daily_cap: int = DEFAULT_DAILY_CAP,
    new_cap: int = DEFAULT_NEW_CAP,
    include_overflow: bool = False,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Assemble a calm, time-boxed review queue across one or all courses."""
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today_key = study_day_key(now_dt)
    excluded = set(exclude_slugs or ())

    card_store = CardStore(state_dir)
    session_store = SessionStore(state_dir)
    all_slugs = card_store.list_slugs()

    courses_meta: list[dict[str, Any]] = []
    subskill_names: dict[tuple[str, str], str] = {}
    course_topics: dict[str, str] = {}
    all_due_for_selection: list[Card] = []

    for slug in all_slugs:
        session = None
        topic = slug
        try:
            session = session_store.load(slug)
            topic = session.topic
            for s in session.subskills:
                subskill_names[(slug, s.id)] = s.name
        except (FileNotFoundError, ValueError):
            pass
        course_topics[slug] = topic
        try:
            deck = card_store.load(slug, session=session)
        except (FileNotFoundError, ValueError):
            continue

        active = deck.active_cards()
        raw_due = [c for c in active if is_card_eligible_now(c, now_dt, today_key)]
        due_cards = dedupe_due_siblings(raw_due, now_dt)
        courses_meta.append(
            {
                "slug": slug,
                "topic": topic,
                "due_count": len(due_cards),
                "total_active": len(active),
                "flagged_count": sum(1 for c in active if c.is_flagged()),
                "leech_count": sum(1 for c in active if c.leech),
            }
        )
        if course_slug in (None, "", "all"):
            if slug not in excluded:
                all_due_for_selection.extend(due_cards)
        elif course_slug == slug:
            all_due_for_selection.extend(due_cards)

    deduped_due = dedupe_due_siblings(all_due_for_selection, now_dt)

    # Separate learning/review from new so new cards don't crowd out due reviews
    non_new = [c for c in deduped_due if c.fsrs_state != "new"]
    new_cards = [c for c in deduped_due if c.fsrs_state == "new"]

    if include_overflow:
        selected = non_new + new_cards
    else:
        capped_non_new = non_new[:daily_cap]
        remaining_slots = max(0, daily_cap - len(capped_non_new))
        capped_new = new_cards[: min(new_cap, remaining_slots)]
        selected = capped_non_new + capped_new

    selected = _interleave_by_course_and_subskill(selected)
    total_due = len(deduped_due)
    overflow_available = max(0, total_due - len(selected))

    est_seconds = sum(_est_seconds_for_card(c) for c in selected)
    est_minutes = 0 if not selected else max(1, round(est_seconds / 60.0))
    overflow_cards = [c for c in (non_new + new_cards) if c not in selected]
    overflow_minutes = 0 if not overflow_cards else max(1, round(sum(_est_seconds_for_card(c) for c in overflow_cards) / 60.0))

    target_slugs = all_slugs if course_slug in (None, "", "all") else [course_slug]
    retention_30d, retention_samples = compute_retention_30d(card_store, target_slugs, now_dt)

    return {
        "courses": courses_meta,
        "selected_course": "all" if course_slug in (None, "", "all") else course_slug,
        "course_topics": course_topics,
        "subskill_names": subskill_names,
        "cards": selected,
        "total_due": total_due,
        "capped_count": len(selected),
        "overflow_available": overflow_available,
        "overflow_minutes": overflow_minutes,
        "est_minutes": est_minutes,
        "retention_30d": retention_30d,
        "retention_samples": retention_samples,
    }
