"""Time-boxed cross-course daily review queue, sibling filtering, and 30-day retention stats."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from ..models import parse_utc_iso
from ..storage import SessionStore
from .fsrs import RATING_AGAIN, RATING_GOOD, MemoryState, retrievability, schedule_review, study_day_key
from .models import Card, CardDeck
from .store import CardStore, is_buried_on_day

DEFAULT_DAILY_CAP = 20
DEFAULT_NEW_CAP = 8
MIN_RETENTION_SAMPLES = 10
LEARN_AHEAD_MINUTES = 20
INTRADAY_FAIL_LIMIT = 2
OVERDUE_DEBT_SECONDS = 86400
REENTRY_GAP_DAYS = 5
REENTRY_DAILY_CAP = 12
COLLAPSE_WINDOW = 5
COLLAPSE_MIN_HITS = 4
COLLAPSE_FAST_MS = 1500
FORECAST_DAYS = 30


def is_card_eligible_now(card: Card, now_dt: datetime, today_key: str, *, allow_learn_ahead: bool = True) -> bool:
    """Return True if an active card is unburied and due now (optionally including learn-ahead for intraday steps)."""
    if card.status != "active" or _is_buried_today(card, today_key):
        return False
    if allow_learn_ahead and card.fsrs_state in ("learning", "relearning"):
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


def _entry_day(entry: dict[str, Any]) -> str:
    ts = parse_utc_iso(entry.get("ts"))
    return study_day_key(ts) if ts is not None else ""


def _counts_toward_budget(entry: dict[str, Any]) -> bool:
    return entry.get("fsrs_state_before") not in ("learning", "relearning")


def intraday_stuck_cards(deck: CardDeck, reviews: list[dict[str, Any]], today_key: str) -> list[Card]:
    """Return ungraduated cards failed often enough today to be paused until tomorrow."""
    fails = Counter(
        e.get("card_id") for e in reviews if e.get("rating") == RATING_AGAIN and _entry_day(e) == today_key
    )
    return [
        c
        for c in deck.active_cards()
        if c.fsrs_state in ("learning", "relearning") and fails[c.id] >= INTRADAY_FAIL_LIMIT
    ]


def due_cards_now(cards: list[Card], now_dt: datetime, today_key: str) -> list[Card]:
    """Return sibling-deduped strictly-due cards, falling back to learn-ahead only when none are due."""
    strict = [c for c in cards if is_card_eligible_now(c, now_dt, today_key, allow_learn_ahead=False)]
    return dedupe_due_siblings(strict or [c for c in cards if is_card_eligible_now(c, now_dt, today_key)], now_dt)


def _est_seconds_for_card(card: Card) -> int:
    if card.kind in ("audio_listen", "audio_produce", "tone_pair"):
        return 30
    if card.kind == "contrast":
        return 25
    return 18


def _is_buried_today(card: Card, today_key: str) -> bool:
    return is_buried_on_day(card.buried_until, today_key)


def _is_overdue_debt(card: Card, now_dt: datetime, today_key: str) -> bool:
    if card.status != "active" or card.fsrs_state != "review" or _is_buried_today(card, today_key):
        return False
    due_dt = parse_utc_iso(card.due_at)
    return due_dt is not None and (now_dt - due_dt).total_seconds() >= OVERDUE_DEBT_SECONDS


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
    passed = 0
    total = 0
    for slug in slugs:
        for entry in card_store.read_effective_revlog(slug):
            ts = parse_utc_iso(entry.get("ts"))
            if ts is None or ts < cutoff:
                continue
            # Exclude new and intraday learning/relearning steps (mature review recall only)
            state_before = entry.get("fsrs_state_before")
            if state_before is not None:
                if state_before != "review":
                    continue
            elif float(entry.get("stability_before") or 0.0) <= 0.0:
                continue
            total += 1
            if entry["rating"] >= 2:
                passed += 1
    if total < MIN_RETENTION_SAMPLES:
        return None, total
    return round(passed / total, 4), total


def pass_rate_window(
    card_store: CardStore,
    slug: str,
    *,
    days: int = 14,
    now: Optional[datetime] = None,
) -> tuple[Optional[float], int]:
    """Return (pass_rate, sample_count) over every non-undone review in the trailing window."""
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    ratings = [
        e["rating"]
        for e in card_store.read_effective_revlog(slug)
        if (ts := parse_utc_iso(e.get("ts"))) is not None and ts >= cutoff
    ]
    if not ratings:
        return None, 0
    return round(sum(r > RATING_AGAIN for r in ratings) / len(ratings), 4), len(ratings)


def _projected_reviews(state: MemoryState, due_dt: datetime, now_dt: datetime, desired_retention: float) -> int:
    """Count reviews within the forecast horizon assuming every recall is Good."""
    end = now_dt + timedelta(days=FORECAST_DAYS)
    at = max(due_dt, now_dt)
    count = 0
    while at < end:
        out = schedule_review(state, RATING_GOOD, now=at, desired_retention=desired_retention)
        state = MemoryState(
            out.fsrs_state, out.stability, out.difficulty, out.reps, out.lapses, at, out.scheduled_days
        )
        at = out.due_at
        count += 1
    return count


def forecast_daily_load(
    deck: CardDeck,
    *,
    new_per_day: Optional[int] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Estimate uncapped daily reviews and minutes after 30 days at a steady new-card pace."""
    now_dt = now or datetime.now(timezone.utc)
    new_rate = max(0, deck.new_cap if new_per_day is None else new_per_day)
    retention = deck.desired_retention
    active = deck.active_cards()
    in_review = [c for c in active if c.fsrs_state != "new"]
    existing = sum(
        _projected_reviews(c.memory_state(), parse_utc_iso(c.due_at) or now_dt, now_dt, retention) for c in in_review
    )
    fresh = MemoryState("new", 0.0, 5.0, 0, 0, None)
    per_new_card = _projected_reviews(fresh, now_dt, now_dt, retention) if new_rate else 0
    # Each lapse costs roughly one extra same-day retry.
    reviews = (existing / FORECAST_DAYS + new_rate * per_new_card) * (2.0 - retention)
    avg_seconds = sum(_est_seconds_for_card(c) for c in active) / len(active) if active else 18.0
    minutes = reviews * avg_seconds / 60.0
    return {
        "horizon_days": FORECAST_DAYS,
        "desired_retention": retention,
        "new_per_day": new_rate,
        "active_review_cards": len(in_review),
        "reviews_per_day": round(reviews, 1),
        "minutes_per_day": round(minutes, 1),
        "exceeds_daily_cap": reviews > deck.daily_cap,
        "exceeds_minutes_cap": minutes > deck.daily_minutes_cap,
    }


