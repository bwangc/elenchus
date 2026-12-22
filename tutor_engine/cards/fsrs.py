"""Canonical FSRS-6 spaced-repetition scheduler (zero external dependencies).

Implements the open-spaced-repetition FSRS-6 DSR model (21 parameters, trainable
forgetting-curve decay w[20], same-day short-term stability w[17..19], linear-damped
difficulty with mean reversion) plus Anki-style 3-band interval fuzzing and leech
cadence detection.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

# Canonical FSRS-6 default parameters (open-spaced-repetition / fsrs-rs 6.x)
FSRS6_DEFAULT_WEIGHTS: tuple[float, ...] = (
    0.212,    # w0:  S0(Again)
    1.2931,   # w1:  S0(Hard)
    2.3065,   # w2:  S0(Good)
    8.2956,   # w3:  S0(Easy)
    6.4133,   # w4:  D0 anchor
    0.8334,   # w5:  D0 exponential spread
    3.0194,   # w6:  Difficulty delta step
    0.001,    # w7:  Mean reversion weight toward D0(Easy)
    1.8722,   # w8:  Recall stability log-multiplier
    0.1666,   # w9:  Recall stability power dampening
    0.796,    # w10: Recall retrievability sensitivity
    1.4835,   # w11: Post-lapse stability base
    0.0614,   # w12: Post-lapse difficulty power
    0.2629,   # w13: Post-lapse stability power
    1.6483,   # w14: Post-lapse retrievability factor
    0.6014,   # w15: Hard penalty multiplier
    1.8729,   # w16: Easy bonus multiplier
    0.5425,   # w17: Same-day short-term scale
    0.0912,   # w18: Same-day short-term grade offset
    0.0658,   # w19: Same-day stability dampening
    0.1542,   # w20: Power-law forgetting curve decay exponent
)

RATING_AGAIN = 1
RATING_HARD = 2
RATING_GOOD = 3
RATING_EASY = 4
VALID_RATINGS = (RATING_AGAIN, RATING_HARD, RATING_GOOD, RATING_EASY)
RATING_LABELS = {1: "Again", 2: "Hard", 3: "Good", 4: "Easy"}

MIN_DIFFICULTY = 1.0
MAX_DIFFICULTY = 10.0
MIN_STABILITY = 0.05
DEFAULT_DESIRED_RETENTION = 0.90
DEFAULT_MAX_INTERVAL_DAYS = 36500
DEFAULT_LEECH_THRESHOLD = 4

# Short intra-day learning / relearning steps (in minutes)
LEARNING_AGAIN_MINUTES = 1
LEARNING_HARD_MINUTES = 10
RELEARNING_AGAIN_MINUTES = 1
RELEARNING_HARD_MINUTES = 10

# Anki 3-band fuzz ranges (personal/anki-main/rslib/src/scheduler/states/fuzz.rs)
_FUZZ_RANGES: tuple[tuple[float, float, float], ...] = (
    (2.5, 7.0, 0.15),
    (7.0, 20.0, 0.10),
    (20.0, float("inf"), 0.05),
)


@dataclass(frozen=True)
class MemoryState:
    fsrs_state: str  # new | learning | review | relearning
    stability: float
    difficulty: float
    reps: int
    lapses: int
    last_review_at: Optional[datetime]
    scheduled_days: float = 0.0


@dataclass(frozen=True)
class ScheduleOutcome:
    fsrs_state: str
    stability: float
    difficulty: float
    reps: int
    lapses: int
    elapsed_days: float
    scheduled_days: float
    due_at: datetime
    retrievability: float
    leech_triggered: bool


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def decay_factor(decay: float) -> float:
    """Compute scaling factor so that R(S, S) = 0.9."""
    return 0.9 ** (-1.0 / decay) - 1.0


def retrievability(elapsed_days: float, stability: float, w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS) -> float:
    """Power-law forgetting curve R(t, S) in [0, 1]."""
    if stability <= 0.0:
        return 0.0
    if elapsed_days <= 0.0:
        return 1.0
    decay = w[20]
    factor = decay_factor(decay)
    return (1.0 + factor * (elapsed_days / stability)) ** (-decay)


def initial_stability(rating: int, w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS) -> float:
    return max(MIN_STABILITY, w[rating - 1])


def initial_difficulty(rating: int, w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS) -> float:
    raw = w[4] - math.exp(w[5] * (rating - 1)) + 1.0
    return _clamp(raw, MIN_DIFFICULTY, MAX_DIFFICULTY)


def next_difficulty(d: float, rating: int, w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS) -> float:
    """FSRS-5/6 linear-damped difficulty update with mean reversion toward D0(Easy)."""
    delta_d = -w[6] * (rating - 3)
    damped = d + delta_d * ((10.0 - d) / 9.0)
    target = initial_difficulty(RATING_EASY, w)
    reverted = w[7] * target + (1.0 - w[7]) * damped
    return _clamp(reverted, MIN_DIFFICULTY, MAX_DIFFICULTY)


def short_term_stability(s: float, rating: int, w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS) -> float:
    """FSRS-6 same-day stability update."""
    s_safe = max(MIN_STABILITY, s)
    inc = math.exp(w[17] * (rating - 3 + w[18])) * (s_safe ** (-w[19]))
    if rating >= RATING_GOOD:
        inc = max(1.0, inc)
    return max(MIN_STABILITY, s_safe * inc)


def recall_stability(
    d: float,
    s: float,
    r: float,
    rating: int,
    w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS,
) -> float:
    """Stability after successful recall (Hard / Good / Easy)."""
    s_safe = max(MIN_STABILITY, s)
    hard_penalty = w[15] if rating == RATING_HARD else 1.0
    easy_bonus = w[16] if rating == RATING_EASY else 1.0
    growth = (
        math.exp(w[8])
        * (11.0 - d)
        * (s_safe ** (-w[9]))
        * (math.exp((1.0 - r) * w[10]) - 1.0)
        * hard_penalty
        * easy_bonus
    )
    return max(s_safe, s_safe * (1.0 + max(0.0, growth)))


def study_day_key(dt: datetime, rollover_hour: int = 4) -> str:
    """Return local study-day date string (YYYY-MM-DD) using Anki's 4:00 AM day rollover."""
    local = dt.astimezone() if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc).astimezone()
    shifted = local - timedelta(hours=rollover_hour)
    return shifted.date().isoformat()


