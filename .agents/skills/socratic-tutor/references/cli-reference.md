# `./tutor` CLI Reference

All commands run from the workspace root (`./tutor <command> ...`). State is atomically
saved to `state/<slug>.json`.

## Discovery & Setup

```bash
./tutor list                                          # List existing sessions
./tutor profile [--json | --brief] [--exclude <slug>] [--all]   # Cross-session learner memory digest (3+/5 skills, theses, misconceptions)
./tutor media "<query>" [--limit 5] [--width 1200] [--download <path> --index 1]  # Search Wikimedia Commons for direct image URLs
./tutor init <slug> --topic "Title" --mode exact|open --target 4 [--embodied] \
  [--external-prereq "..."] \
  --subskill "s1:Full Subskill Name|Punchy Name" --subskill "s2:Short Name" \
  --goal "s1:Observable task" --destination "Question the course ends on" \
  [--prereq "s2:s1"] [--encompass "s2:s1:0.75"] [--facet "s1:fid:Description"] [--link <artifact_path>]
./tutor destination <slug> [--set "question"] [--answer "their words"]   # Show, set, or answer it (first answer is kept, later ones update "now")
./tutor mode <slug> exact|open                        # Switch evaluation mode anytime
./tutor embodied <slug> on|off                        # Toggle real-world field-rep gating (L3+ exercise, L4+ multi-day)
./tutor init <slug> --topic "Broad Topic" --mode exact|open \
  --branch "b1:Full Branch One|Short One" --branch "b2:Full Branch Two|Short Two" \
  --subskill "b1/s1:Full Subskill Name|Punchy Name" --subskill "b2/s2:Subskill 2"
```

## Diagnostic Phase

```bash
./tutor diagnostic-q <slug> <subskill> --outcome pass|partial|fail --band easy|medium|hard|edge-case --question "..." --answer "their words" --note "..." [--add-mc "..."]
./tutor place <slug> s1=2 s2=0 s3=3 [--focus s2] [--link <artifact_path>]   # 3 is the highest placement
```

## Teaching Loop

Mutating commands (`init`, `diagnostic-q`, `place`, `check`, `promote`, `explain`, `focus`, `branch`, `final-start`) and `map --verbose` automatically print the next recommended `ACTION:` block, so you rarely need a separate `./tutor next` call.

```bash
./tutor next <slug> [--json]                          # Mentor-only next-move advisor (stealth reviews, missing evidence)
./tutor check <slug> <subskill> \
  --outcome pass|partial|fail \
  --kind recall|predict|explain|apply|flaw_find|connect|debug|edge_case|adversarial|teach_back|exercise|integrative|steelman|crux|source_critique|synthesis \
  --recall unprompted|prompted|post_explanation|scaffold \
  [--review] \
  [--devil-advocate not_tested|held|caved] \
  [--flaw factual_error|handwavy_mechanism|missed_counterevidence|miscalibrated|no_crux] \
  [--facet <facet_id>] \
  [--add-mc "misconception description"] \
  [--resolve-mc mc-001] \
  --question "what you asked" --answer "their words" --note "what it shows"   # --summary works as --note
./tutor promote <slug> <subskill> --reason "..."      # Deliberate promotion once floor met AND breadth genuinely earned
./tutor facet add <slug> <subskill> <id> "Description" # Add a competency facet (internal breadth checklist)
./tutor facet list <slug> <subskill>                  # Inspect covered vs uncovered facets
./tutor explain <slug> <subskill> --reason after_failures|user_override|new_material --note "..."
./tutor focus <slug> <subskill>                       # Override current focus (reopens a completed course if the skill is below target)
./tutor branch <slug> <branch_id>                     # Switch branch in a 2-level topic tree
./tutor branch <slug> --flatten                       # Merge every branch into one course, keeping levels and history
./tutor subskill add <slug> <id> "Full Name" [--short-name "Punchy"] [--level 0-3] [--position start|end] [--prereq <id>]
./tutor subskill goal <slug> <id> "Observable task"   # Set or replace a goal
./tutor subskill remove <slug> <id>                   # Remove a subskill mid-session
./tutor prereq add|remove <slug> <subskill> <prereq>  # Wire/remove DAG prerequisite edges (cycle-checked)
./tutor encompass set|remove <slug> <subskill> <target> [0.0-1.0] # Override FIRe implicit credit weight
./tutor difficulty <slug> easier|normal|harder        # Adjust difficulty
```

## Mixed Review Across Courses

```bash
./tutor review                                        # Current question, repair, or checkpoint (read-only, safe to rerun)
./tutor review log <slug> <subskill> --outcome pass|partial|fail --question "..." --answer "their words" [--gap "..."] \
  [--kind apply] [--facet <id>] [--flaw ...] [--add-mc "..."] [--resolve-mc mc-001]   # First unaided answer (--gap required unless pass)
./tutor review fix <slug> <subskill> --outcome pass|fail --question "..." [--answer "..."] [--gap "..."]  # Close the one repair or follow-up
./tutor review recap                                  # What held, what got fixed, what is still shaky
./tutor review skip <slug|slug/subskill>... [--undo]  # Leave out for 12 hours
./tutor review off|on <slug>...                       # Lasting switch per course (lessons still work)
./tutor review list                                   # Active courses, due counts, skips
```

- Nothing about a sitting is stored separately. The place is worked out from saved answers, and a three-hour gap starts a new sitting.
- **Pass**: counts as a cold unprompted check and widens the interval. **Partial**: keeps the level if the follow-up passes. **Miss**, or a failed follow-up: drops one level and comes back the next day or so. `--embodied` courses always keep their level.
- Repairs never count toward promotion. The parked course's focus, branch, phase, and turn count do not change.

