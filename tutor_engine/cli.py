"""Command-line interface for the Elenchus Socratic Tutor engine."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

from . import review
from .advisor import next_action
from .assessment import (
    apply_diagnostic_placement,
    apply_user_requested_override,
    eligibility_guidance,
    promote_subskill,
    record_check,
    record_diagnostic_question,
    record_explanation,
    start_final_assessment,
)
from .curriculum import (
    add_facet,
    add_misconception,
    add_prereq,
    add_subskill,
    add_thesis,
    answer_destination,
    facet_coverage_summary,
    flatten_branches,
    remove_encompass,
    remove_prereq,
    remove_subskill,
    resolve_misconception,
    set_destination,
    set_encompass,
    set_focus,
    switch_branch,
    update_thesis,
)
from .files import atomic_write
from .graph_widget import (
    graph_output_path,
    render_interactive_graph_html,
    sync_graph_artifact,
)
from .models import (
    VALID_DEVIL_ADVOCATE,
    VALID_DIFFICULTIES,
    VALID_KINDS,
    VALID_MODES,
    VALID_OPEN_FLAWS,
    VALID_OUTCOMES,
    VALID_RECALL_MODES,
    VALID_THESIS_STATUSES,
    Session,
    Subskill,
    clip,
    utc_now_iso,
)
from .renderer import (
    destination_lines,
    render_learner_profile,
    render_resume,
    render_skill_map,
    render_summary,
    render_verbose_status,
)
from .storage import SessionStore, project_state_dir, sanitize_slug
from .sync import OFFLINE, Lessons, SyncConflict


def _parse_kv(raw: str, sep: str = ":") -> tuple[str, str]:
    if sep not in raw:
        raise ValueError(f"Expected 'id{sep}Name' format, got {raw!r}.")
    left, right = raw.split(sep, 1)
    return left.strip(), right.strip()


def _skill_id(session: Session, raw: str) -> str:
    """Turn 'branch/id', the way init's --subskill writes a skill, into its id. Anything else comes back unchanged."""
    branch, slash, sid = raw.partition("/")
    if not (slash and branch.strip() and sid.strip()):
        return raw
    named = (sanitize_slug(branch), sanitize_slug(sid))
    return next((s.id for s in session.subskills if (s.branch, s.id) == named), raw)


def _drop_branch_prefixes(args: argparse.Namespace, store: SessionStore) -> None:
    """Let every command on a saved course name a skill as 'branch/id'."""
    if args.command == "init":
        return
    values = {name: getattr(args, name, None) for name in ("subskill", "prereq", "target", "focus", "levels")}
    typed = {name: value for name, value in values.items() if value and "/" in str(value)}
    if not typed:
        return
    session = store.load(args.slug)

    def plain(raw: str) -> str:
        sid, equals, level = raw.partition("=")  # place takes 'id=level'
        return _skill_id(session, sid) + equals + level

    for name, value in typed.items():
        setattr(args, name, [plain(raw) for raw in value] if isinstance(value, list) else plain(value))


def _snake(value: str) -> str:
    """Accept 'flaw-find' for 'flaw_find'."""
    return value.replace("-", "_")


def _set_goal(session: Session, subskill_id: str, goal: str) -> Subskill:
    sub = session.get_subskill(subskill_id)
    if not goal.strip():
        raise ValueError(f"Pass an observable task for '{sub.id}'.")
    sub.description = goal.strip()
    return sub


def _cmd_init(args: argparse.Namespace, store: SessionStore) -> int:
    slug = sanitize_slug(args.slug)
    if store.exists(slug) and not args.overwrite:
        print(f"Error: session '{slug}' already exists. Pass --overwrite or pick another slug.", file=sys.stderr)
        return 1

    if not args.topic:
        print("Error: --topic is required.", file=sys.stderr)
        return 1
    if not args.mode:
        print(
            "Error: --mode exact|open is required (tutor judgment call: "
            "'exact' for formally/empirically verifiable topics, 'open' for interpretive/contested domains).",
            file=sys.stderr,
        )
        return 1
    if not args.subskill:
        print("Error: provide at least one --subskill 'id:Name' (4-10 recommended).", file=sys.stderr)
        return 1

    branches: dict[str, str] = {}
    branch_short_names: dict[str, str] = {}
    for b_raw in args.branch or []:
        bid_raw, bright = _parse_kv(b_raw, ":")
        bid = sanitize_slug(bid_raw)
        if "|" in bright:
            bname, bshort = (part.strip() for part in bright.split("|", 1))
        else:
            bname, bshort = bright, ""
        branches[bid] = bname
        if bshort:
            branch_short_names[bid] = bshort

    subskills: list[Subskill] = []
    seen_ids: set[str] = set()
    for s_raw in args.subskill:
        left, right = _parse_kv(s_raw, ":")
        if "|" in right:
            name, short_name = (part.strip() for part in right.split("|", 1))
        else:
            name, short_name = right, ""
        branch: Optional[str] = None
        if "/" in left:
            b_part, sid_part = left.split("/", 1)
            branch = sanitize_slug(b_part)
            sid = sanitize_slug(sid_part)
            if branch not in branches:
                branches[branch] = branch.replace("-", " ").title()
        else:
            sid = sanitize_slug(left)
        if sid in seen_ids:
            raise ValueError(f"Duplicate subskill id: {sid}")
        seen_ids.add(sid)
        subskills.append(Subskill(id=sid, name=name, short_name=short_name, branch=branch))

    if branches and any(s.branch is None for s in subskills):
        raise ValueError("Cannot mix branched ('branch/id:Name') and unbranched ('id:Name') subskills.")

    active_branch = sanitize_slug(args.active_branch) if args.active_branch else None
    if branches and not active_branch:
        active_branch = next(iter(branches.keys()))
    if active_branch and not any(s.branch == active_branch for s in subskills):
        raise ValueError(f"Active branch '{active_branch}' has no subskills.")

    now = utc_now_iso()
    session = Session(
        slug=slug,
        topic=args.topic,
        created_at=now,
        updated_at=now,
        mode=args.mode,
        embodied=bool(args.embodied),
        target_level=args.target,
        phase="diagnostic",
        difficulty="normal",
        active_branch=active_branch,
        branches=branches,
        branch_short_names=branch_short_names,
        external_prereqs=list(args.external_prereq or []),
        subskills=subskills,
    )

    def skill(raw: str) -> str:
        return _skill_id(session, raw) if "/" in raw else sanitize_slug(raw)

    for goal_raw in args.goal or []:
        sid, goal = _parse_kv(goal_raw)
        _set_goal(session, skill(sid), goal)
    if args.destination is not None:
        set_destination(session, args.destination)

    prereq_count = 0
    for pr_raw in args.prereq or []:
        target_sid, prereqs_csv = _parse_kv(pr_raw, ":")
        for pid in (p.strip() for p in prereqs_csv.split(",") if p.strip()):
            add_prereq(session, skill(target_sid), skill(pid))
            prereq_count += 1

    encompass_count = 0
    for enc_raw in args.encompass or []:
        parts = [p.strip() for p in enc_raw.split(":", 2)]
        if len(parts) != 3 or not all(parts):
            raise ValueError(f"Expected 'subskill:target:weight', got {enc_raw!r}")
        set_encompass(session, skill(parts[0]), skill(parts[1]), float(parts[2]))
        encompass_count += 1

    facet_count = 0
    for fa_raw in args.facet or []:
        parts = [p.strip() for p in fa_raw.split(":", 2)]
        if len(parts) != 3 or not all(parts):
            raise ValueError(f"Expected 'subskill:facet_id:description', got {fa_raw!r}")
        add_facet(session, skill(parts[0]), sanitize_slug(parts[1]), parts[2])
        facet_count += 1

    if args.link:
        session.graph_artifact = str(graph_output_path(args.link))

    path = store.save(session, overwrite=args.overwrite)
    print(f"Initialized session '{session.slug}' ({session.topic}) -> {path}")
    extras = []
    if session.embodied:
        extras.append("Embodied: on")
    if prereq_count:
        extras.append(f"Prereqs: {prereq_count}")
    if encompass_count:
        extras.append(f"Encompass: {encompass_count}")
    if facet_count:
        extras.append(f"Facets: {facet_count}")
    extra_txt = (" | " + " | ".join(extras)) if extras else ""
    print(
        f"Phase: diagnostic | Mode: {session.mode} | "
        f"Target: {session.target_level}/5 | Subskills: {len(session.active_subskills())}{extra_txt}"
    )
    if args.link:
        print(f"Linked graph artifact -> {session.graph_artifact}")
    if not session.branches and len(session.subskills) >= 10:
        print(
            "Tip: 10+ flat subskills — consider consolidating overlapping nodes into --facet items, "
            "or splitting into a 2-level --branch tree if the topic genuinely spans broad domains/tiers."
        )
    no_goal = [s.id for s in session.subskills if not s.description]
    if no_goal:
        print(
            f"Tip: no goal yet for {', '.join(no_goal)}. "
            f"Set each with: ./tutor subskill goal {session.slug} <id> 'observable task'"
        )
    print("")
    _print_next_action(session)
    return 0