def study_days_elapsed(last_dt: datetime, now_dt: datetime, rollover_hour: int = 4) -> int:
    """Count study-day rollovers between two timestamps (0 if same study day)."""
    last_local = last_dt.astimezone() if last_dt.tzinfo is not None else last_dt.replace(tzinfo=timezone.utc).astimezone()
    now_local = now_dt.astimezone() if now_dt.tzinfo is not None else now_dt.replace(tzinfo=timezone.utc).astimezone()
    d0 = (last_local - timedelta(hours=rollover_hour)).date()
    d1 = (now_local - timedelta(hours=rollover_hour)).date()
    return max(0, (d1 - d0).days)


def forget_stability(
    d: float,
    s: float,
    r: float,
    w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS,
) -> float:
    """Stability after a lapse (Again), capped by FSRS-6 short-term stability ceiling."""
    s_safe = max(MIN_STABILITY, s)
    d_safe = _clamp(d, MIN_DIFFICULTY, MAX_DIFFICULTY)
    raw = (
        w[11]
        * (d_safe ** (-w[12]))
        * (((s_safe + 1.0) ** w[13]) - 1.0)
        * math.exp((1.0 - r) * w[14])
    )
    s_cap = s_safe / math.exp(w[17] * w[18])
    return _clamp(raw, MIN_STABILITY, max(MIN_STABILITY, s_cap))


def next_interval_days(
    stability: float,
    desired_retention: float = DEFAULT_DESIRED_RETENTION,
    max_interval: int = DEFAULT_MAX_INTERVAL_DAYS,
    w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS,
) -> float:
    """Exact inverse of the FSRS-6 power forgetting curve for desired retention."""
    dr = _clamp(desired_retention, 0.70, 0.99)
    decay = w[20]
    factor = decay_factor(decay)
    raw = (stability / factor) * ((dr ** (-1.0 / decay)) - 1.0)
    return _clamp(raw, 1.0, float(max_interval))


