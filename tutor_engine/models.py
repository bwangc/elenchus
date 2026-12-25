"""Data models for the Socratic Tutor state tracker."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import Any, Optional

LEVEL_LABELS: dict[int, str] = {
    0: "unaware",
    1: "heard of it",
    2: "can follow along",
    3: "can do with help",
    4: "can do independently",
    5: "can teach it / handle edge cases",
}

VALID_OUTCOMES = ("pass", "partial", "fail")
VALID_MODES = ("exact", "open")
VALID_OPEN_FLAWS = (
    "factual_error",
    "handwavy_mechanism",
    "missed_counterevidence",
    "miscalibrated",
    "no_crux",
)
VALID_THESIS_STATUSES = ("active", "revised", "abandoned")
VALID_KINDS = (
    "recall",
    "predict",
    "explain",
    "apply",
    "flaw_find",
    "connect",
    "debug",
    "edge_case",
    "adversarial",
    "teach_back",
    "exercise",
    "integrative",
    "steelman",
    "crux",
    "source_critique",
    "synthesis",
)
VALID_RECALL_MODES = ("unprompted", "prompted", "post_explanation", "scaffold")
VALID_DEVIL_ADVOCATE = ("not_tested", "held", "caved")
VALID_DIFFICULTIES = ("easier", "normal", "harder")
VALID_PHASES = ("diagnostic", "teaching", "final_assessment", "completed")

# Kinds that count as using an idea, required for level 4 ("can do independently")
APPLIED_KINDS = set(VALID_KINDS) - {"recall"}

# Expanding spaced-review intervals in days. The first means the next day (see next_day).
DAY_INTERVALS = [0.5, 3, 7, 14, 30]

FAR_FUTURE = datetime.max.replace(tzinfo=timezone.utc)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_utc_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (AttributeError, ValueError):
        return None


def clip(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def to_local(at: datetime) -> datetime:
    """Convert to local time, keeping `at` unchanged if local time falls outside years 1-9999."""
    try:
        return at.astimezone()
    except (OverflowError, ValueError):
        return at


def next_day(at: datetime) -> datetime:
    """The earliest a skill touched at this time can be answered cold: a new local day, 6 hours on."""
    try:
        midnight = datetime.combine(at.astimezone().date() + timedelta(days=1), time.min).astimezone()
        return max(at + timedelta(hours=6), midnight)
    except (OverflowError, ValueError):  # local time falls outside years 1-9999
        return at + timedelta(days=1) if at.year == 1 else max(at, FAR_FUTURE)


def _from_dict(cls: Any, data: dict[str, Any]) -> Any:
    """Load a dataclass while keeping unknown fields from newer versions for round-trip saves."""
    known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__ and not k.startswith("_")}
    obj = cls(**known)
    obj._extra = {k: v for k, v in data.items() if k not in known}
    return obj


def _to_dict(obj: Any) -> dict[str, Any]:
    data = asdict(obj)
    extra = data.pop("_extra", {})
    return {**extra, **data}


@dataclass
class CheckRecord:
    id: str
    turn: int
    timestamp: str
    subskill_id: str
    phase: str
    outcome: str  # pass | partial | fail
    kind: str
    recall: str  # unprompted | prompted | post_explanation | scaffold
    is_review: bool = False
    devil_advocate: str = "not_tested"  # not_tested | held | caved
    flaw: Optional[str] = None  # open-mode structured flaw tag
    facet: Optional[str] = None  # optional competency facet tested
    note: str = ""
    level_before: int = 0
    level_after: int = 0
    auto_adjusted_recall: bool = False
    mixed: str = ""  # "" | cold | repair (cross-course mixed review)
    question: str = ""  # what was asked
    answer: str = ""  # what the learner said, in their words
    rested_days: Optional[float] = None  # days since last checked or explained, 0 on the same day, None on old checks
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CheckRecord":
        # Courses saved by other versions can carry fields this one does not have.
        return _from_dict(cls, data)


@dataclass
class Thesis:
    id: str
    subskill_id: str
    claim: str
    created_at: str
    created_turn: int
    updated_at: str
    confidence: Optional[float] = None
    crux: str = ""
    status: str = "active"  # active | revised | abandoned
    history: list[dict[str, Any]] = field(default_factory=list)
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Thesis":
        return _from_dict(cls, data)


@dataclass
class Misconception:
    id: str
    subskill_id: str
    description: str
    detected_at: str
    detected_turn: int
    status: str = "open"  # open | resolved
    resolved_at: Optional[str] = None
    resolved_turn: Optional[int] = None
    resolution_note: str = ""
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Misconception":
        return _from_dict(cls, data)


@dataclass
class Subskill:
    id: str
    name: str
    short_name: str = ""  # optional punchy card label for knowledge-graph display
    branch: Optional[str] = None
    description: str = ""
    level: int = 0
    diagnostic_level: Optional[int] = None
    # Passing check IDs earned since the most recent level change
    evidence_since_level: list[dict[str, Any]] = field(default_factory=list)
    consecutive_failures: int = 0
    just_explained_turn: Optional[int] = None
    last_checked_turn: Optional[int] = None
    last_checked_at: Optional[str] = None
    last_reviewed_turn: Optional[int] = None
    last_reviewed_at: Optional[str] = None
    review_stage: int = 0  # index into DAY_INTERVALS
    lapses: int = 0
    total_passes: int = 0
    total_partials: int = 0
    total_fails: int = 0
    devil_advocate_held: int = 0
    devil_advocate_caved: int = 0
    notes: list[str] = field(default_factory=list)
    level5_criteria: str = ""
    prereqs: list[str] = field(default_factory=list)  # subskill IDs this subskill depends on
    encompasses: dict[str, float] = field(default_factory=dict)  # optional explicit FIRe weights (0.0-1.0)
    implicit_review_credit: float = 0.0  # FIRe fractional implicit repetition credit accumulated
    upward_penalty: float = 0.0  # FIRe upward failure penalty from failed component skills
    facets: dict[str, str] = field(default_factory=dict)  # facet_id -> description
    covered_facets: list[str] = field(default_factory=list)  # facets passed unprompted
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Subskill":
        return _from_dict(cls, data)


INTEGRATIVE = "*integrative"  # never a valid skill id


@dataclass
class FinalAssessmentState:
    active: bool = False
    started_at: Optional[str] = None
    attempt_number: int = 0
    passed_subskills: list[str] = field(default_factory=list)
    passed_at: dict[str, str] = field(default_factory=dict)  # when each was answered, kept across retakes
    integrative_passed: bool = False
    failed_subskills: list[str] = field(default_factory=list)
    follow_up: str = ""  # a skill id, or INTEGRATIVE, still owed one narrower question after a half-right answer
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FinalAssessmentState":
        return _from_dict(cls, data)


@dataclass
class Session:
    slug: str
    topic: str
    created_at: str
    updated_at: str
    mode: str = "exact"  # exact | open
    embodied: bool = False  # require real-world --kind exercise reps for L3+ and multi-day spread for L4+
    target_level: int = 4  # 4 = independent (default), 5 = full mastery
    phase: str = "diagnostic"  # diagnostic | teaching | final_assessment | completed
    difficulty: str = "normal"  # easier | normal | harder
    turn: int = 0
    active_branch: Optional[str] = None
    branches: dict[str, str] = field(default_factory=dict)  # branch_id -> display name
    branch_short_names: dict[str, str] = field(default_factory=dict)  # branch_id -> punchy pill label
    completed_branches: list[str] = field(default_factory=list)
    external_prereqs: list[str] = field(default_factory=list)
    current_focus: Optional[str] = None
    last_promotion: Optional[dict[str, Any]] = None  # {"id", "from", "to", "turn", "unlocked"}
    graph_artifact: Optional[str] = None  # optional linked HTML artifact path for auto-sync on save
    last_stealth_review_turn: int = 0
    subskills: list[Subskill] = field(default_factory=list)
    diagnostic_log: list[dict[str, Any]] = field(default_factory=list)
    checks: list[CheckRecord] = field(default_factory=list)
    misconceptions: list[Misconception] = field(default_factory=list)
    theses: list[Thesis] = field(default_factory=list)
    overrides: list[dict[str, Any]] = field(default_factory=list)
    final_assessment: FinalAssessmentState = field(default_factory=FinalAssessmentState)
    # The current branch keeps its original on-disk field. Park other attempts here.
    branch_assessments: dict[str, FinalAssessmentState] = field(default_factory=dict)
    review_active: bool = True  # include this course in mixed review
    review_skips: dict[str, str] = field(default_factory=dict)  # "*" or subskill id -> ISO expiry
    explained_at: dict[str, str] = field(default_factory=dict)  # subskill id -> ISO time of last explanation
    # The question the course ends on: {"question", "first", "first_at", "last", "last_at"}
    destination: dict[str, str] = field(default_factory=dict)
    _loaded_digest: Optional[bytes] = field(default=None, init=False, repr=False, compare=False)
    _extra: dict[str, Any] = field(default_factory=dict, init=False, repr=False, compare=False)

    def get_subskill(self, subskill_id: str) -> Subskill:
        for s in self.subskills:
            if s.id == subskill_id:
                return s
        raise KeyError(f"Unknown subskill '{subskill_id}'. Available: {[s.id for s in self.subskills]}")

    def active_subskills(self) -> list[Subskill]:
        if self.active_branch:
            return [s for s in self.subskills if s.branch == self.active_branch]
        return list(self.subskills)

    def overall_pct(self, scope: str = "active") -> int:
        items = self.active_subskills() if scope == "active" else self.subskills
        if not items:
            return 0
        return round(sum(s.level for s in items) / (len(items) * 5) * 100)

    def to_dict(self) -> dict[str, Any]:
        return {
            **copy.deepcopy(self._extra),
            "slug": self.slug,
            "topic": self.topic,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "mode": self.mode,
            "embodied": self.embodied,
            "target_level": self.target_level,
            "phase": self.phase,
            "difficulty": self.difficulty,
            "turn": self.turn,
            "active_branch": self.active_branch,
            "branches": self.branches,
            "branch_short_names": self.branch_short_names,
            "completed_branches": self.completed_branches,
            "external_prereqs": self.external_prereqs,
            "current_focus": self.current_focus,
            "last_promotion": self.last_promotion,
            "graph_artifact": self.graph_artifact,
            "last_stealth_review_turn": self.last_stealth_review_turn,
            "subskills": [s.to_dict() for s in self.subskills],
            "diagnostic_log": self.diagnostic_log,
            "checks": [c.to_dict() for c in self.checks],
            "misconceptions": [m.to_dict() for m in self.misconceptions],
            "theses": [t.to_dict() for t in self.theses],
            "overrides": self.overrides,
            "final_assessment": self.final_assessment.to_dict(),
            "branch_assessments": {bid: fa.to_dict() for bid, fa in self.branch_assessments.items()},
            "review_active": self.review_active,
            "review_skips": self.review_skips,
            "explained_at": self.explained_at,
            "destination": self.destination,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Session":
        session = cls(
            slug=data["slug"],
            topic=data["topic"],
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            mode=data.get("mode", "exact"),
            embodied=data.get("embodied", False),
            target_level=data.get("target_level", 4),
            phase=data.get("phase", "diagnostic"),
            difficulty=data.get("difficulty", "normal"),
            turn=data.get("turn", 0),
            active_branch=data.get("active_branch"),
            branches=data.get("branches", {}),
            branch_short_names=data.get("branch_short_names", {}),
            completed_branches=data.get("completed_branches", []),
            external_prereqs=data.get("external_prereqs", []),
            current_focus=data.get("current_focus"),
            last_promotion=data.get("last_promotion"),
            graph_artifact=data.get("graph_artifact"),
            last_stealth_review_turn=data.get("last_stealth_review_turn", 0),
            subskills=[Subskill.from_dict(s) for s in data.get("subskills", [])],
            diagnostic_log=data.get("diagnostic_log", []),
            checks=[CheckRecord.from_dict(c) for c in data.get("checks", [])],
            misconceptions=[Misconception.from_dict(m) for m in data.get("misconceptions", [])],
            theses=[Thesis.from_dict(t) for t in data.get("theses", [])],
            overrides=data.get("overrides", []),
            final_assessment=FinalAssessmentState.from_dict(data.get("final_assessment", {})),
            branch_assessments={
                bid: FinalAssessmentState.from_dict(fa) for bid, fa in data.get("branch_assessments", {}).items()
            },
            review_active=data.get("review_active", True),
            review_skips=data.get("review_skips", {}),
            explained_at=data.get("explained_at", {}),
            destination=data.get("destination", {}),
        )
        known = {k for k in cls.__dataclass_fields__ if not k.startswith("_")}
        session._extra = {k: v for k, v in data.items() if k not in known}
        return session