## Misconceptions & Theses

```bash
./tutor misconception add <slug> <subskill> "Assumed x86-TSO prevents store-load reordering"
./tutor misconception resolve <slug> mc-001 --note "Correctly analyzed store-buffering litmus test"
./tutor misconception list <slug> [--only-open]

./tutor thesis add <slug> <subskill> "Claim..." [--confidence 0.7] [--crux "Evidence that would shift me"]
./tutor thesis update <slug> th-001 [--claim "..."] [--confidence 0.5] [--status active|revised|abandoned] [--note "..."]
./tutor thesis list <slug> [--only-active]
```

## Graphs, Maps, Final Assessment & History

```bash
./tutor map <slug> [--all-branches]                   # Exact SKILL.md ASCII map (user-facing)
./tutor map <slug> --verbose                          # One-shot mentor resume view (evidence, due reviews, recent checks & next move)
./tutor resume <slug>                                 # Optional compact read-only preview of recent branch context & next action
./tutor graph <slug> --codex <path.html|->               # Read-only Codex inline snapshot
./tutor graph <slug> --claude <path.html|-> [--theme dark|light] # Read-only self-contained page for the Claude app side panel (dark by default, right-click light/dark toggle)
./tutor graph <slug> --html <path|->                  # Generate compact interactive HTML card-DAG widget (first render)
./tutor graph <slug> --link <artifact_path>           # Link created HTML artifact so every session save auto-syncs STATE/GRAPH
./tutor graph <slug> --sync [path]                    # Force-sync live STATE into an existing artifact (saves already do this)
./tutor graph <slug> --unlink                         # Detach linked HTML artifact path
./tutor final-start <slug> [--force]                  # Unlock final mixed assessment (requires all active >= target unless --force)
./tutor recover <slug> [--replace]                    # Restore a missing/damaged session from backup (or roll back one save with --replace)
./tutor summary <slug>                                # Final map, weakest areas, what has held from memory, first and latest destination answers
./tutor history <slug> [--limit 20]                   # Recent check log
```

## Judgment-Call Overrides (Requires explicit user request OR tutor proposal + user approval)

```bash
./tutor override level <slug> <subskill> <0-5> --approved-by-user [--proposed-by-tutor] --reason "..."
./tutor override skip-review <slug> <subskill> --approved-by-user [--proposed-by-tutor] --reason "..."
./tutor override pass-final <slug> --approved-by-user [--proposed-by-tutor] --reason "..."
./tutor override rule <slug> [--subskill <id>] --approved-by-user [--proposed-by-tutor] --reason "..."
./tutor override list <slug>
```

## Enforced Promotion Invariants (Built Into `tutor_engine/rules.py`)

- **Levels 0→1, 1→2, 2→3**: `>= 2` independent passing checks since last level change, at
  least `1` with `recall=unprompted`, and `devil_advocate != caved`.
- **Level 3→4 (independent)**: `>= 2` independent passing checks with `>= 2` `recall=unprompted`
  first-try passes + at least `1` applied kind (`predict`, `explain`, `apply`, `flaw_find`,
  `connect`, `debug`, `exercise`, `edge_case`, `adversarial`, `teach_back`, `integrative`,
  `steelman`, `crux`, `source_critique`, `synthesis`). At least `1` of the unprompted passes must be on a
  later day (a new local date, `>= 6h` on) than the skill was last checked or explained. Mixed review passes count.
- **Focus moves on at 3**: promoting the focus skill to 3 moves the lesson to the next unlocked skill. When every
  skill left only needs a later day, the action is `DONE_FOR_TODAY`.
- **Level 4→5 (mastery)**: Same `>= 2` unprompted first-try floor + at least `1`
  `edge_case`/`adversarial` (or `devil_advocate=held`) pass AND at least `1` `teach_back` pass
  (in `open` mode: `steelman`/`adversarial`/`source_critique` + `teach_back`/`crux`/`synthesis`).
- **Embodied mode (`--embodied` / `./tutor embodied <slug> on`)**: For behavioral, physical, or performance skills where verbal chat alone cannot prove independent mastery. Leaves L0→L2 unchanged, requires `>= 1` `--kind exercise` real-world field rep for L2→L3, `>= 2` unprompted `--kind exercise` reps spanning `>= 2` distinct local calendar days (`>= 6h` apart) for L3→L4, and `>= 1` unprompted high-load/transfer `--kind exercise` rep in addition to standard L5 bars for L4→L5.
- **Anti-parroting, retry-after-nudge & scaffold guards**: Checks within 2 turns of
  `./tutor explain` on the same day auto-downgrade to `post_explanation`; passes immediately following a
  `partial`/`fail` nudge (within 6 hours) auto-downgrade to `prompted`; `recall=scaffold` stepping stones never
  count toward the `2+` floor, tallies, or failure streaks.
- **Spaced reviews go by days** (next day, then 3, 7, 14, 30, scaled by accuracy). Only a pass on a later day widens
  the interval. Lessons offer one review per sitting, then at most one every 10 turns.
- **Spaced review lapse**: A `fail` on `--review` drops the subskill by 1 level, clears current evidence, resets the
  review interval, propagates upward FIRe penalty, and switches focus back to it (a completed course still at target
  stays completed). A `partial` keeps the level and resets the interval. `./tutor review` has its own rules, listed
  under Mixed Review.
- **Final retakes**: skills answered in a final within the last 30 days, still at target and not missed since, are
  not asked again. The integrative problem always is.