def fuzz_bounds(interval: float) -> tuple[int, int]:
    """Anki-style 3-band fuzz window for review intervals."""
    if interval < 2.5:
        rounded = max(1, round(interval))
        return rounded, rounded
    delta = 1.0
    for start, end, factor in _FUZZ_RANGES:
        delta += factor * max(0.0, min(interval, end) - start)
    lower = max(2, round(interval - delta))
    upper = max(lower, round(interval + delta))
    return lower, upper


def apply_review_fuzz(
    interval: float,
    *,
    minimum: int = 1,
    maximum: int = DEFAULT_MAX_INTERVAL_DAYS,
    fuzz_seed: Optional[str] = None,
) -> int:
    """Deterministically fuzz a review interval when fuzz_seed is supplied."""
    clamped = _clamp(interval, float(minimum), float(maximum))
    if fuzz_seed is None or clamped < 2.5:
        return int(_clamp(round(clamped), minimum, maximum))
    lo, hi = fuzz_bounds(clamped)
    lo = int(_clamp(lo, minimum, maximum))
    hi = int(_clamp(hi, minimum, maximum))
    if hi == lo and hi > 2 and hi < maximum:
        hi = lo + 1
    digest = hashlib.sha256(fuzz_seed.encode("utf-8")).digest()
    unit = int.from_bytes(digest[:4], "big") / float(2**32)
    return int(lo + math.floor(unit * (hi - lo + 1)))


def leech_threshold_met(lapses: int, threshold: int = DEFAULT_LEECH_THRESHOLD) -> bool:
    """True at threshold and every ceil(threshold / 2) lapses thereafter."""
    if threshold <= 0 or lapses < threshold:
        return False
    half = max(1, math.ceil(threshold / 2.0))
    return (lapses - threshold) % half == 0