def _damage_warnings(damaged: list[tuple[str, str]]) -> list[str]:
    return [
        f"Warning: damaged session '{slug}' ({reason}). "
        + (
            "Fix file permissions or move the entry aside."
            if reason.startswith("cannot read file:")
            else f"Run './tutor recover {slug}' to restore."
        )
        for slug, reason in damaged
    ]


def _warn_damaged(damaged: list[tuple[str, str]], room: float = float("inf")) -> float:
    """Print the warnings that fit and return the bytes they took."""
    warnings = _fit(_damage_warnings(damaged), room, "Warnings that did not fit here: {}. Run './tutor list' to see them all.")
    for warning in warnings:
        print(warning, file=sys.stderr)
    return _size(warnings)


def _cmd_list(args: argparse.Namespace, store: SessionStore) -> int:
    _print_courses(*store.scan_sessions())
    return 0


def _size(texts: list[str]) -> int:
    """Bytes these take when each is printed on its own."""
    return sum(len(text.encode("utf-8", "surrogatepass")) + 1 for text in texts)


def _fit(blocks: list[str], room: float, note: str) -> list[str]:
    """Keep the leading blocks that fit, then say how many were left out if that fits too."""
    if _size(blocks) <= room:
        return blocks
    room -= _size([note.format(len(blocks))])
    if room < 0:
        return []
    kept = []
    for block in blocks:
        room -= _size([block])
        if room < 0:
            break
        kept.append(block)
    return [*kept, note.format(len(blocks) - len(kept))]


def _print_courses(
    sessions: list[Session], damaged: list[tuple[str, str]], room: float = float("inf")
) -> float:
    """List the courses, newest first, and return the room left over."""
    if not sessions and not damaged:
        print("No sessions yet. Run './tutor init <slug> ...' to start.")
        return room
    rows, notes = [], []
    for s in sessions:
        emb = " [embodied]" if s.embodied else ""
        off = "" if s.review_active else " [review inactive]"
        rows.append(
            f"  {s.slug:<28} {s.overall_pct():>3}%  "
            f"[{s.phase:<16}]  mode={s.mode:<5}  target={s.target_level}/5  turns={s.turn:<3}  {s.topic}{emb}{off}"
        )
    due = sum(len(review.eligible(s)) for s in sessions)
    if due:
        notes.append(f"Reviews due: {due}. Run './tutor review'.")
    if held := review.retention_line(sessions):
        notes.append(held)
    # Half at most, so a folder full of damaged files cannot push out the courses that still work.
    room -= _warn_damaged(damaged, room / 2) + _size(notes)
    rows = _fit(rows, room, "  (Courses that did not fit here: {}. Run './tutor list' to see them all.)")
    for line in rows + notes:
        print(line)
    return room - _size(rows)


# Claude Code shows only the first 2 KB of a command that prints more than 30,000 bytes (not characters).
START_LIMIT = 30_000
# Antigravity cuts the middle out of command output past about 9,800 bytes.
AGY_START_LIMIT = 9_500
KNOWN = "\nWHAT THEY ALREADY KNOW (build on it, do not re-teach it):"
KNOWN_LEFT_OUT = (
    "(Courses that did not fit here: {}. "
    "If the new subject builds on one, run './tutor profile --brief --only <slug>'.)"
)

RULES = Path(__file__).resolve().parents[1] / ".agents/skills/socratic-tutor/references/tutor-extensions.md"
NEW_COURSE = """NEW COURSE (everything in one call; repeat a flag for each item):
./tutor init <slug> --topic "Title" --mode exact|open --target 4 [--embodied] \\
  --subskill "id:Full Name|Short Label" --goal "id:something you could watch them do" \\
  --prereq "id:earlier1,earlier2" --facet "id:facet-id:one part of the skill" \\
  --destination "the question the course ends on"
Several branches: add --branch "b1:Full Name|Short Label" and write skills as "b1/id:Full Name|Short Label".
Optional: --external-prereq "...", --encompass "id:other-id:0.75" (how much practising id also practises other-id)."""


def _words(text: str) -> set[str]:
    return {word for raw in text.lower().split() if (word := raw.strip(".,:;!?()'\""))}


def _output_limit() -> int:
    return AGY_START_LIMIT if os.environ.get("ANTIGRAVITY_AGENT") else START_LIMIT


def _resume_in_start(top: list[str], session: Session, limit: int, inline_rules: bool) -> int:
    header = f"RESUMING {session.slug}\n"
    summary = render_resume(session)
    action = _format_next_action(session)
    body = summary + "\n" + action
    print(header)
    if _size([*top, header]) + len(body.encode("utf-8", "surrogatepass")) <= limit:
        print(body, end="")
        return 0
    if inline_rules:
        print(f"Course context did not fit here. Run './tutor resume {session.slug}' next.")
        return 0
    note = f"Course summary did not fit here (run './tutor map {session.slug}' for levels).\n"
    if _size([*top, header, note]) + len(action.encode("utf-8", "surrogatepass")) <= limit:
        print(note)
        print(action, end="")
    else:
        print(f"Course context did not fit here. Run './tutor next {session.slug}' next.")
    return 0


def _cmd_start(args: argparse.Namespace, store: SessionStore) -> int:
    """Everything a tutor needs before its first message, in one call."""
    inline_rules = not os.environ.get("ANTIGRAVITY_AGENT")
    limit = _output_limit()
    if inline_rules:
        rules = RULES.read_text(encoding="utf-8")
    else:
        rules = f"RULES: before you reply, read all of {RULES} with your file reader. It does not fit in this output."
    top = [rules, "=" * 80]
    if store.state_dir == project_state_dir():
        folder = store.state_dir.parent
        top.append(
            f"Progress is saved in this project's files so any thread can continue the course. Keep notes in "
            f"{folder}/state/ and exercises in {folder}/exercises/, not in the cloned repo.\n"
        )
    print("\n".join(top))
    asked = " ".join(args.course).lower()
    words = _words(asked)
    if re.fullmatch(r"[a-z0-9_-]+", asked) and store.session_path(asked).stem == asked and store.exists(asked):
        return _resume_in_start(top, store.load(asked), limit, inline_rules)
    sessions, damaged = store.scan_sessions()
    found = [s for s in sessions if words and words <= _words(s.topic) | {s.slug, *re.split("[-_]", s.slug)}]
    if len(found) == 1:
        return _resume_in_start(top, found[0], limit, inline_rules)
    heading = "SAVED COURSES (continue one with './tutor resume <slug>'):"
    if words:
        heading = (
            f"{'Several courses match' if found else 'No saved course matches'} '{' '.join(args.course)}'.\n{heading}"
        )
    print(heading)
    reserved = _size([KNOWN_LEFT_OUT.format(len(sessions))])
    room = limit - _size([*top, heading, KNOWN, "\n" + NEW_COURSE]) - reserved
    room = _print_courses(sessions, damaged, room) + reserved
    if sessions:
        print(KNOWN)
        known = [render_learner_profile([s], brief=True) for s in sessions]
        print("\n".join(_fit(known, room, KNOWN_LEFT_OUT)))
    print(f"\n{NEW_COURSE}")
    return 0


def _cmd_profile(args: argparse.Namespace, store: SessionStore) -> int:
    sessions = [store.load(args.only)] if args.only is not None else store.list_sessions()
    print(render_learner_profile(sessions, brief=args.brief))
    return 0


