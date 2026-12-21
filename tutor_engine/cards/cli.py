"""CLI subcommand handlers for `./tutor cards ...` and `./tutor review`."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ..storage import SessionStore, sanitize_slug
from .audio import (
    DEFAULT_ELEVENLABS_MODEL,
    DEFAULT_QWEN_MODEL,
    VALID_TTS_BACKENDS,
    active_tts_backend,
    audio_cache_path,
    diff_pinyin,
    import_audio_clip,
    load_tts_config,
    pick_voices,
    save_tts_config,
    synthesize_wav,
    tts_status,
)
from .fsrs import RATING_LABELS, format_interval, study_day_key
from .models import CARD_KINDS
from .queue import build_daily_queue, is_card_eligible_now
from .server import serve_reviewer
from .signals import card_summary, course_card_signals
from .store import (
    CardStore,
    add_card,
    check_mint_budget,
    credit_card_from_chat,
    edit_card,
    flag_card,
    retire_card,
    review_card,
    split_card,
)


def _load_session_optional(store: SessionStore, slug: str):
    try:
        return store.load(slug)
    except (FileNotFoundError, ValueError):
        return None


def _parse_contrast_arg(raw: str, default_label: str) -> tuple[str, str, str]:
    """Parse 'Label|Body[|RevealNote]' into (label, body, note)."""
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) == 1:
        return default_label, parts[0], ""
    if len(parts) == 2:
        return parts[0] or default_label, parts[1], ""
    return parts[0] or default_label, parts[1], parts[2]


def _parse_child_spec(raw: str, *, child_kind: Optional[str] = None, lang: str = "zh-CN") -> dict[str, Any]:
    """Parse 'front|back[|hint[|audio_text]]' for `cards split`."""
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Expected 'front|back[|hint[|audio_text]]' for --child, got {raw!r}.")
    spec: dict[str, Any] = {
        "front": parts[0],
        "back": parts[1],
        "hint": parts[2] if len(parts) >= 3 else "",
    }
    if child_kind:
        spec["kind"] = child_kind
    if len(parts) >= 4 and parts[3]:
        spec["audio"] = {"text": parts[3], "lang": lang}
    return spec


def _cmd_cards(args: argparse.Namespace, session_store: SessionStore) -> int:
    card_store = CardStore(session_store.state_dir)
    action = args.cards_action

    if action == "add":
        slug = sanitize_slug(args.slug)
        session = _load_session_optional(session_store, slug)
        if session is not None and args.subskill:
            # Validate subskill exists when course session exists
            session.get_subskill(args.subskill)
        deck = card_store.load(slug, session=session, create_if_missing=True)
        if not args.force:
            budget_err = check_mint_budget(deck, session=session, sibling_group=args.sibling_group)
            if budget_err:
                raise ValueError(budget_err)

        contrast = None
        if args.left or args.right:
            ll, lb, ln = _parse_contrast_arg(args.left or "", "A")
            rl, rb, rn = _parse_contrast_arg(args.right or "", "B")
            contrast = {
                "left_label": ll,
                "left_body": lb,
                "left_note": ln,
                "right_label": rl,
                "right_body": rb,
                "right_note": rn,
            }

        audio: Optional[dict[str, Any]] = None
        if any(
            getattr(args, f, None)
            for f in (
                "audio_text",
                "audio_text_b",
                "audio_file",
                "audio_file_b",
                "hanzi",
                "pinyin",
                "sandhi_pinyin",
                "english",
                "literal",
                "hanzi_b",
                "pinyin_b",
                "english_b",
            )
        ):
            clip_a = import_audio_clip(args.audio_file, session_store.state_dir, slug) if args.audio_file else ""
            clip_b = import_audio_clip(args.audio_file_b, session_store.state_dir, slug) if args.audio_file_b else ""
            audio = {
                "text": args.audio_text or "",
                "text_b": args.audio_text_b or "",
                "file": clip_a,
                "file_b": clip_b,
                "lang": args.lang or "zh-CN",
                "rate": args.rate,
                "hanzi": args.hanzi or "",
                "pinyin": args.pinyin or "",
                "sandhi_pinyin": args.sandhi_pinyin or "",
                "english": args.english or "",
                "literal": args.literal or "",
                "hanzi_b": args.hanzi_b or "",
                "pinyin_b": args.pinyin_b or "",
                "english_b": args.english_b or "",
            }

        card = add_card(
            deck,
            kind=args.kind,
            front=args.front,
            back=args.back,
            subskill_id=args.subskill,
            facet_id=args.facet,
            misconception_id=args.misconception,
            sibling_group=args.sibling_group,
            hint=args.hint or "",
            explanation=args.explanation or "",
            tags=args.tag or [],
            contrast=contrast,
            audio=audio,
            origin_wrong_answer=args.origin_wrong or "",
            created_turn=session.turn if session is not None else 0,
        )
        card_store.save(deck)
        if args.json:
            print(json.dumps(card.to_dict(), indent=2, ensure_ascii=False))
        else:
            sub_txt = f" [{card.subskill_id}]" if card.subskill_id else ""
            print(f"Added card {card.id} ({card.kind}){sub_txt} to '{slug}'.")
        return 0

    if action == "list":
        slug = sanitize_slug(args.slug)
        session = _load_session_optional(session_store, slug)
        deck = card_store.load(slug, session=session, create_if_missing=True)
        if not args.force:
            budget_err = check_mint_budget(deck, session=session, sibling_group=args.sibling_group)
            if budget_err:
                raise ValueError(budget_err)
        cards = list(deck.cards)
        if args.status != "all":
            cards = [c for c in cards if c.status == args.status]
        if args.subskill:
            cards = [c for c in cards if c.subskill_id == args.subskill]
        if args.due:
            now_dt = datetime.now(timezone.utc)
            today_key = study_day_key(now_dt)
            cards = [c for c in cards if is_card_eligible_now(c, now_dt, today_key)]
        if args.leeches:
            cards = [c for c in cards if c.leech]
        if args.flagged:
            cards = [c for c in cards if c.is_flagged()]
        if args.json:
            print(json.dumps([c.to_dict() for c in cards], indent=2, ensure_ascii=False))
            return 0
        if not cards:
            print(f"No matching cards in '{slug}'.")
            return 0
        for c in cards:
            flags = []
            if c.leech:
                flags.append("LEECH")
            if c.is_flagged():
                flags.append("FLAGGED")
            if c.subskill_unlinked:
                flags.append("UNLINKED")
            tag_s = f" [{' '.join(flags)}]" if flags else ""
            print(
                f"  {c.id}  {c.kind:<13} {c.status:<7} {c.fsrs_state:<10} "
                f"S={c.stability:<5.1f} laps={c.lapses:<2} {c.subskill_id or '-':<18}{tag_s}  {c.front[:48]}"
            )
        return 0

    if action == "due":
        slug = sanitize_slug(args.slug) if args.slug else None
        q = build_daily_queue(
            session_store.state_dir,
            course_slug=slug,
            include_overflow=args.all,
        )
        cards = q["cards"][: args.limit] if args.limit else q["cards"]
        if args.json:
            print(
                json.dumps(
                    {
                        "total_due": q["total_due"],
                        "capped_count": q["capped_count"],
                        "overflow_available": q["overflow_available"],
                        "est_minutes": q["est_minutes"],
                        "courses": q["courses"],
                        "cards": [c.to_dict() for c in cards],
                    },
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        if not cards:
            print("All caught up — no cards due.")
            return 0
        print(
            f"Due queue: {len(cards)} shown of {q['total_due']} due "
            f"(~{q['est_minutes']} min"
            + (f", +{q['overflow_available']} overflow" if q["overflow_available"] else "")
            + ")"
        )
        for c in cards:
            print(f"  {c.slug}/{c.id}  ({c.kind}, {c.fsrs_state}, laps={c.lapses})  {c.front[:60]}")
        return 0

    if action in ("leeches", "inbox"):
        slugs = [sanitize_slug(args.slug)] if args.slug else card_store.list_slugs()
        items: list[dict[str, Any]] = []
        for slug in slugs:
            session = _load_session_optional(session_store, slug)
            if session is not None:
                sig = course_card_signals(session_store.state_dir, session)
                if not sig:
                    continue
                if action == "leeches":
                    if sig["leeches"]:
                        items.append({"slug": slug, "leeches": sig["leeches"]})
                else:
                    if sig["flagged"] or sig["leeches"] or sig["retire_candidates"]:
                        items.append(
                            {
                                "slug": slug,
                                "flagged": sig["flagged"],
                                "leeches": sig["leeches"],
                                "retire_candidates": sig["retire_candidates"],
                            }
                        )
            else:
                deck = card_store.load(slug, create_if_missing=True)
                leeches = [card_summary(c) for c in deck.active_cards() if c.leech]
                flagged = [card_summary(c) for c in deck.active_cards() if c.is_flagged()]
                if action == "leeches" and leeches:
                    items.append({"slug": slug, "leeches": leeches})
                elif action == "inbox" and (leeches or flagged):
                    items.append({"slug": slug, "flagged": flagged, "leeches": leeches, "retire_candidates": []})
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return 0
        if not items:
            print(f"No {action} items.")
            return 0
        for row in items:
            print(f"[{row['slug']}]")
            for c in row.get("flagged", []):
                print(f"  FLAG  {c['id']} ({c['subskill_id'] or '-'}): {c['front']} | note: {c.get('flag_note') or '(none)'}")
            for c in row.get("leeches", []):
                mistakes = "; ".join(
                    f"typed={m.get('typed')!r} (r={m.get('rating')})"
                    for m in c.get("recent_mistakes", [])
                )
                print(
                    f"  LEECH {c['id']} ({c['subskill_id'] or '-'}, lapses={c['lapses']}): {c['front']}"
                    + (f" | mistakes: {mistakes}" if mistakes else "")
                )
            for c in row.get("retire_candidates", []):
                print(f"  RETIRE-READY {c['id']} ({c['subskill_id']}, S={c['stability']}d): {c['front']}")
        return 0

    if action == "edit":
        slug = sanitize_slug(args.slug)
        deck = card_store.load(slug)
        audio_patch = {
            k: v
            for k, v in {
                "text": args.audio_text,
                "text_b": args.audio_text_b,
                "hanzi": args.hanzi,
                "pinyin": args.pinyin,
                "sandhi_pinyin": args.sandhi_pinyin,
                "english": args.english,
            }.items()
            if v is not None
        }
        contrast_patch: Optional[dict[str, str]] = None
        if args.left or args.right:
            contrast_patch = {}
            if args.left:
                ll, lb, ln = _parse_contrast_arg(args.left, "A")
                contrast_patch.update({"left_label": ll, "left_body": lb, "left_note": ln})
            if args.right:
                rl, rb, rn = _parse_contrast_arg(args.right, "B")
                contrast_patch.update({"right_label": rl, "right_body": rb, "right_note": rn})
        card = edit_card(
            deck,
            args.card_id,
            reason=args.reason,
            front=args.front,
            back=args.back,
            hint=args.hint,
            explanation=args.explanation,
            audio_patch=audio_patch or None,
            contrast_patch=contrast_patch,
            resolve_flag=args.resolve_flag,
            clear_leech=args.clear_leech,
        )
        card_store.save(deck)
        print(f"Updated card {card.id} (rev #{len(card.revisions)}): {args.reason}")
        return 0

    if action == "split":
        slug = sanitize_slug(args.slug)
        deck = card_store.load(slug)
        parent = deck.get_card(args.card_id)
        parent_lang = str((parent.audio or {}).get("lang") or "zh-CN")
        children_specs = [
            _parse_child_spec(raw, child_kind=args.child_kind, lang=parent_lang)
            for raw in (args.child or [])
        ]
        parent, children = split_card(deck, args.card_id, children=children_specs, reason=args.reason)
        card_store.save(deck)
        child_ids = ", ".join(c.id for c in children)
        print(f"Split {parent.id} (retired) -> {child_ids}: {args.reason}")
        return 0

    if action == "retire":
        slug = sanitize_slug(args.slug)
        deck = card_store.load(slug)
        card = retire_card(deck, args.card_id, reason=args.reason, superseded_by=args.superseded_by)
        card_store.save(deck)
        print(f"Retired card {card.id}: {card.retired_reason}")
        return 0

    if action == "flag":
        slug = sanitize_slug(args.slug)
        deck = card_store.load(slug)
        card = flag_card(deck, args.card_id, note=args.note or "")
        card_store.save(deck)
        print(f"Flagged card {card.id}: {args.note or '(no note)'}")
        return 0

    if action == "credit":
        slug = sanitize_slug(args.slug)
        session = _load_session_optional(session_store, slug)
        deck = card_store.load(slug, session=session)
        ok, msg, revlog = credit_card_from_chat(deck, args.card_id, session=session, note=args.note or "")
        if not ok:
            print(msg)
            return 1
        card_store.save(deck)
        if revlog:
            card_store.append_revlog(slug, revlog)
        print(msg)
        return 0

    if action == "review-cli":
        slug = sanitize_slug(args.slug)
        session = _load_session_optional(session_store, slug)
        deck = card_store.load(slug, session=session)
        card = deck.get_card(args.card_id)
        typed_mismatch = False
        if args.typed and (card.audio or {}).get("pinyin"):
            d = diff_pinyin(
                str(card.audio["pinyin"]),
                args.typed,
                sandhi_pinyin=str(card.audio.get("sandhi_pinyin") or "") or None,
            )
            typed_mismatch = not d["exact_match"]
        card, revlog = review_card(
            deck,
            args.card_id,
            rating=args.rating,
            source="cli",
            typed=args.typed or "",
            ms=args.ms,
            typed_mismatch=typed_mismatch,
        )
        card_store.save(deck)
        card_store.append_revlog(slug, revlog)
        ivl = format_interval(card.scheduled_days)
        leech_txt = " [LEECH TRIGGERED]" if revlog.get("leech_triggered") else ""
        print(f"Reviewed {card.id} -> {RATING_LABELS[args.rating]} (next: {ivl}, S={card.stability:.2f}d){leech_txt}")
        return 0

    if action == "tts-status":
        info = tts_status(session_store.state_dir, lang=args.lang)
        if args.json:
            print(json.dumps(info, indent=2, ensure_ascii=False))
            return 0
        hw = info["hardware"]
        hw_txt = f"{hw['os']} {hw['arch']}" + (f" ({hw['ram_gb']}GB RAM)" if hw.get("ram_gb") else "")
        print(f"Active TTS backend: {info['active_backend']} | Hardware: {hw_txt}")
        if info.get("model"):
            print(f"Model: {info['model']}")
        if info["voices"]:
            print(f"Voices ({args.lang}): {', '.join(info['voices'])}")
        print(f"Detected backends: {', '.join(info['detected_backends']) or 'none'}")
        if info["needs_onboarding"]:
            print("")
            print(info["onboarding_guidance"])
        return 0

    if action == "tts-config":
        existing = load_tts_config(session_store.state_dir)
        # Start fresh when switching backends so stale model/voices/url don't leak across backends
        cfg = dict(existing) if existing.get("backend") == args.backend else {}
        cfg["backend"] = args.backend
        if args.model is not None:
            cfg["model"] = args.model
        elif args.backend == "elevenlabs" and not cfg.get("model"):
            cfg["model"] = DEFAULT_ELEVENLABS_MODEL
        elif args.backend == "mlx_qwen" and not cfg.get("model"):
            cfg["model"] = DEFAULT_QWEN_MODEL
        if args.python is not None:
            cfg["python"] = args.python
        if args.url is not None:
            cfg["url"] = args.url
        if getattr(args, "api_key_file", None):
            key_path = Path(args.api_key_file).expanduser()
            if not key_path.exists():
                raise FileNotFoundError(f"API key file not found: {key_path}")
            cfg["api_key"] = key_path.read_text(encoding="utf-8").strip()
        elif args.api_key is not None:
            cfg["api_key"] = args.api_key.strip()
        if args.voices is not None:
            cfg["voices"] = [v.strip() for v in args.voices.split(",") if v.strip()]
        if args.backend in ("edge", "none"):
            cfg.pop("model", None)
            cfg.pop("python", None)
            cfg.pop("url", None)
            cfg.pop("api_key", None)
        path = save_tts_config(cfg, session_store.state_dir)
        info = tts_status(session_store.state_dir, lang=args.lang)
        print(f"Saved TTS config -> {path} (active={info['active_backend']})")
        if info.get("model"):
            print(f"Model: {info['model']}")
        if info["voices"]:
            print(f"Voices ({args.lang}): {', '.join(info['voices'])}")
        return 0

    if action == "speak":
        slug = sanitize_slug(args.slug)
        info = tts_status(session_store.state_dir, lang=args.lang)
        backend = info["active_backend"]
        if backend == "none":
            raise RuntimeError(info["onboarding_guidance"])
        voices = pick_voices(args.lang, backend=backend, state_dir=session_store.state_dir)
        chosen_voice = ""
        if args.voice and args.voice != "auto":
            chosen_voice = args.voice
        elif voices:
            chosen_voice = voices[args.voice_index % len(voices)]
        model_id = str(info.get("model") or "")
        context = str(getattr(args, "context", None) or "")
        out = Path(args.out) if args.out else audio_cache_path(
            session_store.state_dir,
            slug,
            text=args.text,
            lang=args.lang,
            voice=chosen_voice,
            rate=args.rate,
            backend=backend,
            model=model_id,
            context=context,
        )
        result = synthesize_wav(
            args.text,
            out,
            lang=args.lang,
            voice=chosen_voice or None,
            voice_index=args.voice_index,
            rate=args.rate,
            context=context or None,
            state_dir=session_store.state_dir,
            backend=backend,
        )
        if result is None:
            raise RuntimeError(
                f"Neural TTS backend '{backend}' failed to synthesize '{args.lang}'. "
                "Run './tutor cards tts-status' to inspect or switch backends."
            )
        # Record a lightweight speak receipt so language advisor knows blind audio ran
        session = _load_session_optional(session_store, slug)
        try:
            deck = card_store.load(slug, session=session, create_if_missing=True)
            deck.last_speak_turn = session.turn if session is not None else 0
            deck.last_speak_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
            card_store.save(deck)
        except (OSError, ValueError, RuntimeError):
            pass
        print(str(result.resolve()))
        return 0

    raise ValueError(f"Unknown cards action: {action}")


def _cmd_review(args: argparse.Namespace, session_store: SessionStore) -> int:
    return serve_reviewer(
        session_store.state_dir,
        course_slug=args.slug,
        port=args.port,
        lan=args.lan,
        open_browser=not args.no_open,
    )


def register_card_subcommands(sub: argparse._SubParsersAction) -> None:
    """Attach `cards` and `review` subcommands onto Elenchus's main argparse tree."""
    sp = sub.add_parser("cards", help="Manage dynamic FSRS flashcards, audio clips, and leech triage")
    csub = sp.add_subparsers(dest="cards_action", required=True)

    c_add = csub.add_parser("add", help="Mint a new flashcard linked to a subskill/facet/misconception")
    c_add.add_argument("slug")
    c_add.add_argument("subskill", nargs="?", default=None, help="Parent subskill id (optional)")
    c_add.add_argument("--kind", choices=list(CARD_KINDS), default="basic")
    c_add.add_argument("--front", required=True)
    c_add.add_argument("--back", required=True)
    c_add.add_argument("--facet", default=None)
    c_add.add_argument("--misconception", default=None)
    c_add.add_argument("--sibling-group", default=None, help="Bury same-day siblings (e.g. listen/produce pair)")
    c_add.add_argument("--hint", default="")
    c_add.add_argument("--explanation", default="")
    c_add.add_argument("--origin-wrong", default="", help="Learner's original wrong answer that motivated this card")
    c_add.add_argument("--left", default=None, help="Contrast left side 'Label|Body[|RevealNote]'")
    c_add.add_argument("--right", default=None, help="Contrast right side 'Label|Body[|RevealNote]'")
    c_add.add_argument("--audio-text", default=None, help="Spoken target text synthesized for slot A")
    c_add.add_argument("--audio-text-b", default=None, help="Spoken target text synthesized for slot B (tone_pair)")
    c_add.add_argument("--audio-file", default=None, help="Import a local WAV/MP3/M4A clip into opaque cache (native speech or music ear drill)")
    c_add.add_argument("--audio-file-b", default=None, help="Import slot B local clip for A/B comparison")
    c_add.add_argument("--lang", default="zh-CN", help="Audio locale (default: zh-CN)")
    c_add.add_argument("--rate", type=float, default=1.0, help="Base audio speed multiplier (default: 1.0)")
    c_add.add_argument("--hanzi", default=None)
    c_add.add_argument("--pinyin", default=None)
    c_add.add_argument("--sandhi-pinyin", default=None)
    c_add.add_argument("--english", default=None)
    c_add.add_argument("--literal", default=None)
    c_add.add_argument("--hanzi-b", default=None)
    c_add.add_argument("--pinyin-b", default=None)
    c_add.add_argument("--english-b", default=None)
    c_add.add_argument("--tag", action="append", default=[])
    c_add.add_argument("--force", action="store_true", help="Override per-sitting mint budget cap (explicit user request)")
    c_add.add_argument("--json", action="store_true")

    c_ls = csub.add_parser("list", help="List cards for a course")
    c_ls.add_argument("slug")
    c_ls.add_argument("--status", choices=["active", "suspended", "retired", "all"], default="active")
    c_ls.add_argument("--subskill", default=None)
    c_ls.add_argument("--due", action="store_true")
    c_ls.add_argument("--leeches", action="store_true")
    c_ls.add_argument("--flagged", action="store_true")
    c_ls.add_argument("--json", action="store_true")

    c_due = csub.add_parser("due", help="Preview time-boxed daily due queue (one course or all)")
    c_due.add_argument("slug", nargs="?", default=None)
    c_due.add_argument("--all", action="store_true", help="Include overflow beyond daily cap")
    c_due.add_argument("--limit", type=int, default=0)
    c_due.add_argument("--json", action="store_true")

    c_leech = csub.add_parser("leeches", help="Inspect leech cards with recent mistake logs")
    c_leech.add_argument("slug", nargs="?", default=None)
    c_leech.add_argument("--json", action="store_true")

    c_inbox = csub.add_parser("inbox", help="Inspect flagged cards, leeches, and retirement candidates")
    c_inbox.add_argument("slug", nargs="?", default=None)
    c_inbox.add_argument("--json", action="store_true")

    c_edit = csub.add_parser("edit", help="Rewrite a card in place while preserving FSRS history")
    c_edit.add_argument("slug")
    c_edit.add_argument("card_id")
    c_edit.add_argument("--reason", required=True)
    c_edit.add_argument("--front", default=None)
    c_edit.add_argument("--back", default=None)
    c_edit.add_argument("--hint", default=None)
    c_edit.add_argument("--explanation", default=None)
    c_edit.add_argument("--audio-text", default=None)
    c_edit.add_argument("--audio-text-b", default=None)
    c_edit.add_argument("--hanzi", default=None)
    c_edit.add_argument("--pinyin", default=None)
    c_edit.add_argument("--sandhi-pinyin", default=None)
    c_edit.add_argument("--english", default=None)
    c_edit.add_argument("--left", default=None, help="Update contrast left side 'Label|Body[|RevealNote]'")
    c_edit.add_argument("--right", default=None, help="Update contrast right side 'Label|Body[|RevealNote]'")
    c_edit.add_argument("--resolve-flag", action="store_true")
    c_edit.add_argument("--clear-leech", action="store_true")

    c_split = csub.add_parser("split", help="Retire an overloaded card and mint 2+ focused child cards")
    c_split.add_argument("slug")
    c_split.add_argument("card_id")
    c_split.add_argument("--reason", required=True)
    c_split.add_argument("--child-kind", choices=list(CARD_KINDS), default=None, help="Optional explicit kind for child cards")
    c_split.add_argument("--child", action="append", required=True, help="Child card 'front|back[|hint[|audio_text]]'")

    c_ret = csub.add_parser("retire", help="Retire a mastered or superseded card while keeping history")
    c_ret.add_argument("slug")
    c_ret.add_argument("card_id")
    c_ret.add_argument("--reason", required=True)
    c_ret.add_argument("--superseded-by", default=None)

    c_flag = csub.add_parser("flag", help="Flag a card for tutor rewrite or diagnosis")
    c_flag.add_argument("slug")
    c_flag.add_argument("card_id")
    c_flag.add_argument("--note", default="")

    c_cred = csub.add_parser("credit", help="Grant Good-equivalent FSRS credit from cold chat production")
    c_cred.add_argument("slug")
    c_cred.add_argument("card_id")
    c_cred.add_argument("--note", default="")

    c_rev = csub.add_parser("review-cli", help="Record an FSRS review grade (1..4) from CLI")
    c_rev.add_argument("slug")
    c_rev.add_argument("card_id")
    c_rev.add_argument("--rating", type=int, choices=[1, 2, 3, 4], required=True)
    c_rev.add_argument("--typed", default="")
    c_rev.add_argument("--ms", type=int, default=0)

    c_spk = csub.add_parser("speak", help="Synthesize an opaque blind WAV clip for chat listening drills")
    c_spk.add_argument("slug")
    c_spk.add_argument("--text", required=True)
    c_spk.add_argument("--lang", default="zh-CN")
    c_spk.add_argument("--voice", default="auto")
    c_spk.add_argument("--voice-index", type=int, default=0)
    c_spk.add_argument("--rate", type=float, default=1.0)
    c_spk.add_argument("--context", default=None, help="Optional preceding dialogue line for natural prosody (ElevenLabs previous_text)")
    c_spk.add_argument("--out", default=None)

    c_ts = csub.add_parser("tts-status", help="Inspect active neural TTS backend, hardware, and onboarding guidance")
    c_ts.add_argument("--lang", default="zh-CN")
    c_ts.add_argument("--json", action="store_true")

    c_tc = csub.add_parser("tts-config", help="Persist chosen neural TTS backend into state/audio/tts.json")
    c_tc.add_argument("--backend", choices=list(VALID_TTS_BACKENDS), required=True)
    c_tc.add_argument("--model", default=None, help="Model ID (e.g. eleven_v4_turbo, eleven_v4, or mlx-community/Qwen3-TTS-12Hz-1.7B-CustomVoice-8bit)")
    c_tc.add_argument("--python", default=None, help="Path to mlx-audio venv python binary")
    c_tc.add_argument("--url", default=None, help="OpenAI-compatible /v1/audio/speech URL for --backend http")
    c_tc.add_argument("--api-key", default=None, help="API key for --backend elevenlabs or http (prefer ELEVENLABS_API_KEY env or --api-key-file)")
    c_tc.add_argument("--api-key-file", default=None, help="Read API key cleanly from a local file (stored in gitignored 0600 state/audio/tts.json)")
    c_tc.add_argument("--voices", default=None, help="Comma-separated voice names or IDs override")
    c_tc.add_argument("--lang", default="zh-CN")

    sp.set_defaults(func=_cmd_cards, read_only=True)

    sp_rev = sub.add_parser("review", help="Launch The Listening Room local flashcard & audio reviewer")
    sp_rev.add_argument("slug", nargs="?", default=None, help="Optional course slug (default: all courses)")
    sp_rev.add_argument("--port", type=int, default=8765, help="Local port (default: 8765)")
    sp_rev.add_argument("--lan", action="store_true", help="Bind 0.0.0.0 so your phone on local Wi-Fi/Tailscale can open it")
    sp_rev.add_argument("--no-open", action="store_true", help="Do not auto-open browser")
    sp_rev.set_defaults(func=_cmd_review, read_only=True)