def schedule_review(
    state: MemoryState,
    rating: int,
    *,
    now: Optional[datetime] = None,
    desired_retention: float = DEFAULT_DESIRED_RETENTION,
    max_interval: int = DEFAULT_MAX_INTERVAL_DAYS,
    leech_threshold: int = DEFAULT_LEECH_THRESHOLD,
    fuzz_seed: Optional[str] = None,
    w: tuple[float, ...] = FSRS6_DEFAULT_WEIGHTS,
) -> ScheduleOutcome:
    """Advance an FSRS-6 card state given rating 1..4."""
    if rating not in VALID_RATINGS:
        raise ValueError(f"Rating must be one of {VALID_RATINGS}, got {rating!r}.")
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    elapsed_days = 0.0
    if state.last_review_at is not None:
        last_dt = state.last_review_at
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        elapsed_days = max(0.0, (now_dt - last_dt).total_seconds() / 86400.0)

    reps = state.reps + 1
    lapses = state.lapses
    leech_hit = False

    if state.fsrs_state == "new" or state.reps == 0:
        s_new = initial_stability(rating, w)
        d_new = initial_difficulty(rating, w)
        r_now = 1.0
        if rating == RATING_AGAIN:
            due = now_dt + timedelta(minutes=LEARNING_AGAIN_MINUTES)
            return ScheduleOutcome(
                fsrs_state="learning",
                stability=round(s_new, 4),
                difficulty=round(d_new, 4),
                reps=reps,
                lapses=lapses,
                elapsed_days=0.0,
                scheduled_days=round(LEARNING_AGAIN_MINUTES / 1440.0, 5),
                due_at=due,
                retrievability=r_now,
                leech_triggered=False,
            )
        if rating == RATING_HARD:
            due = now_dt + timedelta(minutes=LEARNING_HARD_MINUTES)
            return ScheduleOutcome(
                fsrs_state="learning",
                stability=round(s_new, 4),
                difficulty=round(d_new, 4),
                reps=reps,
                lapses=lapses,
                elapsed_days=0.0,
                scheduled_days=round(LEARNING_HARD_MINUTES / 1440.0, 5),
                due_at=due,
                retrievability=r_now,
                leech_triggered=False,
            )
        ivl = next_interval_days(s_new, desired_retention, max_interval, w)
        if rating == RATING_EASY:
            ivl = max(ivl, 4.0)
        days = apply_review_fuzz(ivl, minimum=1, maximum=max_interval, fuzz_seed=fuzz_seed)
        return ScheduleOutcome(
            fsrs_state="review",
            stability=round(s_new, 4),
            difficulty=round(d_new, 4),
            reps=reps,
            lapses=lapses,
            elapsed_days=0.0,
            scheduled_days=float(days),
            due_at=now_dt + timedelta(days=days),
            retrievability=r_now,
            leech_triggered=False,
        )

    r_now = retrievability(elapsed_days, state.stability, w)
    d_new = next_difficulty(state.difficulty, rating, w)

    # Learning / relearning steps
    if state.fsrs_state in ("learning", "relearning"):
        same_day = state.last_review_at is None or study_days_elapsed(state.last_review_at, now_dt) == 0

        def step_stability(grade: int) -> float:
            if same_day:
                return short_term_stability(state.stability, grade, w)
            if grade == RATING_AGAIN:
                return forget_stability(state.difficulty, state.stability, r_now, w)
            return recall_stability(state.difficulty, state.stability, r_now, grade, w)

        s_new = step_stability(rating)
        if rating == RATING_AGAIN:
            mins = RELEARNING_AGAIN_MINUTES if state.fsrs_state == "relearning" else LEARNING_AGAIN_MINUTES
            return ScheduleOutcome(
                fsrs_state=state.fsrs_state,
                stability=round(s_new, 4),
                difficulty=round(d_new, 4),
                reps=reps,
                lapses=lapses,
                elapsed_days=round(elapsed_days, 4),
                scheduled_days=round(mins / 1440.0, 5),
                due_at=now_dt + timedelta(minutes=mins),
                retrievability=round(r_now, 4),
                leech_triggered=False,
            )
        if rating == RATING_HARD:
            mins = RELEARNING_HARD_MINUTES if state.fsrs_state == "relearning" else LEARNING_HARD_MINUTES
            return ScheduleOutcome(
                fsrs_state=state.fsrs_state,
                stability=round(s_new, 4),
                difficulty=round(d_new, 4),
                reps=reps,
                lapses=lapses,
                elapsed_days=round(elapsed_days, 4),
                scheduled_days=round(mins / 1440.0, 5),
                due_at=now_dt + timedelta(minutes=mins),
                retrievability=round(r_now, 4),
                leech_triggered=False,
            )
        s_good = s_new if rating == RATING_GOOD else step_stability(RATING_GOOD)
        s_easy = s_new if rating == RATING_EASY else step_stability(RATING_EASY)
        good_ivl = next_interval_days(s_good, desired_retention, max_interval, w)
        easy_ivl = max(next_interval_days(s_easy, desired_retention, max_interval, w), 2.0)
        good_days = apply_review_fuzz(
            good_ivl,
            minimum=1,
            maximum=max_interval,
            fuzz_seed=f"{fuzz_seed}:lg" if fuzz_seed else None,
        )
        easy_min = min(max_interval, max(2, good_days + 1))
        easy_days = apply_review_fuzz(
            easy_ivl,
            minimum=easy_min,
            maximum=max_interval,
            fuzz_seed=f"{fuzz_seed}:le" if fuzz_seed else None,
        )
        days = easy_days if rating == RATING_EASY else good_days
        return ScheduleOutcome(
            fsrs_state="review",
            stability=round(s_new, 4),
            difficulty=round(d_new, 4),
            reps=reps,
            lapses=lapses,
            elapsed_days=round(elapsed_days, 4),
            scheduled_days=float(days),
            due_at=now_dt + timedelta(days=days),
            retrievability=round(r_now, 4),
            leech_triggered=False,
        )

    # Mature / review card
    if rating == RATING_AGAIN:
        lapses += 1
        leech_hit = leech_threshold_met(lapses, leech_threshold)
        s_new = forget_stability(state.difficulty, state.stability, r_now, w)
        return ScheduleOutcome(
            fsrs_state="relearning",
            stability=round(s_new, 4),
            difficulty=round(d_new, 4),
            reps=reps,
            lapses=lapses,
            elapsed_days=round(elapsed_days, 4),
            scheduled_days=round(RELEARNING_AGAIN_MINUTES / 1440.0, 5),
            due_at=now_dt + timedelta(minutes=RELEARNING_AGAIN_MINUTES),
            retrievability=round(r_now, 4),
            leech_triggered=leech_hit,
        )

    # Same-day early review vs standard >= 1 study-day recall
    same_day = state.last_review_at is not None and study_days_elapsed(state.last_review_at, now_dt) == 0
    if same_day:
        s_hard = short_term_stability(state.stability, RATING_HARD, w)
        s_good = short_term_stability(state.stability, RATING_GOOD, w)
        s_easy = short_term_stability(state.stability, RATING_EASY, w)
    else:
        s_hard = recall_stability(state.difficulty, state.stability, r_now, RATING_HARD, w)
        s_good = recall_stability(state.difficulty, state.stability, r_now, RATING_GOOD, w)
        s_easy = recall_stability(state.difficulty, state.stability, r_now, RATING_EASY, w)

    raw_hard = next_interval_days(s_hard, desired_retention, max_interval, w)
    raw_good = next_interval_days(s_good, desired_retention, max_interval, w)
    raw_easy = next_interval_days(s_easy, desired_retention, max_interval, w)

    hard_days = apply_review_fuzz(raw_hard, minimum=1, maximum=max_interval, fuzz_seed=f"{fuzz_seed}:h" if fuzz_seed else None)
    prev_ivl = max(0, round(state.scheduled_days))
    good_min = min(max_interval, max(hard_days + 1, prev_ivl + 1 if round(raw_good) > prev_ivl else 1))
    good_days = apply_review_fuzz(raw_good, minimum=good_min, maximum=max_interval, fuzz_seed=f"{fuzz_seed}:g" if fuzz_seed else None)
    easy_min = min(max_interval, max(good_days + 1, 2))
    easy_days = apply_review_fuzz(raw_easy, minimum=easy_min, maximum=max_interval, fuzz_seed=f"{fuzz_seed}:e" if fuzz_seed else None)

    if rating == RATING_HARD:
        s_new, days = s_hard, hard_days
    elif rating == RATING_GOOD:
        s_new, days = s_good, good_days
    else:
        s_new, days = s_easy, easy_days

    return ScheduleOutcome(
        fsrs_state="review",
        stability=round(s_new, 4),
        difficulty=round(d_new, 4),
        reps=reps,
        lapses=lapses,
        elapsed_days=round(elapsed_days, 4),
        scheduled_days=float(days),
        due_at=now_dt + timedelta(days=days),
        retrievability=round(r_now, 4),
        leech_triggered=False,
    )


