"""Atomic per-course flashcard persistence, append-only revlog, and dynamic card lifecycle."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from ..files import atomic_write, exclusive_lock
from ..models import Session, parse_utc_iso, utc_now_iso
from ..storage import DEFAULT_STATE_DIR, sanitize_slug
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


def _validate_card_payload(
    *,
    kind: str,
    front: str,
    contrast: Optional[dict[str, str]],
    audio: Optional[dict[str, Any]],
) -> None:
    if kind not in CARD_KINDS:
        raise ValueError(f"Invalid card kind '{kind}'. Must be one of {CARD_KINDS}.")
    if kind == "cloze" and not CLOZE_SPAN_RE.search(front) and "___" not in front:
        raise ValueError("Cloze cards must include a valid '{{c1::...}}' span or '___' blank in --front.")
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
                return CardDeck(slug=clean, created_at=now, updated_at=now)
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

    def append_revlog(self, slug: str, entry: dict[str, Any]) -> None:
        clean = sanitize_slug(slug)
        path = self.revlog_path(clean)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()

    def read_revlog(self, slug: str) -> list[dict[str, Any]]:
        clean = sanitize_slug(slug)
        path = self.revlog_path(clean)
        if not path.exists():
            return []
        entries: list[dict[str, Any]] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
        return entries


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
    now: Optional[datetime] = None,
) -> Card:
    _validate_card_payload(kind=kind, front=front, contrast=contrast, audio=audio)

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
        due_at=now_iso,
    )
    deck.cards.append(card)
    return card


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
    now: Optional[datetime] = None,
) -> Card:
    if not reason or not reason.strip():
        raise ValueError("Editing a card requires a non-empty --reason for revision history.")
    card = deck.get_card(card_id)
    next_front = front.strip() if front is not None else card.front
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
    )

    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    card.revisions.append(
        {
            "at": now_iso,
            "reason": reason.strip(),
            "prev_front": card.front,
            "prev_back": card.back,
        }
    )
    if front is not None:
        card.front = next_front
    if back is not None:
        card.back = back.strip()
    if hint is not None:
        card.hint = hint.strip()
    if explanation is not None:
        card.explanation = explanation.strip()
    if audio_patch:
        card.audio = next_audio
    if contrast_patch:
        card.contrast = next_contrast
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
    now: Optional[datetime] = None,
) -> tuple[Card, list[Card]]:
    """Atomically retire an overloaded card and replace it with 2+ focused child cards."""
    if len(children) < 2:
        raise ValueError("Splitting a card requires at least 2 child specs.")
    if not reason or not reason.strip():
        raise ValueError("Splitting a card requires a non-empty --reason.")
    parent = deck.get_card(card_id)
    now_dt = now or datetime.now(timezone.utc)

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
            else:
                child_kind = "basic"
        _validate_card_payload(
            kind=child_kind,
            front=str(spec.get("front") or ""),
            contrast=spec.get("contrast"),
            audio=spec.get("audio"),
        )
        resolved_specs.append({**spec, "kind": child_kind})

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
            sibling_group=spec.get("sibling_group"),
            hint=spec.get("hint", ""),
            explanation=spec.get("explanation", ""),
            tags=list(parent.tags),
            audio=spec.get("audio"),
            contrast=spec.get("contrast"),
            origin_wrong_answer=parent.origin_wrong_answer,
            created_turn=parent.created_turn,
            now=now_dt,
        )
        created.append(child)
    child_ids = ",".join(c.id for c in created)
    retire_card(deck, card_id, reason=f"split: {reason.strip()}", superseded_by=child_ids, now=now_dt)
    if parent.flag:
        parent.flag["resolved"] = True
    parent.leech = False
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

    # Bury active siblings for the rest of today's study day so listening doesn't spoil production
    if card.sibling_group:
        for sib in deck.cards:
            if sib.id != card.id and sib.status == "active" and sib.sibling_group == card.sibling_group:
                buried_siblings.append((sib.id, sib.buried_until))
                sib.buried_until = today_key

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
    note: str = "",
    now: Optional[datetime] = None,
) -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Grant Good-equivalent FSRS credit when learner produces an item cold in Socratic chat.

    Enforces anti-parroting: refuses credit if the parent subskill was just explained
    within 2 turns, or if the card was already credited within the last 2 turns.
    """
    card = deck.get_card(card_id)
    if card.status != "active":
        return False, f"Card '{card_id}' is '{card.status}', cannot credit.", None

    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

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


def undo_last_review(deck: CardDeck) -> Optional[dict[str, Any]]:
    """Atomically revert the most recent review on this deck."""
    snap = deck.last_undo
    if not snap:
        return None
    card_id = snap["card_id"]
    restored = Card.from_dict(snap["card_before"])
    for idx, existing in enumerate(deck.cards):
        if existing.id == card_id:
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