def _cmd_media(args: argparse.Namespace, store: SessionStore) -> int:
    # Here because it loads urllib, http, ssl and email, which no other command needs.
    from .media import search_wikimedia

    results = search_wikimedia(args.query, limit=args.limit, width=args.width)
    if not results:
        print(f"No matching Wikimedia Commons images found for {args.query!r}.")
        return 0
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
        return 0
    for i, item in enumerate(results, start=1):
        dims = f"{item['width']}x{item['height']}" if item["width"] and item["height"] else item["mime"]
        lic = f", {item['license']}" if item["license"] else ""
        print(f"[{i}] {item['title']}  ({dims}{lic})")
        print(f"    URL:  {item['url']}")
        if item["description"]:
            print(f"    Desc: {item['description']}")
    return 0


def _cmd_recover(args: argparse.Namespace, store: SessionStore) -> int:
    path = store.recover(args.slug, replace=args.replace)
    print(f"Restored session from its local recovery copy -> {path}")
    return 0


def _cmd_resume(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    print(render_resume(session))
    _print_next_action(session)
    return 0


def _cmd_map(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.verbose:
        print(render_verbose_status(session))
        print("")
        _print_next_action(session)
    else:
        print(render_skill_map(session, all_branches=args.all_branches))
    return 0


def _cmd_graph(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    snapshot_host = "codex" if args.codex else "claude" if args.claude else None
    if args.theme and not args.claude:
        raise ValueError("--theme only applies to a --claude snapshot.")
    if args.unlink:
        session.graph_artifact = None
        store.save(session)
        print(f"Unlinked interactive knowledge graph artifact for '{session.slug}'.")
        return 0
    if args.link:
        target = graph_output_path(args.link)
        session.graph_artifact = str(target)
        store.save(session)
        if target.exists():
            print(f"Linked and synced interactive knowledge graph -> {target}")
        else:
            print(
                f"Linked interactive knowledge graph -> {target} "
                "(will auto-sync once the artifact file is created)"
            )
        return 0
    if args.sync is not None:
        raw_path = args.sync or session.graph_artifact
        if not raw_path:
            raise ValueError(
                "No graph artifact linked yet. Pass '--sync <path>' or link one first via '--link <path>'."
            )
        target = graph_output_path(raw_path)
        if not target.exists():
            raise FileNotFoundError(f"Graph artifact not found at '{raw_path}'. Create it first via write_file.")
        if sync_graph_artifact(session, path=target) is None:
            raise FileNotFoundError(f"Graph artifact not found at '{raw_path}'. Create it first via write_file.")
        print(f"Synced interactive knowledge graph -> {target}")
        return 0
    if args.html or snapshot_host:
        path = args.codex or args.claude or args.html
        html_doc = render_interactive_graph_html(
            session,
            host=snapshot_host,
            theme=args.theme,
        )
        if path == "-":
            print(html_doc)
        else:
            out = graph_output_path(path, snapshot=bool(snapshot_host))
            if snapshot_host and session.graph_artifact and out == Path(session.graph_artifact).resolve():
                raise ValueError("Use a separate snapshot path to preserve the linked graph.")
            atomic_write(out, html_doc.encode("utf-8"))
            print(f"Generated interactive knowledge graph -> {out}")
        return 0
    raise ValueError("Specify --html, --codex, --claude, --link, --sync, or --unlink.")


def _format_next_action(session: Session, plan: Optional[dict[str, Any]] = None) -> str:
    if plan is None:
        plan = next_action(session)
    emb = ", embodied=on" if session.embodied else ""
    lines = [f"ACTION: {plan['action']} (phase={plan['phase']}, mode={session.mode}{emb})"]
    if plan.get("goal"):
        lines.append(f"GOAL: {plan['goal']}")
    lines.append(f"GUIDANCE: {plan['recommendation']}")
    if plan.get("missing_for_next_level"):
        lines.append("MISSING FOR NEXT LEVEL:")
        lines.extend(f"  - {item}" for item in plan["missing_for_next_level"])
    if plan.get("uncovered_facets"):
        lines.append("UNCOVERED FACETS:")
        sub = session.get_subskill(plan["subskill_id"])
        lines.extend(f"  - {fid}: {sub.facets.get(fid, '')}" for fid in plan["uncovered_facets"])
    if plan.get("open_misconceptions"):
        lines.append("OPEN MISCONCEPTIONS:")
        lines.extend(f"  - [{mc['id']}] {mc['description']}" for mc in plan["open_misconceptions"])
    if plan.get("active_theses"):
        lines.append("ACTIVE THESES:")
        for th in plan["active_theses"]:
            conf = f" ({int(th['confidence'] * 100)}%)" if th.get("confidence") is not None else ""
            lines.append(f"  - [{th['id']}]{conf} {th['claim']}")
    if plan.get("reply"):
        lines.append("REPLY:")
        lines.extend(f"  - {line}" for line in plan["reply"])
    if plan.get("log_with"):
        lines.append(f"LOG WITH: {plan['log_with']}")
        if "--recall" in plan["log_with"]:
            lines.append(
                "  partial if any part you asked for was vague, missing or \"I forget\", or you asked why and got no reason (odds, or the same answer again, are not one). "
                "prompted if your question or your last few messages gave any of it away."
            )
    return "\n".join(lines) + "\n"


def _print_next_action(session: Session, plan: Optional[dict[str, Any]] = None) -> None:
    print(_format_next_action(session, plan), end="")


def _cmd_next(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.json:
        print(json.dumps(next_action(session), indent=2))
    else:
        _print_next_action(session)
    return 0


def _remind_exchange(args: argparse.Namespace) -> None:
    if not (args.question and args.answer):
        print("Reminder: pass --question and --answer to save what you asked and what the learner said.")


def _cmd_diagnostic_q(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    record_diagnostic_question(
        session=session,
        subskill_id=args.subskill,
        outcome=args.outcome,
        summary=args.note,
        difficulty_band=args.band,
        question=args.question,
        answer=args.answer,
    )
    added_mcs = [add_misconception(session, args.subskill, desc) for desc in (args.add_mc or [])]
    store.save(session)
    print(
        f"Logged diagnostic Q#{len(session.diagnostic_log)} on '{args.subskill}': "
        f"outcome={args.outcome} ({args.band})"
    )
    for mc in added_mcs:
        print(f"Logged misconception {mc.id} on '{mc.subskill_id}': {mc.description}")
    _remind_exchange(args)
    print("")
    _print_next_action(session)
    return 0


def _cmd_place(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    placements: dict[str, int] = {}
    for pair in args.levels:
        sid, lvl_str = _parse_kv(pair, "=")
        placements[sid] = int(lvl_str)

    notes = apply_diagnostic_placement(session, placements=placements, focus_id=args.focus)
    if args.link:
        session.graph_artifact = str(graph_output_path(args.link))
    store.save(session)
    for n in notes:
        print(n)
    if args.link:
        print(f"Linked and synced interactive knowledge graph -> {session.graph_artifact}")
    print(render_skill_map(session))
    _print_opening_recap(session)
    print(f"Proposed starting focus: {session.current_focus} (let the user override).")
    print("")
    _print_next_action(session)
    return 0


def _print_opening_recap(session: Session) -> None:
    """What the learner is owed after the opening questions: a verdict on each answer, and which levels are guesses."""
    active = {s.id for s in session.active_subskills()}
    asked = [d for d in session.diagnostic_log if d.get("subskill_id") in active]
    verdict = {"pass": "right", "partial": "half right", "fail": "wrong or not known"}
    print(
        "Before the first lesson question, go back over every opening answer in a sentence or two each: "
        "right, half right, or wrong, and why. Give the correct fact or number wherever they missed it or were unsure, "
        "and leave out only the reasoning you are about to teach."
    )
    placed_before = any(s.diagnostic_level is not None and s.id not in active for s in session.subskills)
    if (first := session.destination.get("first")) and not placed_before:
        print(f"  - the question the course ends on. A: {clip(first)}")
    for d in asked:
        texts = [f"{tag}{clip(d[key])}" for tag, key in (("Q: ", "question"), ("A: ", "answer"), ("", "summary")) if d.get(key)]
        print(f"  - {verdict[d['outcome']]}. {' | '.join(texts)}")
    if guesses := [s.id for s in session.active_subskills() if s.id not in {d["subskill_id"] for d in asked}]:
        print(f"Never asked about, so tell them these levels are guesses: {', '.join(guesses)}")


def _cmd_check(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    res = record_check(
        session=session,
        subskill_id=args.subskill,
        outcome=args.outcome,
        kind=args.kind,
        recall=args.recall,
        is_review=args.review,
        devil_advocate=args.devil_advocate,
        flaw=args.flaw,
        facet=args.facet,
        note=args.note,
        question=args.question,
        answer=args.answer,
    )
    added_mcs = [add_misconception(session, args.subskill, desc) for desc in (args.add_mc or [])]
    resolved_mcs = [
        resolve_misconception(session, mc_id)
        for mc_id in (args.resolve_mc or [])
    ]
    store.save(session)

    flaw_str = f" flaw={res.check.flaw}" if res.check.flaw else ""
    facet_str = f" facet={res.check.facet}" if res.check.facet else ""
    prefix_lines = [
        f"Check {res.check.id} logged [turn {res.check.turn}]: "
        f"{res.check.subskill_id} outcome={res.check.outcome} kind={res.check.kind} "
        f"recall={res.check.recall}{facet_str}{flaw_str} level={res.old_level}->{res.new_level}",
        *(f"  + misconception {mc.id}: {mc.description}" for mc in added_mcs),
        *(f"  - resolved {mc.id}: {mc.description}" for mc in resolved_mcs),
    ]
    plan = next_action(session)
    # A review or focus change can make the next action about a different skill.
    repeated = (
        plan.get("subskill_id") == res.check.subskill_id
        and plan.get("missing_for_next_level") == res.missing_for_next_level
    )
    suffix_lines: list[str] = []
    if not (args.question and args.answer):
        suffix_lines.append("Reminder: pass --question and --answer to save what you asked and what the learner said.")
    if res.missing_for_next_level and res.new_level < 5 and not repeated:
        suffix_lines.append(f"  Remaining for level {res.new_level + 1}: " + "; ".join(res.missing_for_next_level))
    if res.level_changed or res.phase_changed:
        suffix_lines.extend(["", render_skill_map(session)])
    suffix_lines.append("")
    action_text = _format_next_action(session, plan)

    def render_check(items: list[str]) -> str:
        lines = [*prefix_lines, *(f"  * {g}" for g in items), *suffix_lines]
        return "\n".join(lines) + "\n" + action_text

    limit = _output_limit()
    output = render_check(res.guidance)
    if res.promotion_audit_start is not None and len(output.encode("utf-8", "surrogatepass")) > limit:
        base_guidance = res.guidance[: res.promotion_audit_start]
        sub = session.get_subskill(res.check.subskill_id)
        empty_audit = eligibility_guidance(session, sub, via_review=args.review, evidence_budget=None)
        overhead = len(render_check(base_guidance + empty_audit).encode("utf-8", "surrogatepass"))
        room = max(0, limit - overhead)
        shrunk = eligibility_guidance(
            session, sub, via_review=args.review, evidence_budget=room, line_overhead=5
        )
        output = render_check(base_guidance + shrunk)
    print(output, end="")
    return 0


def _cmd_review(args: argparse.Namespace, store: SessionStore) -> int:
    sessions, damaged = store.scan_sessions()
    _warn_damaged(damaged)
    render = {"list": review.render_list, "recap": review.render_recap}.get(args.review_action, review.render_review)
    print(render(sessions))
    return 0


def _cmd_review_answer(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    others, damaged = store.scan_sessions(skip=session.slug)
    sessions = [session, *others]
    if args.review_action == "fix":
        check = review.log_repair(
            session, args.subskill, args.outcome, args.question, args.gap, args.answer, sessions=sessions
        )
    else:
        check = review.log_cold(
            session, args.subskill, args.outcome, args.question, args.gap, args.answer,
            kind=args.kind, facet=args.facet, flaw=args.flaw, sessions=sessions,
        )
        for desc in args.add_mc or []:
            add_misconception(session, args.subskill, desc)
        for mc_id in args.resolve_mc or []:
            resolve_misconception(session, mc_id)
    store.save(session)
    print(
        f"Logged {'follow-up ' if check.mixed == 'repair' else ''}{check.outcome} on "
        f"{session.slug} / {check.subskill_id}, level {check.level_before} -> {check.level_after}."
    )
    print("")
    _warn_damaged(damaged)
    print(review.render_review(sessions))  # `session` already holds the answer, so nothing is read again
    return 0


def _cmd_review_skip(args: argparse.Namespace, store: SessionStore) -> int:
    targets: list[tuple[str, str]] = []
    for raw in args.targets:
        slug, slash, sid = raw.partition("/")
        session = store.load(slug)
        if slash:
            sid = _skill_id(session, sid)
            session.get_subskill(sid)
        targets.append((session.slug, sid if slash else "*"))
    for slug, key in dict.fromkeys(targets):
        with store.transaction(slug):
            session = store.load(slug)
            review.set_skip(session, key, undo=args.undo)
            store.save(session)
        name = slug if key == "*" else f"{slug}/{key}"
        print(f"{name} is back in mixed review." if args.undo else f"Skipped {name} for 12 hours.")
        if args.undo and key != "*" and "*" in session.review_skips:
            print(f"The whole course is still skipped. Run './tutor review skip {slug} --undo' to bring it back.")
    print("Run './tutor review' for the next question.")
    return 0


def _cmd_review_active(args: argparse.Namespace, store: SessionStore) -> int:
    active = args.review_action == "on"
    for slug in dict.fromkeys([store.load(raw).slug for raw in args.slugs]):
        with store.transaction(slug):
            session = store.load(slug)
            if session.review_active != active:  # a no-op save would replace the backup
                session.review_active = active
                store.save(session)
        print(f"Mixed review is {args.review_action} for '{slug}'.")
    return 0


def _cmd_promote(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    info = promote_subskill(session, subskill_id=args.subskill, reason=args.reason)
    store.save(session)
    for g in info["guidance"]:
        print(f"  * {g}")
    print("")
    print(render_skill_map(session))
    print("")
    _print_next_action(session)
    return 0


def _cmd_explain(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    info = record_explanation(session, subskill_id=args.subskill, note=args.note or "", reason=args.reason)
    store.save(session)
    print(f"Logged explanation on '{args.subskill}' (turn {info['turn']}, reason={args.reason}).")
    print(f"GUIDANCE: {info['guidance']}")
    print("")
    _print_next_action(session)
    return 0


def _cmd_focus(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    set_focus(session, args.subskill)
    store.save(session)
    print(render_skill_map(session))
    print("")
    _print_next_action(session)
    return 0


def _cmd_branch(args: argparse.Namespace, store: SessionStore) -> int:
    if args.flatten and args.branch is not None:
        raise ValueError("Pass either a branch id or --flatten, not both.")
    if not args.flatten and args.branch is None:
        raise ValueError("Specify a branch id to switch to, or pass --flatten.")
    session = store.load(args.slug)
    if args.flatten:
        merged = flatten_branches(session)
        store.save(session)
        print(
            f"Flattened {len(merged)} branch(es) ({', '.join(merged)}) into a flat course "
            f"({len(session.subskills)} subskills)."
        )
    else:
        switch_branch(session, args.branch)
        store.save(session)
        print(f"Switched active branch to '{args.branch}' ({session.branches[args.branch]}), phase={session.phase}.")
    print(render_skill_map(session))
    print("")
    _print_next_action(session)
    return 0


def _cmd_subskill(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.sub_action == "add":
        branch, sid = args.branch, args.id
        if session.branches and "/" in args.id:
            raw_branch, _, raw_sid = args.id.partition("/")
            if not (raw_branch.strip() and raw_sid.strip()):
                raise ValueError(f"Invalid subskill id: {args.id!r}")
            branch = sanitize_slug(raw_branch)
            if args.branch is not None and sanitize_slug(args.branch) != branch:
                raise ValueError(
                    f"Conflicting branches '{branch}' (from '{args.id}') and '--branch {args.branch}'."
                )
            sid = raw_sid
        sub = add_subskill(
            session=session,
            subskill_id=sanitize_slug(sid),
            name=args.name,
            short_name=args.short_name or "",
            level=args.level,
            branch=branch,
            description=args.description or "",
            prereqs=list(args.prereq or []),
            position=args.position,
        )
        store.save(session)
        print(f"Added subskill '{sub.id}' ({sub.name}) at level {sub.level}/5.")
        print(render_skill_map(session))
    elif args.sub_action == "remove":
        removed = remove_subskill(session, args.subskill)
        store.save(session)
        print(f"Removed subskill '{removed.id}' ({removed.name}).")
        print(render_skill_map(session))
    elif args.sub_action == "goal":
        sub = _set_goal(session, args.subskill, args.goal)
        store.save(session)
        print(f"Goal for '{sub.id}': {sub.description}")
    return 0


def _cmd_destination(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.set is not None:
        set_destination(session, args.set)
    if args.answer is not None:
        answer_destination(session, args.answer)
    changed = _writes_session(args)
    if changed:
        store.save(session)
    lines = destination_lines(session)
    if not lines:
        print(f"No destination question yet. Set one with: ./tutor destination {session.slug} --set 'question'")
        return 0
    print("\n".join(lines))
    if len(lines) == 1:
        print("No answer saved yet.")
    if changed:
        print("")
        _print_next_action(session)
    return 0


def _cmd_facet(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.facet_action == "add":
        fid = sanitize_slug(args.id)
        fid, desc = add_facet(session, args.subskill, fid, args.description)
        store.save(session)
        print(f"Added facet '{fid}' to '{args.subskill}': {desc}")
    elif args.facet_action == "list":
        sub = session.get_subskill(args.subskill)
        if not sub.facets:
            print(f"No facets defined for '{sub.id}'.")
            return 0
        cov, _ = facet_coverage_summary(sub)
        for fid, desc in sub.facets.items():
            mark = "✓" if fid in cov else "○"
            print(f"  {mark} {fid:<24} {desc}")
    return 0


def _cmd_prereq(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.prereq_action == "add":
        sid, pid = add_prereq(session, args.subskill, args.prereq)
        store.save(session)
        print(f"Wired prerequisite '{pid}' -> '{sid}'.")
    elif args.prereq_action == "remove":
        sid, pid = remove_prereq(session, args.subskill, args.prereq)
        store.save(session)
        print(f"Removed prerequisite '{pid}' from '{sid}'.")
    return 0


def _cmd_encompass(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.enc_action == "set":
        sid, tid, w = set_encompass(session, args.subskill, args.target, args.weight)
        store.save(session)
        print(f"Set FIRe encompassing weight '{sid}' -> '{tid}' = {w:.2f}.")
    elif args.enc_action == "remove":
        sid, tid = remove_encompass(session, args.subskill, args.target)
        store.save(session)
        print(f"Removed explicit encompassing weight '{sid}' -> '{tid}'.")
    return 0


def _cmd_difficulty(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    session.difficulty = args.level
    store.save(session)
    print(f"Difficulty set to '{args.level}' for '{session.slug}'.")
    return 0


def _cmd_mode(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    session.mode = args.mode
    store.save(session)
    print(f"Mode set to '{args.mode}' for '{session.slug}'.")
    return 0


def _cmd_embodied(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    session.embodied = args.state == "on"
    store.save(session)
    status = "on" if session.embodied else "off"
    print(f"Embodied practice gating set to '{status}' for '{session.slug}'.")
    return 0


def _cmd_thesis(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.th_action == "add":
        th = add_thesis(
            session,
            subskill_id=args.subskill,
            claim=args.claim,
            confidence=args.confidence,
            crux=args.crux or "",
        )
        store.save(session)
        conf = f" ({int(th.confidence * 100)}%)" if th.confidence is not None else ""
        print(f"Logged thesis {th.id} on '{th.subskill_id}'{conf}: {th.claim}")
    elif args.th_action == "update":
        th = update_thesis(
            session,
            thesis_id=args.id,
            claim=args.claim,
            confidence=args.confidence,
            crux=args.crux,
            status=args.status,
            note=args.note or "",
        )
        store.save(session)
        print(f"Updated thesis {th.id} ({th.status}): {th.claim}")
    elif args.th_action == "list":
        items = session.theses
        if args.only_active:
            items = [t for t in items if t.status == "active"]
        if not items:
            print("No theses recorded.")
            return 0
        for th in items:
            conf = f" [{int(th.confidence * 100)}%]" if th.confidence is not None else ""
            crux = f" | crux: {th.crux}" if th.crux else ""
            print(f"  [{th.id}] ({th.status:<9}) {th.subskill_id}{conf}: {th.claim}{crux}")
    return 0


def _cmd_override(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.ovr_action == "list":
        if not session.overrides:
            print("No user-requested overrides recorded.")
            return 0
        for ovr in session.overrides:
            target = f" ({ovr['subskill_id']})" if ovr.get("subskill_id") else ""
            lvl = (
                f" L{ovr['old_level']}->{ovr['new_level']}"
                if "old_level" in ovr and "new_level" in ovr
                else ""
            )
            print(f"  [{ovr['id']}] t{ovr['turn']} {ovr['action']}{target}{lvl}: {ovr['reason']}")
        return 0

    action_map = {
        "level": "level",
        "skip-review": "skip_review",
        "pass-final": "pass_final",
        "rule": "rule",
    }
    entry = apply_user_requested_override(
        session=session,
        action=action_map[args.ovr_action],
        requested_by_user=args.approved_by_user,
        reason=args.reason,
        subskill_id=getattr(args, "subskill", None),
        new_level=getattr(args, "level", None),
    )
    store.save(session)
    print(f"Override {entry['id']} applied ({entry['action']}, approved by user): {entry['reason']}")
    if entry["action"] in ("level", "pass_final"):
        print("")
        print(render_skill_map(session))
    return 0


def _cmd_misconception(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    if args.mc_action == "add":
        mc = add_misconception(session, args.subskill, args.description)
        store.save(session)
        print(f"Logged misconception {mc.id} on '{mc.subskill_id}': {mc.description}")
    elif args.mc_action == "resolve":
        mc = resolve_misconception(session, args.id)
        store.save(session)
        print(f"Resolved misconception {mc.id} on '{mc.subskill_id}'.")
    elif args.mc_action == "list":
        items = session.misconceptions
        if args.only_open:
            items = [m for m in items if m.status == "open"]
        if not items:
            print("No misconceptions recorded.")
            return 0
        for mc in items:
            print(f"  [{mc.id}] ({mc.status:<8}) {mc.subskill_id}: {mc.description}")
    return 0


def _cmd_final_start(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    resuming = session.phase == "final_assessment" and session.final_assessment.active
    fa = start_final_assessment(session, force=args.force)
    if not resuming:
        store.save(session)
    print(f"{'Continuing' if resuming else 'Started'} final mixed assessment (attempt #{fa.attempt_number}).")
    print(render_skill_map(session))
    print("")
    _print_next_action(session)
    return 0


def _cmd_summary(args: argparse.Namespace, store: SessionStore) -> int:
    session = store.load(args.slug)
    print(render_summary(session))
    if held := review.retention_line([session]):
        print(f"\n{held}")
    if session.destination.get("last"):
        print("\n" + "\n".join(destination_lines(session)))
    return 0


def _cmd_history(args: argparse.Namespace, store: SessionStore) -> int:
    if args.limit < 0:
        raise ValueError("--limit must be 0 or greater.")
    session = store.load(args.slug)
    if not session.checks:
        print("No check history yet.")
        return 0
    for c in session.checks[-args.limit :] if args.limit else []:
        rev = {"cold": " [MIXED]", "repair": " [REPAIR]"}.get(c.mixed, " [REVIEW]" if c.is_review else "")
        da = f" [DA:{c.devil_advocate}]" if c.devil_advocate != "not_tested" else ""
        flaw = f" flaw={c.flaw}" if c.flaw else ""
        lvl = f" L{c.level_before}->{c.level_after}" if c.level_before != c.level_after else f" L{c.level_after}"
        print(f"  t{c.turn:<3} {c.subskill_id:<22} {c.outcome:<7} {c.kind:<12} ({c.recall}){rev}{da}{flaw}{lvl}")
        if c.question:
            print(f"       Q: {c.question}")
        if c.answer:
            print(f"       A: {c.answer}")
        if c.note:
            print(f"       {c.note}")
    return 0


class _StrictArgumentParser(argparse.ArgumentParser):
    """Refuse shortened flags, so --ap cannot approve an override, and accept text that starts with a dash."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.takes_value: dict[str, Any] = {}
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def _record_options(self, action: argparse.Action) -> argparse.Action:
        if action.dest != "help":  # so "-h" can be an answer
            self.takes_value.update(dict.fromkeys(action.option_strings, action.nargs))
        return action

    def add_argument(self, *args: Any, **kwargs: Any) -> argparse.Action:
        return self._record_options(super().add_argument(*args, **kwargs))

    def _wrap_group(self, group: Any) -> Any:
        add_arg = group.add_argument
        group.add_argument = lambda *a, **kw: self._record_options(add_arg(*a, **kw))
        return group

    def add_mutually_exclusive_group(self, **kwargs: Any) -> Any:
        return self._wrap_group(super().add_mutually_exclusive_group(**kwargs))

    def add_argument_group(self, *args: Any, **kwargs: Any) -> Any:
        return self._wrap_group(super().add_argument_group(*args, **kwargs))

    def parse_known_args(self, args: Any = None, namespace: Any = None) -> Any:
        return super().parse_known_args(self._join_dash_values(sys.argv[1:] if args is None else args), namespace)

    def _join_dash_values(self, argv: list[str]) -> list[str]:
        """Write '--answer -2x' as '--answer=-2x', unless the next word is another flag of this command."""
        joined: list[str] = []
        for i, word in enumerate(argv):
            if word == "--":
                return joined + argv[i:]
            nargs = self.takes_value.get(joined[-1], 0) if joined else 0
            takes = nargs is None or (nargs == "?" and word not in ("-h", "--help"))
            if takes and word.startswith("-") and word.split("=")[0] not in self.takes_value:
                joined[-1] += "=" + word
            else:
                joined.append(word)
        return joined


def _add_exchange_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--question", default="", help="The question you asked")
    p.add_argument("--answer", default="", help="What the learner said, in their words")
    p.add_argument("--note", default="", help="Your own remark on what they showed or missed")


def build_parser() -> argparse.ArgumentParser:
    p = _StrictArgumentParser(
        prog="tutor",
        description="Elenchus — strict Socratic mastery tracker & spaced-review engine.",
    )
    p.add_argument("--state-dir", default=None, help="Override state directory (default: ./state)")

    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("init", help="Initialize a new Socratic tutoring session")
    sp.add_argument("slug", help="Session slug (e.g. ocaml-gadts)")
    sp.add_argument("--topic", help="Human-readable topic title")
    sp.add_argument("--target", type=int, choices=[4, 5], default=4, help="Target mastery level (default: 4)")
    sp.add_argument(
        "--mode",
        choices=list(VALID_MODES),
        default=None,
        help="Evaluation mode (tutor judgment call, required): exact or open",
    )
    sp.add_argument(
        "--embodied",
        action="store_true",
        help="Require real-world --kind exercise field reps for L3+ and multi-day spread for L4+",
    )
    sp.add_argument(
        "--branch",
        action="append",
        help="Branch definition 'id:Full Name[|Short Name]' (repeatable)",
    )
    sp.add_argument("--active-branch", default=None, help="Initial active branch id")
    sp.add_argument(
        "--subskill",
        action="append",
        help="Subskill 'id:Full Name[|Short Name]' or 'branch/id:Full Name[|Short Name]' (repeatable)",
    )
    sp.add_argument(
        "--external-prereq",
        action="append",
        help="External course prerequisite to check during diagnostic (repeatable)",
    )
    sp.add_argument(
        "--prereq",
        action="append",
        help="Wire prerequisite edge(s) 'subskill:prereq1[,prereq2]' (repeatable)",
    )
    sp.add_argument(
        "--encompass",
        action="append",
        help="Set FIRe encompass weight 'subskill:target:weight' (repeatable)",
    )
    sp.add_argument(
        "--facet",
        action="append",
        help="Add competency facet 'subskill:facet_id:description' (repeatable)",
    )
    sp.add_argument("--goal", action="append", help="Goal for a skill 'subskill:observable task' (repeatable)")
    sp.add_argument("--destination", default=None, help="The question the course ends on")
    sp.add_argument(
        "--link",
        default=None,
        help="Optionally link an HTML graph artifact path immediately",
    )
    sp.add_argument("--overwrite", action="store_true", help="Overwrite an existing session")
    sp.set_defaults(func=_cmd_init)

    sp = sub.add_parser("start", help="Print the tutor rules, then a saved course to resume or what a new one needs")
    sp.add_argument("course", nargs="*", help="Slug or words from the topic of a saved course")
    sp.set_defaults(func=_cmd_start)

    sp = sub.add_parser("list", help="List all tutoring sessions")
    sp.set_defaults(func=_cmd_list)

    sp = sub.add_parser("profile", help="Show cross-session learner memory digest (strong skills, theses, misconceptions)")
    sp.add_argument("--brief", action="store_true", help="List courses, 3+/5 skills, active theses and open misconceptions")
    sp.add_argument("--only", metavar="SLUG", help="Show just this session")
    sp.set_defaults(func=_cmd_profile)

    sp = sub.add_parser("media", help="Search Wikimedia Commons for verified direct image URLs (maps, diagrams)")
    sp.add_argument("query", help="Search query, e.g. 'Roman Republic 44 BC map'")
    sp.add_argument("--limit", type=int, default=5, help="Max results (default 5)")
    sp.add_argument("--width", type=int, default=1200, help="Target image width in px (default 1200)")
    sp.add_argument("--json", action="store_true", help="Output structured JSON")
    sp.set_defaults(func=_cmd_media)

    sp = sub.add_parser("recover", help="Restore a missing or damaged course from its prior save")
    sp.add_argument("slug")
    sp.add_argument("--replace", action="store_true", help="Swap a readable course with its previous save")
    sp.set_defaults(func=_cmd_recover)

    sp = sub.add_parser("resume", help="Show recent active-branch context and next action (mentor only, read-only)")
    sp.add_argument("slug")
    sp.set_defaults(func=_cmd_resume)

    sp = sub.add_parser("map", help="Render the SKILL.md ASCII skill map")
    sp.add_argument("slug")
    sp.add_argument("--all-branches", action="store_true", help="Show all branches in a 2-level tree")
    sp.add_argument("--verbose", action="store_true", help="Show mentor-side evidence, misconceptions & due reviews")
    sp.set_defaults(func=_cmd_map)

    sp = sub.add_parser("graph", help="Generate, link, or sync interactive HTML knowledge graph")
    sp.add_argument("slug")
    action = sp.add_mutually_exclusive_group()
    action.add_argument(
        "--html",
        default=None,
        help="Write interactive HTML knowledge graph to path (or '-' for stdout)",
    )
    action.add_argument(
        "--codex",
        metavar="PATH",
        help="Write a Codex inline graph snapshot to an .html path (or '-' for stdout) without changing the session",
    )
    action.add_argument(
        "--claude",
        metavar="PATH",
        help="Write a self-contained Claude app graph snapshot to an .html path (or '-' for stdout) without changing the session",
    )
    action.add_argument(
        "--link",
        default=None,
        help="Link an existing HTML artifact path so every session save renders it again (hand edits are lost)",
    )
    action.add_argument(
        "--unlink",
        action="store_true",
        help="Remove the linked HTML artifact path from this session",
    )
    action.add_argument(
        "--sync",
        nargs="?",
        const="",
        default=None,
        help="Render the graph again into an existing artifact path",
    )
    sp.add_argument(
        "--theme",
        choices=("dark", "light"),
        default=None,
        help="Initial color theme for a --claude snapshot (default: dark; toggleable via right-click menu)",
    )
    sp.set_defaults(func=_cmd_graph)

    sp = sub.add_parser("next", help="Get the next recommended pedagogical action (mentor view)")
    sp.add_argument("slug")
    sp.add_argument("--json", action="store_true", help="Output structured JSON")
    sp.set_defaults(func=_cmd_next)

    sp = sub.add_parser("diagnostic-q", help="Log a diagnostic probe question")
    sp.add_argument("slug")
    sp.add_argument("subskill")
    sp.add_argument("--outcome", required=True, choices=VALID_OUTCOMES)
    sp.add_argument("--band", default="medium", choices=["easy", "medium", "hard", "edge-case"])
    _add_exchange_flags(sp)
    sp.add_argument("--add-mc", action="append", help="Also log a misconception on this subskill (repeatable)")
    sp.set_defaults(func=_cmd_diagnostic_q)

    sp = sub.add_parser("place", help="Apply diagnostic 0-3 placements and begin teaching")
    sp.add_argument("slug")
    sp.add_argument("levels", nargs="+", help="Assignments like subskill_id=2")
    sp.add_argument("--focus", default=None, help="Override initial focus subskill")
    sp.add_argument("--link", default=None, help="Link & sync an existing HTML graph artifact in the same call")
    sp.set_defaults(func=_cmd_place)

    sp = sub.add_parser("check", help="Record an evaluated learner response & enforce promotion rules")
    sp.add_argument("slug")
    sp.add_argument("subskill")
    sp.add_argument("--outcome", required=True, choices=VALID_OUTCOMES)
    sp.add_argument("--kind", default="apply", type=_snake, choices=VALID_KINDS)
    sp.add_argument("--recall", default="unprompted", type=_snake, choices=VALID_RECALL_MODES)
    sp.add_argument("--review", action="store_true", help="Mark this check as an unannounced spaced review")
    sp.add_argument("--devil-advocate", default="not_tested", choices=VALID_DEVIL_ADVOCATE)
    sp.add_argument(
        "--flaw",
        default=None,
        type=_snake,
        choices=VALID_OPEN_FLAWS,
        help="Structured flaw tag for non-passes in 'open' mode (enforces anti-orthodoxy)",
    )
    sp.add_argument(
        "--facet",
        default=None,
        help="Optional competency facet id tested on this subskill",
    )
    sp.add_argument("--add-mc", action="append", help="Also log a misconception on this subskill (repeatable)")
    sp.add_argument("--resolve-mc", action="append", help="Also resolve misconception id(s) (repeatable)")
    _add_exchange_flags(sp)
    sp.set_defaults(func=_cmd_check)

    sp = sub.add_parser("review", help="Mixed review across all courses: what to ask next (mentor view, read-only)")
    sp.set_defaults(func=_cmd_review)
    rv_sub = sp.add_subparsers(dest="review_action")
    rv_log = rv_sub.add_parser("log", help="Save the learner's first answer, then show what comes next")
    rv_fix = rv_sub.add_parser("fix", help="Save the one follow-up to a missed question")
    for rv, outcomes in ((rv_log, VALID_OUTCOMES), (rv_fix, ("pass", "fail"))):
        rv.add_argument("slug")
        rv.add_argument("subskill")
        rv.add_argument("--outcome", required=True, choices=outcomes)
        rv.add_argument("--question", required=True, help="The question you asked")
        rv.add_argument("--answer", default="", help="What the learner said, in their words")
        rv.add_argument("--gap", default="", help="What was missing or wrong (required unless the outcome is pass)")
        rv.set_defaults(func=_cmd_review_answer)
    rv_log.add_argument("--kind", default="apply", type=_snake, choices=VALID_KINDS)
    rv_log.add_argument("--facet", default=None, help="Competency facet id tested")
    rv_log.add_argument("--flaw", default=None, type=_snake, choices=VALID_OPEN_FLAWS, help="Flaw tag for non-passes in open mode")
    rv_log.add_argument("--add-mc", action="append", help="Also log a misconception on this subskill (repeatable)")
    rv_log.add_argument("--resolve-mc", action="append", help="Also resolve misconception id(s) (repeatable)")
    rv_skip = rv_sub.add_parser("skip", help="Leave a course or skill out for 12 hours")
    rv_skip.add_argument("targets", nargs="+", metavar="target", help="slug or slug/skill")
    rv_skip.add_argument("--undo", action="store_true", help="Bring it back now")
    rv_skip.set_defaults(func=_cmd_review_skip)
    for state, about in (("on", "Include courses in mixed review"), ("off", "Leave courses out until turned on")):
        rv = rv_sub.add_parser(state, help=about)
        rv.add_argument("slugs", nargs="+", metavar="slug")
        rv.set_defaults(func=_cmd_review_active)
    rv_sub.add_parser("list", help="Show each course's review status")
    rv_sub.add_parser("recap", help="Summarise the current sitting (mentor view)")

    sp = sub.add_parser("promote", help="Deliberately promote a subskill by +1 once floor is met and earned")
    sp.add_argument("slug")
    sp.add_argument("subskill")
    sp.add_argument("--reason", required=True, help="Explicit justification of why the next level is earned")
    sp.set_defaults(func=_cmd_promote)

    sp = sub.add_parser("explain", help="Log a direct explanation ('just tell me' or after 2-3 misses)")
    sp.add_argument("slug")
    sp.add_argument("subskill")
    sp.add_argument(
        "--reason",
        default="after_failures",
        help="user_override (they said 'just tell me'), after_failures, new_material, or a few words of your own",
    )
    sp.add_argument("--note", default="", help="Brief summary of concept explained")
    sp.set_defaults(func=_cmd_explain)

    sp = sub.add_parser("focus", help="Set current focus subskill")
    sp.add_argument("slug")
    sp.add_argument("subskill")
    sp.set_defaults(func=_cmd_focus)

    sp = sub.add_parser("branch", help="Switch active branch or flatten a branched course")
    sp.add_argument("slug")
    sp.add_argument("branch", nargs="?", default=None)
    sp.add_argument("--flatten", action="store_true", help="Merge all branches into one flat course")
    sp.set_defaults(func=_cmd_branch)

    sp = sub.add_parser("subskill", help="Add or remove subskills, or set their goals, mid-session")
    ss_sub = sp.add_subparsers(dest="sub_action", required=True)
    ss_add = ss_sub.add_parser("add", help="Add a subskill to the session")
    ss_add.add_argument("slug")
    ss_add.add_argument("id", help="Subskill identifier (e.g. probability-foundations)")
    ss_add.add_argument("name", help="Human-readable full subskill name")
    ss_add.add_argument("--short-name", default="", help="Optional punchy 2-3 word label for graph cards")
    ss_add.add_argument("--level", type=int, choices=range(0, 4), default=0)
    ss_add.add_argument("--branch", default=None, help="Branch id (defaults to active branch)")
    ss_add.add_argument("--position", choices=["start", "end"], default="end")
    ss_add.add_argument("--description", default="")
    ss_add.add_argument("--prereq", action="append", help="Prerequisite subskill id (repeatable)")
    ss_rm = ss_sub.add_parser("remove", help="Remove a subskill from the session")
    ss_rm.add_argument("slug")
    ss_rm.add_argument("subskill", metavar="id")
    ss_goal = ss_sub.add_parser("goal", help="Set or replace what the learner should be able to do")
    ss_goal.add_argument("slug")
    ss_goal.add_argument("subskill", metavar="id")
    ss_goal.add_argument("goal", help="An observable task")
    sp.set_defaults(func=_cmd_subskill)

    sp = sub.add_parser("destination", help="Show or set the question the course ends on, and save answers to it")
    sp.add_argument("slug")
    sp.add_argument("--set", default=None, metavar="QUESTION", help="Set the question (fixed once it has an answer)")
    sp.add_argument("--answer", default=None, help="Save the learner's words (the first is kept, later ones replace the latest)")
    sp.set_defaults(func=_cmd_destination)

    sp = sub.add_parser("facet", help="Manage competency facets (internal breadth checklist) on a subskill")
    fa_sub = sp.add_subparsers(dest="facet_action", required=True)
    fa_add = fa_sub.add_parser("add", help="Add a competency facet to a subskill")
    fa_add.add_argument("slug")
    fa_add.add_argument("subskill")
    fa_add.add_argument("id", help="Facet id (e.g. multi-hypothesis)")
    fa_add.add_argument("description", help="Short description of what this facet tests")
    fa_ls = fa_sub.add_parser("list", help="List facets and coverage for a subskill")
    fa_ls.set_defaults(read_only=True)
    fa_ls.add_argument("slug")
    fa_ls.add_argument("subskill")
    sp.set_defaults(func=_cmd_facet)

    sp = sub.add_parser("prereq", help="Wire or remove prerequisite edges in the knowledge graph (cycle-checked)")
    pr_sub = sp.add_subparsers(dest="prereq_action", required=True)
    pr_add = pr_sub.add_parser("add", help="Add an upstream prerequisite edge to a subskill")
    pr_add.add_argument("slug")
    pr_add.add_argument("subskill")
    pr_add.add_argument("prereq", help="Upstream prerequisite subskill id")
    pr_rm = pr_sub.add_parser("remove", help="Remove an upstream prerequisite edge from a subskill")
    pr_rm.add_argument("slug")
    pr_rm.add_argument("subskill")
    pr_rm.add_argument("prereq", help="Upstream prerequisite subskill id")
    sp.set_defaults(func=_cmd_prereq)

    sp = sub.add_parser("encompass", help="Configure explicit FIRe encompassing weights (0.0-1.0)")
    en_sub = sp.add_subparsers(dest="enc_action", required=True)
    en_set = en_sub.add_parser("set", help="Set explicit FIRe encompassing weight from subskill -> target")
    en_set.add_argument("slug")
    en_set.add_argument("subskill")
    en_set.add_argument("target", help="Simpler/encompassed subskill id")
    en_set.add_argument("weight", type=float, help="Weight in [0.0, 1.0] (0.0 blocks credit)")
    en_rm = en_sub.add_parser("remove", help="Remove explicit encompassing weight override")
    en_rm.add_argument("slug")
    en_rm.add_argument("subskill")
    en_rm.add_argument("target")
    sp.set_defaults(func=_cmd_encompass)

    sp = sub.add_parser("difficulty", help="Adjust session difficulty (easier|normal|harder)")
    sp.add_argument("slug")
    sp.add_argument("level", choices=VALID_DIFFICULTIES)
    sp.set_defaults(func=_cmd_difficulty)

    sp = sub.add_parser("mode", help="Switch evaluation mode (exact|open)")
    sp.add_argument("slug")
    sp.add_argument("mode", choices=VALID_MODES)
    sp.set_defaults(func=_cmd_mode)

    sp = sub.add_parser("embodied", help="Toggle embodied field-rep promotion gating (on|off)")
    sp.add_argument("slug")
    sp.add_argument("state", choices=["on", "off"])
    sp.set_defaults(func=_cmd_embodied)

    sp = sub.add_parser("thesis", help="Track learner theses, confidence, and falsifying cruxes (open mode)")
    th_sub = sp.add_subparsers(dest="th_action", required=True)
    th_add = th_sub.add_parser("add", help="Record a learner thesis/position")
    th_add.add_argument("slug")
    th_add.add_argument("subskill")
    th_add.add_argument("claim")
    th_add.add_argument("--confidence", type=float, default=None, help="Confidence in [0.0, 1.0]")
    th_add.add_argument("--crux", default="", help="What evidence would change their mind")
    th_upd = th_sub.add_parser("update", help="Update an existing thesis after new evidence")
    th_upd.add_argument("slug")
    th_upd.add_argument("id")
    th_upd.add_argument("--claim", default=None)
    th_upd.add_argument("--confidence", type=float, default=None)
    th_upd.add_argument("--crux", default=None)
    th_upd.add_argument("--status", default=None, choices=VALID_THESIS_STATUSES)
    th_upd.add_argument("--note", default="", help="Reason for update")
    th_ls = th_sub.add_parser("list", help="List recorded theses")
    th_ls.set_defaults(read_only=True)
    th_ls.add_argument("slug")
    th_ls.add_argument("--only-active", action="store_true")
    sp.set_defaults(func=_cmd_thesis)

    sp = sub.add_parser(
        "override",
        help="Judgment-call rule override (requires explicit user request or approval)",
    )
    ovr_sub = sp.add_subparsers(dest="ovr_action", required=True)

    def _add_override_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--approved-by-user",
            action="store_true",
            help="Confirm the user explicitly requested or approved this override",
        )
        p.add_argument("--reason", required=True, help="Why the override was requested/approved")

    ovr_lvl = ovr_sub.add_parser("level", help="Override a subskill's 0-5 level by judgment call")
    ovr_lvl.add_argument("slug")
    ovr_lvl.add_argument("subskill")
    ovr_lvl.add_argument("level", type=int, choices=range(0, 6))
    _add_override_flags(ovr_lvl)

    ovr_skip = ovr_sub.add_parser("skip-review", help="Defer a due spaced review with user approval")
    ovr_skip.add_argument("slug")
    ovr_skip.add_argument("subskill")
    _add_override_flags(ovr_skip)

    ovr_fin = ovr_sub.add_parser("pass-final", help="Complete active scope by judgment call with user approval")
    ovr_fin.add_argument("slug")
    _add_override_flags(ovr_fin)

    ovr_rule = ovr_sub.add_parser("rule", help="Log a general user-approved judgment-call override")
    ovr_rule.add_argument("slug")
    ovr_rule.add_argument("--subskill", default=None)
    _add_override_flags(ovr_rule)

    ovr_ls = ovr_sub.add_parser("list", help="List logged overrides")
    ovr_ls.set_defaults(read_only=True)
    ovr_ls.add_argument("slug")
    sp.set_defaults(func=_cmd_override)

    sp = sub.add_parser("misconception", help="Track and resolve learner misconceptions")
    mc_sub = sp.add_subparsers(dest="mc_action", required=True)
    mc_add = mc_sub.add_parser("add", help="Record a newly detected misconception")
    mc_add.add_argument("slug")
    mc_add.add_argument("subskill")
    mc_add.add_argument("description")
    mc_res = mc_sub.add_parser("resolve", help="Mark a misconception resolved after verified check")
    mc_res.add_argument("slug")
    mc_res.add_argument("id")
    mc_ls = mc_sub.add_parser("list", help="List misconceptions")
    mc_ls.set_defaults(read_only=True)
    mc_ls.add_argument("slug")
    mc_ls.add_argument("--only-open", action="store_true")
    sp.set_defaults(func=_cmd_misconception)

    sp = sub.add_parser("final-start", help="Launch final mixed assessment once all subskills reach target")
    sp.add_argument("slug")
    sp.add_argument("--force", action="store_true", help="Start early, still requiring target levels to complete")
    sp.set_defaults(func=_cmd_final_start)

    sp = sub.add_parser("summary", help="Show weakest areas, misconceptions, and what has held")
    sp.add_argument("slug")
    sp.set_defaults(func=_cmd_summary)

    sp = sub.add_parser("history", help="Show recent check history")
    sp.add_argument("slug")
    sp.add_argument("--limit", type=int, default=20)
    sp.set_defaults(func=_cmd_history)

    sp = sub.add_parser("sync", help="Sync lesson files now (every other command already does)")
    sp.add_argument("--keep", choices=["here", "remote"], help="Which version wins when a file changed in both places")

    return p


def _writes_session(args: argparse.Namespace) -> bool:
    if not hasattr(args, "slug") or getattr(args, "read_only", False):
        return False
    if args.command == "graph":
        return bool(args.link or args.unlink)
    if args.command == "destination":
        return args.set is not None or args.answer is not None
    return args.command not in {"resume", "map", "next", "summary", "history"}


def _sync(lessons: Lessons, **options: Any) -> None:
    try:
        lessons.sync(**options)
    except OSError as exc:
        print(f"Warning: {OFFLINE} ({exc})", file=sys.stderr)


def _cmd_sync(args: argparse.Namespace, lessons: Optional[Lessons]) -> int:
    if lessons is None:
        raise ValueError("Sync is not set up in this folder.")
    lessons.sync(keep=args.keep)
    print("Synced.")
    return 0


def _run(args: argparse.Namespace, store: SessionStore) -> int:
    # Atomic replacement makes ordinary reads safe without a writer lock.
    if _writes_session(args):
        with store.transaction(args.slug):
            _drop_branch_prefixes(args, store)
            return args.func(args, store)
    _drop_branch_prefixes(args, store)
    return args.func(args, store)


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        lessons = Lessons() if args.state_dir is None else None
        if lessons and not lessons.ready():
            lessons = None
        if args.command == "sync":
            return _cmd_sync(args, lessons)
        if lessons:
            _sync(lessons)
        elif args.state_dir is None:
            args.state_dir = project_state_dir()
        code = _run(args, SessionStore(state_dir=args.state_dir))
    except (OSError, KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if lessons:
        try:
            _sync(lessons, pull=False)
        except SyncConflict as exc:
            # The answer is already saved, so an error here would invite a duplicate.
            print(f"Warning: saved here, but not synced. {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