def format_interval(scheduled_days: float) -> str:
    """Compact human interval string for rating buttons (e.g. '1 min', '3 days', '2.4 mo')."""
    if scheduled_days < (1.0 / 24.0):
        mins = max(1, round(scheduled_days * 1440.0))
        return f"{mins} min"
    if scheduled_days < 1.0:
        hrs = max(1, round(scheduled_days * 24.0))
        return f"{hrs} hr"
    days = round(scheduled_days)
    if days == 1:
        return "1 day"
    if days < 30:
        return f"{days} days"
    if days < 365:
        months = scheduled_days / 30.0
        return f"{months:.1f} mo" if months < 10 else f"{round(months)} mo"
    years = scheduled_days / 365.0
    return f"{years:.1f} yr"


def preview_intervals(
    state: MemoryState,
    *,
    now: Optional[datetime] = None,
    desired_retention: float = DEFAULT_DESIRED_RETENTION,
) -> dict[str, str]:
    """Compute human-readable next interval labels for ratings 1..4 without fuzz jitter."""
    out: dict[str, str] = {}
    for rating in VALID_RATINGS:
        res = schedule_review(
            state,
            rating,
            now=now,
            desired_retention=desired_retention,
            fuzz_seed=None,
        )
        out[str(rating)] = format_interval(res.scheduled_days)
    return out
