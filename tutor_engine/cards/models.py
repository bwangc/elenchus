"""Data models for Elenchus dynamic flashcards and review logs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from ..models import parse_utc_iso, utc_now_iso
from .fsrs import MemoryState

CARD_KINDS = (
    "basic",
    "cloze",
    "contrast",
    "audio_listen",
    "audio_produce",
    "tone_pair",
)

CARD_STATUSES = ("active", "suspended", "retired")
FSRS_STATES = ("new", "learning", "review", "relearning")

# Retirement heuristic defaults (advisory — tutor explicitly retires)
RETIRE_MIN_STABILITY_DAYS = 180.0
RETIRE_MIN_SUBSKILL_LEVEL = 4


@dataclass
class Card:
    id: str
    slug: str
    kind: str  # basic | cloze | contrast | audio_listen | audio_produce | tone_pair
    front: str
    back: str
    created_at: str
    updated_at: str
    subskill_id: Optional[str] = None
    subskill_unlinked: bool = False
    facet_id: Optional[str] = None
    misconception_id: Optional[str] = None
    sibling_group: Optional[str] = None
    hint: str = ""
    explanation: str = ""
    tags: list[str] = field(default_factory=list)
    # Optional structured payloads for contrast / audio / Mandarin cards
    contrast: Optional[dict[str, str]] = None
    audio: Optional[dict[str, Any]] = None
    # Dynamic lifecycle & agent surgery
    status: str = "active"  # active | suspended | retired
    created_turn: int = 0
    origin_wrong_answer: str = ""
    revisions: list[dict[str, Any]] = field(default_factory=list)
    retired_at: Optional[str] = None
    retired_reason: str = ""
    superseded_by: Optional[str] = None
    flag: Optional[dict[str, Any]] = None  # {"flagged_at": ..., "note": ..., "resolved": False}
    leech: bool = False
    leech_diagnosed_at: Optional[str] = None
    recent_mistakes: list[dict[str, Any]] = field(default_factory=list)
    # FSRS-6 scheduling state
    fsrs_state: str = "new"  # new | learning | review | relearning
    stability: float = 0.0
    difficulty: float = 5.0
    due_at: str = ""
    last_review_at: Optional[str] = None
    scheduled_days: float = 0.0
    reps: int = 0
    lapses: int = 0
    last_chat_credit_turn: Optional[int] = None
    buried_until: Optional[str] = None  # YYYY-MM-DD local date
    anchor: str = ""  # timeframe cue shown with the prompt, e.g. "↧ 昨天 ↧"
    wave: Optional[int] = None

    def memory_state(self) -> MemoryState:
        return MemoryState(
            fsrs_state=self.fsrs_state,
            stability=self.stability,
            difficulty=self.difficulty,
            reps=self.reps,
            lapses=self.lapses,
            last_review_at=parse_utc_iso(self.last_review_at),
            scheduled_days=self.scheduled_days,
        )

    def is_flagged(self) -> bool:
        return bool(self.flag and not self.flag.get("resolved", False))

    def is_due(self, now: Optional[datetime] = None) -> bool:
        if self.status != "active":
            return False
        now_dt = now or datetime.now(timezone.utc)
        if not self.due_at:
            return True
        due_dt = parse_utc_iso(self.due_at)
        if due_dt is None:
            return True
        return due_dt <= now_dt

    def is_blind_audio(self) -> bool:
        return self.kind in ("audio_listen", "tone_pair")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Card":
        known = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in data.items() if k in known}
        return cls(**filtered)


@dataclass
class CardDeck:
    slug: str
    created_at: str
    updated_at: str
    desired_retention: float = 0.90
    next_card_num: int = 1
    cards: list[Card] = field(default_factory=list)
    last_undo: Optional[dict[str, Any]] = None
    last_speak_turn: Optional[int] = None
    last_speak_at: Optional[str] = None
    daily_cap: int = 20
    new_cap: int = 8
    daily_minutes_cap: int = 8
    active_wave: int = 1
    default_lang: str = ""
    script_policy: str = ""
    known_seeds: list[dict[str, Any]] = field(default_factory=list)
    scenes: list[dict[str, Any]] = field(default_factory=list)
    _loaded_digest: Optional[bytes] = field(default=None, init=False, repr=False, compare=False)

    def get_card(self, card_id: str) -> Card:
        for card in self.cards:
            if card.id == card_id:
                return card
        raise KeyError(f"Unknown card '{card_id}' in course '{self.slug}'.")

    def active_cards(self) -> list[Card]:
        return [c for c in self.cards if c.status == "active"]

    def is_staged(self, card: Card) -> bool:
        """True when a card belongs to a curriculum wave the learner has not reached yet."""
        return card.wave is not None and card.wave > self.active_wave

    def allocate_id(self) -> str:
        existing = {c.id for c in self.cards}
        while f"c-{self.next_card_num:03d}" in existing:
            self.next_card_num += 1
        cid = f"c-{self.next_card_num:03d}"
        self.next_card_num += 1
        return cid

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "desired_retention": self.desired_retention,
            "next_card_num": self.next_card_num,
            "cards": [c.to_dict() for c in self.cards],
            "last_undo": self.last_undo,
            "last_speak_turn": self.last_speak_turn,
            "last_speak_at": self.last_speak_at,
            "daily_cap": self.daily_cap,
            "new_cap": self.new_cap,
            "daily_minutes_cap": self.daily_minutes_cap,
            "active_wave": self.active_wave,
            "default_lang": self.default_lang,
            "script_policy": self.script_policy,
            "known_seeds": self.known_seeds,
            "scenes": self.scenes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CardDeck":
        now = utc_now_iso()
        cards = [Card.from_dict(c) for c in data.get("cards", [])]
        return cls(
            slug=data["slug"],
            created_at=data.get("created_at", now),
            updated_at=data.get("updated_at", now),
            desired_retention=float(data.get("desired_retention", 0.90)),
            next_card_num=int(data.get("next_card_num", len(cards) + 1)),
            cards=cards,
            last_undo=data.get("last_undo"),
            last_speak_turn=data.get("last_speak_turn"),
            last_speak_at=data.get("last_speak_at"),
            daily_cap=int(data.get("daily_cap", 20)),
            new_cap=int(data.get("new_cap", 8)),
            daily_minutes_cap=int(data.get("daily_minutes_cap", 8)),
            active_wave=int(data.get("active_wave", 1)),
            default_lang=str(data.get("default_lang") or ""),
            script_policy=str(data.get("script_policy") or ""),
            known_seeds=list(data.get("known_seeds") or []),
            scenes=list(data.get("scenes") or []),
        )
