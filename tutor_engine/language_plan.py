"""Language-course goal modes, deterministic phase gates, and minimal input/clip/output logs."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from .curriculum import switch_branch
from .models import (
    VALID_LANGUAGE_GOALS,
    VALID_LANGUAGE_PHASES,
    Session,
    Subskill,
    parse_utc_iso,
    utc_now_iso,
)

PRIMARY_GOALS = ("full_plan", "deadline")
VALID_SCRIPT_POLICIES = ("spoken_first", "literacy")
NON_LATIN_LANG_PREFIXES = ("zh", "ja", "ko", "ru", "uk", "ar", "hi", "th", "el", "he")
VALID_COMPREHENSION_PCTS = (25, 50, 75, 95)
VALID_CLIP_VERIFICATIONS = ("transcript", "multimodal_audio")
VALID_OUTPUT_MODES = ("chat", "voice", "human")
MAX_OUTPUT_ERRORS_PER_LOG = 3
LADDERING_ALERT_MIN_SAMPLES = 20
LADDERING_ALERT_THRESHOLD = 0.80

SOUND_SUBSKILL_TOKENS = ("tone", "sound", "initial", "pronun", "phonol", "phonet", "prosod", "pitch", "sandhi")
P3_SUBSKILL_TOKENS = ("listen", "narrative", "story", "stories", "immer", "fluen", "conversation", "retell", "discourse")


def _id_has(subskill: Subskill, tokens: tuple[str, ...]) -> bool:
    """Match the start of each word in the id, so 'history' is not a 'story' skill."""
    return any(word.startswith(tokens) for word in re.split(r"[-_]", subskill.id.lower()))


DEFAULT_TARGET_LANG = "zh-CN"
TARGET_LANG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "zh-CN": ("mandarin", "chinese", "普通话", "中文"),
    "de-DE": ("german", "deutsch"),
    "fr-FR": ("french", "français", "francais"),
    "es-MX": ("spanish", "español", "espanol"),
    "ja-JP": ("japanese", "日本語"),
    "ko-KR": ("korean", "한국어"),
    "it-IT": ("italian", "italiano"),
    "pt-BR": ("portuguese", "português"),
    "ru-RU": ("russian", "русский"),
    "uk-UA": ("ukrainian", "українська"),
    "ar-SA": ("arabic", "العربية"),
    "he-IL": ("hebrew", "עברית"),
    "hi-IN": ("hindi", "हिन्दी"),
    "th-TH": ("thai", "ภาษาไทย"),
    "el-GR": ("greek", "ελληνικά"),
    "vi-VN": ("vietnamese", "tiếng việt"),
    "en-US": ("english",),
}

PHASE_LABELS: dict[str, str] = {
    "P1": "Sound Gate",
    "P2": "Core Vocab + Grammar Spine",
    "P3": "Immersion Ramp",
    "P4": "Output & De-fossilization",
}

PHASE_SPLITS: dict[str, dict[str, int]] = {
    "P1": {"cards": 15, "input": 15, "output": 15, "sound": 55},
    "P2": {"cards": 25, "input": 35, "output": 25, "sound": 15},
    "P3": {"cards": 20, "input": 50, "output": 25, "sound": 5},
    "P4": {"cards": 10, "input": 40, "output": 45, "sound": 5},
}


def infer_target_lang(topic: str) -> Optional[str]:
    """Infer a TTS locale from a course topic; the earliest-named language wins."""
    text = (topic or "").lower()
    hits = [
        (text.index(word), lang) for lang, words in TARGET_LANG_KEYWORDS.items() for word in words if word in text
    ]
    return min(hits)[1] if hits else None


def default_script_policy(target_lang: Optional[str]) -> str:
    """Non-Latin languages default to spoken-first (no unreadable script on card fronts) unless literacy is chosen."""
    lang = (target_lang or "").strip().lower()
    if any(lang.startswith(prefix) for prefix in NON_LATIN_LANG_PREFIXES):
        return "spoken_first"
    return "literacy"


def resolve_course_lang(session: Optional[Session], deck: Any = None, explicit_lang: Optional[str] = None) -> str:
    """Resolve a course's audio locale: explicit > deck default > plan > topic > zh-CN."""
    plan = (session.language_plan if session is not None else None) or {}
    return (
        (explicit_lang or "").strip()
        or getattr(deck, "default_lang", "")
        or plan.get("target_lang")
        or (infer_target_lang(session.topic) if session is not None else None)
        or DEFAULT_TARGET_LANG
    )