def _is_reentry(reviews: list[dict[str, Any]], today_key: str) -> bool:
    """True when the latest review before today was at least REENTRY_GAP_DAYS study days ago."""
    last_day = max((day for e in reviews if (day := _entry_day(e)) and day < today_key), default=None)
    return last_day is not None and (date.fromisoformat(today_key) - date.fromisoformat(last_day)).days >= REENTRY_GAP_DAYS


def _is_collapsing(today_reviews: list[dict[str, Any]]) -> bool:
    """True when the latest reviews are mostly reflexive sub-1.5s failures."""
    recent = sorted(today_reviews, key=lambda e: e["ts"])[-COLLAPSE_WINDOW:]
    return (
        len(recent) >= COLLAPSE_WINDOW
        and sum(e["rating"] == RATING_AGAIN and 0 < int(e.get("ms") or 0) < COLLAPSE_FAST_MS for e in recent)
        >= COLLAPSE_MIN_HITS
    )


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
    daily_cap: Optional[int] = None,
    new_cap: Optional[int] = None,
    include_overflow: bool = False,
    ignore_collapse_guard: bool = False,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Assemble a calm, time-boxed review queue across one or all courses.

    Caps are daily budgets: reviews already logged today are subtracted. When omitted they come
    from the selected course's deck, or the global defaults for the cross-course queue.
    """
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    today_key = study_day_key(now_dt)
    excluded = set(exclude_slugs or ())

    card_store = CardStore(state_dir)
    session_store = SessionStore(state_dir)
    all_slugs = card_store.list_slugs()
    select_all = course_slug in (None, "", "all")
    target_slugs = all_slugs if select_all else [course_slug]

    courses_meta: list[dict[str, Any]] = []
    subskill_names: dict[tuple[str, str], str] = {}
    course_topics: dict[str, str] = {}
    candidates: list[Card] = []
    stuck_ids: list[str] = []
    target_reviews: list[dict[str, Any]] = []
    today_reviews: list[dict[str, Any]] = []
    course_budgets: dict[str, tuple[int, int]] = {}  # slug -> (cards, new cards) left today, across-course view only
    timed_reviews: list[dict[str, Any]] = []  # today's reviews minus tone_pair (legitimately fast)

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
        reviews = card_store.read_effective_revlog(slug)
        stuck = {c.id for c in intraday_stuck_cards(deck, reviews, today_key)}
        available = [c for c in active if c.id not in stuck and not deck.is_staged(c)]
        due_cards = due_cards_now(available, now_dt, today_key)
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
        if slug not in target_slugs:
            continue
        # A skipped course still spent today's budget, so its reviews count even though its cards don't.
        target_reviews.extend(reviews)
        todays = [e for e in reviews if _entry_day(e) == today_key]
        today_reviews.extend(todays)
        tone_pair_ids = {c.id for c in deck.cards if c.kind == "tone_pair"}
        timed_reviews.extend(e for e in todays if e.get("card_id") not in tone_pair_ids)
        if not select_all:
            daily_cap = deck.daily_cap if daily_cap is None else daily_cap
            new_cap = deck.new_cap if new_cap is None else new_cap
        else:
            has_debt = any(_is_overdue_debt(c, now_dt, today_key) for c in available)
            new_today = sum(e.get("fsrs_state_before") == "new" for e in todays)
            course_budgets[slug] = (
                max(0, deck.daily_cap - sum(_counts_toward_budget(e) for e in todays)),
                0 if has_debt else max(0, deck.new_cap - new_today),
            )
        if not (select_all and slug in excluded):
            candidates.extend(available)
            stuck_ids.extend(sorted(stuck))

    daily_cap = DEFAULT_DAILY_CAP if daily_cap is None else daily_cap
    new_cap = DEFAULT_NEW_CAP if new_cap is None else new_cap
    completed_today = len(today_reviews)
    spent_today = sum(_counts_toward_budget(e) for e in today_reviews)
    completed_new_today = sum(e.get("fsrs_state_before") == "new" for e in today_reviews)
    has_non_new_due = any(c.fsrs_state != "new" and is_card_eligible_now(c, now_dt, today_key) for c in candidates)
    has_non_new_done_today = completed_today > completed_new_today
    reentry_mode = _is_reentry(target_reviews, today_key) and (has_non_new_due or has_non_new_done_today)
    if reentry_mode:
        daily_cap = min(daily_cap, REENTRY_DAILY_CAP)
        new_cap = 0
        candidates = [c for c in candidates if c.fsrs_state != "new"]
    remaining_total = max(0, daily_cap - spent_today)
    remaining_new = max(0, new_cap - completed_new_today)
    if not select_all and any(_is_overdue_debt(c, now_dt, today_key) for c in candidates):
        remaining_new = 0

    def select(due: list[Card]) -> list[Card]:
        # Reviews first so new cards never crowd them out
        ordered = sorted(due, key=lambda c: c.fsrs_state == "new")
        if include_overflow:
            return ordered
        left = {None: (remaining_total, remaining_new), **course_budgets}
        picked: list[Card] = []
        for card in ordered:
            if card.fsrs_state in ("learning", "relearning"):
                picked.append(card)
                continue
            is_new = card.fsrs_state == "new"
            keys = [k for k in (None, card.slug) if k in left]
            if all(left[k][0] > 0 and (left[k][1] > 0 or not is_new) for k in keys):
                picked.append(card)
                left.update({k: (left[k][0] - 1, left[k][1] - is_new) for k in keys})
        return picked

    due_pool = dedupe_due_siblings(
        [c for c in candidates if is_card_eligible_now(c, now_dt, today_key, allow_learn_ahead=False)], now_dt
    )
    selected = select(due_pool)
    if not selected:
        # Nothing strictly due can be served now, so allow learn-ahead retries
        due_pool = dedupe_due_siblings([c for c in candidates if is_card_eligible_now(c, now_dt, today_key)], now_dt)
        selected = select(due_pool)

    selected = _interleave_by_course_and_subskill(selected)
    total_due = len(due_pool)
    overflow_available = max(0, total_due - len(selected))

    est_seconds = sum(_est_seconds_for_card(c) for c in selected)
    est_minutes = 0 if not selected else max(1, round(est_seconds / 60.0))
    overflow_cards = [c for c in due_pool if c not in selected]
    overflow_minutes = 0 if not overflow_cards else max(1, round(sum(_est_seconds_for_card(c) for c in overflow_cards) / 60.0))

    retention_30d, retention_samples = compute_retention_30d(card_store, target_slugs, now_dt)

    return {
        "courses": courses_meta,
        "selected_course": "all" if select_all else course_slug,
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
        "completed_today": completed_today,
        "completed_new_today": completed_new_today,
        "reentry_mode": reentry_mode,
        "collapse_guard": not ignore_collapse_guard and _is_collapsing(timed_reviews),
        "intraday_stuck": len(stuck_ids),
        "intraday_stuck_ids": stuck_ids,
    }