def recommended_card_pace(goal: str, phase: Optional[str], daily_minutes: int) -> dict[str, Any]:
    """Derive FSRS daily caps and desired retention from goal mode, phase, and daily minute budget."""
    mins = max(5, int(daily_minutes))
    srs_min_cap = max(3, min(15, round(mins * 0.25)))
    if goal == "maintain":
        return {"daily_cap": 10, "new_cap": 2, "desired_retention": 0.90, "daily_minutes_cap": min(5, srs_min_cap)}
    if goal == "tutor":
        if mins >= 50:
            return {"daily_cap": 20, "new_cap": 5, "desired_retention": 0.90, "daily_minutes_cap": srs_min_cap}
        if mins >= 25:
            return {"daily_cap": 20, "new_cap": 4, "desired_retention": 0.90, "daily_minutes_cap": srs_min_cap}
        return {"daily_cap": 10, "new_cap": 2, "desired_retention": 0.90, "daily_minutes_cap": srs_min_cap}
    if goal == "deadline":
        if mins >= 50:
            return {"daily_cap": 25, "new_cap": 6, "desired_retention": 0.88, "daily_minutes_cap": srs_min_cap}
        if mins >= 25:
            return {"daily_cap": 20, "new_cap": 4, "desired_retention": 0.88, "daily_minutes_cap": srs_min_cap}
        return {"daily_cap": 10, "new_cap": 2, "desired_retention": 0.88, "daily_minutes_cap": srs_min_cap}

    # full_plan scales by phase and daily budget while keeping SRS <= 25% of study time
    eff_phase = phase or "P1"
    if eff_phase == "P1":
        if mins >= 25:
            return {"daily_cap": 15, "new_cap": 3, "desired_retention": 0.90, "daily_minutes_cap": min(6, srs_min_cap)}
        return {"daily_cap": 10, "new_cap": 2, "desired_retention": 0.90, "daily_minutes_cap": min(6, srs_min_cap)}
    if eff_phase == "P2":
        if mins >= 50:
            return {"daily_cap": 30, "new_cap": 10, "desired_retention": 0.85, "daily_minutes_cap": srs_min_cap}
        if mins >= 25:
            return {"daily_cap": 20, "new_cap": 4, "desired_retention": 0.88, "daily_minutes_cap": srs_min_cap}
        return {"daily_cap": 10, "new_cap": 2, "desired_retention": 0.90, "daily_minutes_cap": srs_min_cap}
    if eff_phase == "P3":
        if mins >= 25:
            return {"daily_cap": 18, "new_cap": 4, "desired_retention": 0.85, "daily_minutes_cap": min(8, srs_min_cap)}
        return {"daily_cap": 10, "new_cap": 3, "desired_retention": 0.85, "daily_minutes_cap": min(8, srs_min_cap)}
    return {"daily_cap": 12 if mins >= 25 else 10, "new_cap": 2, "desired_retention": 0.85, "daily_minutes_cap": min(6, srs_min_cap)}


def find_primary_language_conflict(sessions: list[Session], target_slug: str) -> Optional[Session]:
    """Return any other language course currently holding the single primary slot (full_plan or deadline)."""
    for other in sessions:
        if other.slug == target_slug:
            continue
        plan = other.language_plan
        if isinstance(plan, dict) and plan.get("goal") in PRIMARY_GOALS:
            return other
    return None


def _ensure_plan_dict(session: Session) -> dict[str, Any]:
    if not isinstance(session.language_plan, dict):
        now = utc_now_iso()
        inferred = infer_target_lang(session.topic)
        session.language_plan = {
            "goal": "tutor",
            "daily_minutes": 30,
            "phase": "P1",
            "gloss_lang": "en",
            "target_lang": inferred,
            "script_policy": default_script_policy(inferred),
            "deadline": None,
            "created_at": now,
            "updated_at": now,
            "phase_history": [],
            "input_log": [],
            "clip_checks": [],
            "output_log": [],
        }
    return session.language_plan


def configure_language_plan(
    session: Session,
    *,
    goal: str,
    daily_minutes: int = 30,
    phase: Optional[str] = None,
    gloss_lang: Optional[str] = None,
    target_lang: Optional[str] = None,
    script_policy: Optional[str] = None,
    deadline: Optional[str] = None,
    other_sessions: Optional[list[Session]] = None,
    demote_existing: bool = False,
    approved_by_user: bool = False,
) -> tuple[dict[str, Any], Optional[Session]]:
    """Configure a language course's goal mode, budget, phase, and focus lock."""
    if goal not in VALID_LANGUAGE_GOALS:
        raise ValueError(f"Invalid language goal '{goal}'. Must be one of {VALID_LANGUAGE_GOALS}.")
    if isinstance(daily_minutes, bool) or not (5 <= int(daily_minutes) <= 240):
        raise ValueError(f"daily_minutes must be between 5 and 240, got {daily_minutes!r}.")
    if phase is not None and phase not in VALID_LANGUAGE_PHASES:
        raise ValueError(f"Invalid language phase '{phase}'. Must be one of {VALID_LANGUAGE_PHASES}.")
    if script_policy is not None and script_policy not in VALID_SCRIPT_POLICIES:
        raise ValueError(
            f"Invalid script policy '{script_policy}'. Must be one of {VALID_SCRIPT_POLICIES}."
        )
    if deadline is not None:
        try:
            date.fromisoformat(deadline)
        except ValueError as exc:
            raise ValueError(f"Invalid deadline date '{deadline}'. Expected YYYY-MM-DD.") from exc

    demoted: Optional[Session] = None
    if goal in PRIMARY_GOALS and other_sessions:
        conflict = find_primary_language_conflict(other_sessions, session.slug)
        if conflict is not None:
            if not demote_existing:
                other_goal = (conflict.language_plan or {}).get("goal", "full_plan")
                raise ValueError(
                    f"PRIMARY_CONFLICT: '{conflict.slug}' ({conflict.topic}) is already your active "
                    f"{other_goal}. Only one language can be in full_plan/deadline at a time. "
                    f"Ask the user if they want to move '{conflict.slug}' to Maintain (5 min/day) "
                    f"and re-run with --demote-existing, or keep '{session.slug}' in --goal tutor|maintain."
                )
            cplan = _ensure_plan_dict(conflict)
            cplan["goal"] = "maintain"
            cplan["daily_minutes"] = 5
            cplan["updated_at"] = utc_now_iso()
            demoted = conflict

    now = utc_now_iso()
    existing = session.language_plan if isinstance(session.language_plan, dict) else {}
    existing_phase = existing.get("phase")
    resolved_phase = phase or existing_phase or ("P1" if goal == "full_plan" else None)
    phase_history = list(existing.get("phase_history", []))
    # Any goal can store a phase, so gating only full_plan would let a detour through tutor skip the gate
    from_phase = existing_phase if existing_phase in VALID_LANGUAGE_PHASES else "P1"
    if phase is not None and VALID_LANGUAGE_PHASES.index(phase) > VALID_LANGUAGE_PHASES.index(from_phase):
        if not approved_by_user:
            raise ValueError(
                f"Cannot skip phase gate ({from_phase} -> {phase}) via reconfiguration. "
                "Use '--advance-phase' once gate criteria are met, or pass '--approved-by-user' "
                "only if the learner explicitly approved jumping ahead."
            )
        phase_history.append(
            {"from": from_phase, "to": phase, "at": now, "override": True, "approved_by_user": True}
        )
    resolved_gloss = (gloss_lang or existing.get("gloss_lang") or "en").strip().lower()
    if not resolved_gloss:
        resolved_gloss = "en"

    resolved_target_lang = (target_lang or "").strip() or existing.get("target_lang") or infer_target_lang(session.topic)
    resolved_script_policy = script_policy or existing.get("script_policy") or default_script_policy(resolved_target_lang)

    plan = {
        "goal": goal,
        "daily_minutes": int(daily_minutes),
        "phase": resolved_phase,
        "gloss_lang": resolved_gloss,
        "target_lang": resolved_target_lang,
        "script_policy": resolved_script_policy,
        "deadline": deadline if deadline is not None else existing.get("deadline"),
        "created_at": existing.get("created_at", now),
        "updated_at": now,
        "phase_history": phase_history,
        "input_log": list(existing.get("input_log", [])),
        "clip_checks": list(existing.get("clip_checks", [])),
        "output_log": list(existing.get("output_log", [])),
    }
    session.language_plan = plan
    return plan, demoted


def log_input(
    session: Session,
    *,
    minutes: int,
    source: str,
    comprehension: int,
    note: str = "",
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Append an outside comprehensible-input log entry (drives phase splits, never a gate)."""
    if isinstance(minutes, bool) or not (1 <= int(minutes) <= 600):
        raise ValueError(f"Input minutes must be 1..600, got {minutes!r}.")
    clean_source = source.strip()
    if not clean_source:
        raise ValueError("Input source cannot be empty (e.g. podcast, youtube, graded-reader).")
    if isinstance(comprehension, bool) or int(comprehension) not in VALID_COMPREHENSION_PCTS:
        raise ValueError(f"Comprehension must be one of {VALID_COMPREHENSION_PCTS}, got {comprehension!r}.")

    plan = _ensure_plan_dict(session)
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    entry = {
        "at": now_iso,
        "minutes": int(minutes),
        "source": clean_source,
        "comprehension": int(comprehension),
        "note": note.strip(),
    }
    plan["input_log"].append(entry)
    plan["updated_at"] = now_iso
    return entry


def log_clip_check(
    session: Session,
    *,
    speaker: str,
    speed: float,
    score: float,
    verified_via: str,
    clip_id: str = "",
    note: str = "",
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Record an unseen native-clip comprehension test (refuses unverified clips so agents never bluff)."""
    if verified_via not in VALID_CLIP_VERIFICATIONS:
        raise ValueError(
            f"Clip checks require --verified-via {'|'.join(VALID_CLIP_VERIFICATIONS)} "
            "(never log an unverified native clip without a transcript or direct multimodal audio inspection)."
        )
    clean_speaker = speaker.strip()
    if not clean_speaker:
        raise ValueError("Clip check requires a non-empty --speaker identifier.")
    if isinstance(speed, bool) or not (0.5 <= float(speed) <= 2.0):
        raise ValueError(f"Clip speed must be in [0.5, 2.0], got {speed!r}.")
    if isinstance(score, bool) or not (0.0 <= float(score) <= 1.0):
        raise ValueError(f"Clip score must be in [0.0, 1.0], got {score!r}.")

    plan = _ensure_plan_dict(session)
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    resolved_id = clip_id.strip() or f"clip-{len(plan['clip_checks']) + 1:03d}"
    existing_ids = {str(c.get("clip_id", "")).strip() for c in plan["clip_checks"]}
    if resolved_id in existing_ids:
        raise ValueError(f"Duplicate clip_id '{resolved_id}': each clip check must evaluate a distinct clip.")
    entry = {
        "at": now_iso,
        "clip_id": resolved_id,
        "speaker": clean_speaker,
        "speed": float(speed),
        "score": float(score),
        "verified_via": verified_via,
        "note": note.strip(),
    }
    plan["clip_checks"].append(entry)
    plan["updated_at"] = now_iso
    return entry


def log_output(
    session: Session,
    *,
    minutes: int,
    mode: str,
    error_ids: Optional[list[str]] = None,
    note: str = "",
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Record a real spoken output rep linked to up to 3 existing misconception error IDs."""
    if isinstance(minutes, bool) or not (1 <= int(minutes) <= 300):
        raise ValueError(f"Output minutes must be 1..300, got {minutes!r}.")
    if mode not in VALID_OUTPUT_MODES:
        raise ValueError(f"Output mode must be one of {VALID_OUTPUT_MODES}, got {mode!r}.")

    cleaned_errors: list[str] = []
    valid_mc_ids = {m.id for m in session.misconceptions}
    for raw_eid in error_ids or []:
        eid = raw_eid.strip()
        if not eid:
            continue
        if eid not in valid_mc_ids:
            raise ValueError(
                f"Unknown misconception error id '{eid}'. Log it first with './tutor misconception add' "
                f"(available: {sorted(valid_mc_ids)})."
            )
        if eid not in cleaned_errors:
            cleaned_errors.append(eid)
    if len(cleaned_errors) > MAX_OUTPUT_ERRORS_PER_LOG:
        raise ValueError(f"At most {MAX_OUTPUT_ERRORS_PER_LOG} error IDs per output log entry (keeps drills focused).")

    plan = _ensure_plan_dict(session)
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    entry = {
        "at": now_iso,
        "minutes": int(minutes),
        "mode": mode,
        "error_ids": cleaned_errors,
        "note": note.strip(),
    }
    plan["output_log"].append(entry)
    plan["updated_at"] = now_iso
    return entry


def _distinct_days(iso_timestamps: list[str]) -> int:
    days = set()
    for ts in iso_timestamps:
        dt = parse_utc_iso(ts)
        if dt is not None:
            days.add(dt.astimezone().date())
    return len(days)


def evaluate_phase_gate(
    session: Session,
    *,
    card_signals: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Deterministically evaluate graduation from the current Full Plan phase."""
    plan = session.language_plan or {}
    phase = plan.get("phase") or "P1"
    clip_checks = list(plan.get("clip_checks", []))
    input_logs = list(plan.get("input_log", []))
    output_logs = list(plan.get("output_log", []))
    met: list[str] = []
    missing: list[str] = []

    branches = list(session.branches.keys())
    unfamiliar_ex = [
        c
        for c in session.checks
        if c.outcome == "pass"
        and c.kind == "exercise"
        and c.recall == "unprompted"
        and c.devil_advocate != "caved"
        and c.transfer == "unfamiliar"
    ]

    if phase == "P1":
        sound_subs = (
            [s for s in session.subskills if s.branch == branches[0]]
            if branches
            else [s for s in session.subskills if _id_has(s, SOUND_SUBSKILL_TOKENS)]
            or session.subskills[:1]
        )
        if sound_subs and all(s.level >= 2 for s in sound_subs):
            met.append(f"Sound subskills >= L2 ({', '.join(f'{s.id}={s.level}' for s in sound_subs)})")
        else:
            lag = [f"{s.id}={s.level}" for s in sound_subs if s.level < 2]
            missing.append(f"Bring sound foundation subskills to >= L2 ({', '.join(lag) or 'none defined'})")

        if len(unfamiliar_ex) >= 1:
            met.append("Unfamiliar spoken/listening transfer exercise verified")
        else:
            missing.append("Log >= 1 unprompted unfamiliar sound/spoken exercise (--kind exercise --transfer unfamiliar)")

        sound_clip_ok = any(float(c.get("score", 0.0)) >= 0.85 for c in clip_checks)
        sound_l3_ok = bool(sound_subs) and any(s.level >= 3 for s in sound_subs)
        if sound_clip_ok or sound_l3_ok:
            met.append("Blind sound verification >= 85% (or sound subskill >= L3)")
        else:
            missing.append("Pass blind sound verification (clip-check score >= 0.85 across unheard voices, or sound subskill >= L3)")

        return {
            "phase": "P1",
            "next_phase": "P2",
            "ready": len(missing) == 0,
            "met": met,
            "missing": missing,
            "recurring_errors": [],
        }

    if phase == "P2":
        if len(branches) >= 2:
            core_subs = [s for s in session.subskills if s.branch == branches[1]]
        else:
            non_sound = [s for s in session.subskills if not _id_has(s, SOUND_SUBSKILL_TOKENS)]
            core_subs = (
                [s for s in non_sound if "repair" in s.id.lower() or not _id_has(s, P3_SUBSKILL_TOKENS)]
                or non_sound
                or session.subskills
            )
        if core_subs and all(s.level >= 3 for s in core_subs):
            met.append(f"Core grammar/frame subskills >= L3 ({len(core_subs)}/{len(core_subs)})")
        else:
            lag = [f"{s.id}={s.level}" for s in core_subs if s.level < 3]
            missing.append(f"Bring core grammar/frame subskills to >= L3 ({', '.join(lag) or 'none defined'})")

        p2_clips = [c for c in clip_checks if float(c.get("speed", 0.0)) >= 0.9 and float(c.get("score", 0.0)) >= 0.60]
        if p2_clips:
            met.append(f"First unseen native clip gist passed (best {int(max(c['score'] for c in p2_clips) * 100)}%)")
        else:
            missing.append("Pass >= 1 verified unseen native clip-check (speed >= 0.9, score >= 0.60)")

        output_days = _distinct_days([o["at"] for o in output_logs])
        unfam_days = _distinct_days([c.timestamp for c in unfamiliar_ex])
        if output_days >= 2 or unfam_days >= 2:
            met.append(f"Spoken output verified across {max(output_days, unfam_days)} distinct days")
        else:
            missing.append("Log spoken output / unfamiliar spoken exercises across >= 2 distinct days")

        return {
            "phase": "P2",
            "next_phase": "P3",
            "ready": len(missing) == 0,
            "met": met,
            "missing": missing,
            "recurring_errors": [],
        }

    if phase == "P3":
        p3_clips = [c for c in clip_checks if float(c.get("speed", 0.0)) >= 1.0 and float(c.get("score", 0.0)) >= 0.70]
        clip_ids = {str(c.get("clip_id", "")).strip() for c in p3_clips if c.get("clip_id")}
        speakers = {str(c.get("speaker", "")).strip().lower() for c in p3_clips if c.get("speaker")}
        clip_days = _distinct_days([c["at"] for c in p3_clips])
        if len(clip_ids) >= 2 and len(speakers) >= 2 and clip_days >= 2:
            met.append(
                f"{len(clip_ids)} natural-speed (1.0x) unseen native clips >= 70% across {len(speakers)} speakers & {clip_days} days"
            )
        else:
            missing.append(
                f"Need >= 2 distinct verified 1.0x unseen native clip-checks (score >= 0.70) from >= 2 distinct speakers "
                f"on >= 2 distinct days (have {len(clip_ids)} distinct clips, {len(speakers)} speakers, {clip_days} days)"
            )

        total_input_mins = sum(int(i.get("minutes", 0)) for i in input_logs)
        if total_input_mins >= 60:
            met.append(f"Logged {total_input_mins} min outside comprehensible input")
        else:
            missing.append(f"Log >= 60 total minutes of outside input ({total_input_mins}/60 min)")

        if len(output_logs) >= 2:
            met.append(f"Logged {len(output_logs)} real spoken output sessions")
        else:
            missing.append(f"Log >= 2 real spoken output sessions ({len(output_logs)}/2)")

        return {
            "phase": "P3",
            "next_phase": "P4",
            "ready": len(missing) == 0,
            "met": met,
            "missing": missing,
            "recurring_errors": [],
        }

    # P4 ongoing: rank recurring error IDs from output_log for targeted de-fossilization
    err_counts = Counter(eid for o in output_logs for eid in o.get("error_ids", []))
    recurring = [{"error_id": eid, "count": cnt} for eid, cnt in err_counts.most_common(5)]
    return {
        "phase": "P4",
        "next_phase": None,
        "ready": False,
        "met": ["P4 Output & De-fossilization is ongoing; track declining recurring error IDs."],
        "missing": [],
        "recurring_errors": recurring,
    }


def advance_language_phase(
    session: Session,
    *,
    card_signals: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Advance Full Plan phase ONLY when deterministic gate checks pass."""
    plan = session.language_plan
    if not isinstance(plan, dict) or plan.get("goal") != "full_plan":
        raise ValueError("Phase advancement applies to courses with --goal full_plan.")
    gate = evaluate_phase_gate(session, card_signals=card_signals, now=now)
    if gate["next_phase"] is None:
        raise ValueError("Already in ongoing phase P4 (Output & De-fossilization).")
    if not gate["ready"]:
        raise ValueError(
            f"Cannot advance {gate['phase']} -> {gate['next_phase']}: "
            + "; ".join(gate["missing"])
        )
    now_iso = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    old_phase = gate["phase"]
    new_phase = gate["next_phase"]
    plan["phase"] = new_phase
    plan["updated_at"] = now_iso
    plan.setdefault("phase_history", []).append(
        {"from": old_phase, "to": new_phase, "at": now_iso, "met": gate["met"]}
    )
    branches = list(session.branches.keys())
    phase_branch_idx = {"P2": 1, "P3": 2}.get(new_phase)
    switched_branch: Optional[str] = None
    if phase_branch_idx is not None and len(branches) > phase_branch_idx:
        target_branch = branches[phase_branch_idx]
        if session.active_branch != target_branch:
            switch_branch(session, target_branch)
            switched_branch = target_branch
    return {
        "from": old_phase,
        "to": new_phase,
        "at": now_iso,
        "met": gate["met"],
        "switched_branch": switched_branch,
    }


def plan_summary(
    session: Session,
    *,
    card_signals: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """Build compact mentor summary for resume, map --verbose, and next."""
    plan = session.language_plan
    if not isinstance(plan, dict):
        return None
    now_dt = now or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    cutoff_7d = now_dt - timedelta(days=7)

    input_7d = 0
    for entry in plan.get("input_log", []):
        dt = parse_utc_iso(entry.get("at"))
        if dt is not None and dt >= cutoff_7d:
            input_7d += int(entry.get("minutes", 0))

    output_7d = 0
    err_counts: Counter[str] = Counter()
    for entry in plan.get("output_log", []):
        dt = parse_utc_iso(entry.get("at"))
        if dt is not None and dt >= cutoff_7d:
            output_7d += int(entry.get("minutes", 0))
        for eid in entry.get("error_ids", []):
            err_counts[eid] += 1

    phase = plan.get("phase")
    split = PHASE_SPLITS.get(phase, None) if plan.get("goal") == "full_plan" and phase else None
    gate = evaluate_phase_gate(session, card_signals=card_signals, now=now_dt) if plan.get("goal") == "full_plan" else None

    gloss_lang = str(plan.get("gloss_lang") or "en").lower()
    laddering_alert: Optional[str] = None
    if gloss_lang != "en" and card_signals:
        rate_14d = card_signals.get("pass_rate_14d")
        samples_14d = int(card_signals.get("pass_samples_14d") or 0)
        if rate_14d is not None and samples_14d >= LADDERING_ALERT_MIN_SAMPLES and float(rate_14d) < LADDERING_ALERT_THRESHOLD:
            laddering_alert = (
                f"LADDERING_ALERT: 14-day card pass rate is {int(round(float(rate_14d) * 100))}% "
                f"over {samples_14d} reviews while glossing in '{gloss_lang}'. Offer once to switch glosses back to English."
            )

    return {
        "goal": plan.get("goal"),
        "daily_minutes": plan.get("daily_minutes"),
        "phase": phase,
        "phase_label": PHASE_LABELS.get(phase, "") if phase else "",
        "split": split,
        "gloss_lang": gloss_lang,
        "target_lang": plan.get("target_lang"),
        "script_policy": plan.get("script_policy") or default_script_policy(plan.get("target_lang")),
        "deadline": plan.get("deadline"),
        "input_7d_minutes": input_7d,
        "output_7d_minutes": output_7d,
        "clip_checks_count": len(plan.get("clip_checks", [])),
        "recurring_errors": [{"error_id": eid, "count": cnt} for eid, cnt in err_counts.most_common(3)],
        "gate": gate,
        "laddering_alert": laddering_alert,
        "recommended_pace": recommended_card_pace(
            str(plan.get("goal") or "tutor"), phase, int(plan.get("daily_minutes") or 30)
        ),
    }


def format_plan_line(summary: Optional[dict[str, Any]]) -> Optional[str]:
    """One-line mentor digest for `resume` and `map --verbose`."""
    if not summary:
        return None
    parts = [f"goal={summary['goal']}", f"{summary['daily_minutes']}m/day"]
    if summary.get("phase"):
        parts.append(f"{summary['phase']} ({summary['phase_label']})")
    if summary.get("deadline"):
        parts.append(f"deadline={summary['deadline']}")
    if summary.get("gloss_lang") and summary["gloss_lang"] != "en":
        parts.append(f"gloss={summary['gloss_lang']}")
    if summary.get("script_policy") == "spoken_first":
        parts.append("script=spoken_first")
    parts.append(f"7d in={summary['input_7d_minutes']}m out={summary['output_7d_minutes']}m clips={summary['clip_checks_count']}")
    line = "Plan: " + " | ".join(parts)
    gate = summary.get("gate")
    if gate and gate.get("ready") and gate.get("next_phase"):
        line += f"  [PHASE_GATE_READY: {gate['phase']} -> {gate['next_phase']}]"
    if summary.get("laddering_alert"):
        line += f"  [{summary['laddering_alert']}]"
    return line
