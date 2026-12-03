# `./tutor` CLI Reference

All commands run from the workspace root (`./tutor <command> ...`). State is atomically
saved to `state/<slug>.json` with an append-only audit log in `state/<slug>.jsonl`.

## Discovery & Setup

```bash
./tutor list                                          # List existing sessions
./tutor profile [--json] [--exclude <slug>] [--all]   # Cross-session learner memory digest (3+/5 skills, theses, misconceptions)
./tutor media "<query>" [--limit 5] [--width 1200] [--download <path> --index 1]  # Search Wikimedia Commons for direct image URLs
./tutor init <slug> --topic "Title" --mode exact|open --target 4 \
  [--external-prereq "..."] \
  --subskill "s1:Full Subskill Name|Punchy Name" --subskill "s2:Short Name"
./tutor mode <slug> exact|open                        # Switch evaluation mode anytime
./tutor init <slug> --topic "Broad Topic" --mode exact|open \
  --branch "b1:Full Branch One|Short One" --branch "b2:Full Branch Two|Short Two" \
  --subskill "b1/s1:Full Subskill Name|Punchy Name" --subskill "b2/s2:Subskill 2"
```

## Diagnostic Phase

```bash
./tutor diagnostic-q <slug> <subskill> --outcome pass|partial|fail --band easy|medium|hard --summary "..."
./tutor place <slug> s1=2 s2=0 s3=3 [--focus s2]
```

## Teaching Loop

```bash
./tutor next <slug> [--json]                          # Mentor-only next-move advisor (stealth reviews, missing evidence)
./tutor check <slug> <subskill> \
  --outcome pass|partial|fail \
  --kind recall|predict|explain|apply|flaw_find|connect|debug|edge_case|adversarial|teach_back|exercise|integrative|steelman|crux|source_critique|synthesis \
  --recall unprompted|prompted|post_explanation|scaffold \
  [--review] \
  [--devil-advocate not_tested|held|caved] \
  [--confidence 0.85] \
  [--flaw factual_error|handwavy_mechanism|missed_counterevidence|miscalibrated|no_crux] \
  [--facet <facet_id>] \
  --note "what they actually showed"
./tutor promote <slug> <subskill> --reason "..."      # Deliberate promotion once floor met AND breadth genuinely earned
./tutor facet add <slug> <subskill> <id> "Description" # Add a competency facet (internal breadth checklist)
./tutor facet list <slug> <subskill>                  # Inspect covered vs uncovered facets
./tutor explain <slug> <subskill> --reason after_failures|user_override|new_material --note "..."
./tutor focus <slug> <subskill>                       # Override current focus
./tutor branch <slug> <branch_id>                     # Switch branch in a 2-level topic tree
./tutor subskill add <slug> <id> "Full Name" [--short-name "Punchy"] [--level 0-5] [--position start|end] [--prereq <id>]
./tutor subskill remove <slug> <id>                   # Remove a subskill mid-session
./tutor prereq add|remove <slug> <subskill> <prereq>  # Wire/remove DAG prerequisite edges (cycle-checked)
./tutor encompass set|remove <slug> <subskill> <target> [0.0-1.0] # Override FIRe implicit credit weight
./tutor difficulty <slug> easier|normal|harder        # Adjust difficulty
```

## Misconceptions & Exercises

```bash
./tutor misconception add <slug> <subskill> "Assumed x86-TSO prevents store-load reordering"
./tutor misconception resolve <slug> mc-001 --note "Correctly analyzed store-buffering litmus test"
./tutor misconception list <slug> [--only-open]

./tutor thesis add <slug> <subskill> "Claim..." [--confidence 0.7] [--crux "Evidence that would shift me"]
./tutor thesis update <slug> th-001 [--claim "..."] [--confidence 0.5] [--status active|revised|abandoned] [--note "..."]
./tutor thesis list <slug> [--only-active]

./tutor exercise create <slug> <subskill> <name> --lang python|sh|sql|c|ocaml|txt|essay|debrief --prompt "..."
./tutor exercise run <slug> <name>                    # Executes verify.py / verify.sh and prints real stdout/stderr
```

## Maps, Final Assessment, Save/Resume & Dashboard

```bash
./tutor map <slug> [--all-branches]                   # Exact SKILL.md ASCII map (user-facing)
./tutor map <slug> --verbose                          # Internal mentor view (evidence, due reviews, calibration)
./tutor graph <slug> [--all-branches]                 # Mentor knowledge graph (layers, prereqs, frontier status)
./tutor graph <slug> --html <path|->                  # Generate compact interactive HTML card-DAG widget (first render)
./tutor graph <slug> --link <artifact_path>           # Link created HTML artifact so every session save auto-syncs STATE/GRAPH
./tutor graph <slug> --sync [path] [--preview-level-up <id>] # Sync live STATE (or preview pulse) into existing artifact
./tutor graph <slug> --unlink                         # Detach linked HTML artifact path
./tutor graph <slug> --state                          # Ultra-compact STATE JSON (~100 tokens)
./tutor graph <slug> --json                           # Compact full JSON payload (graph + state)
./tutor final-start <slug>                            # Unlock final mixed assessment (requires all active >= target)
./tutor summary <slug>                                # Final map + weakest/most-fragile areas + calibration
./tutor report <slug>                                 # Generate self-contained HTML dashboard in state/
./tutor history <slug> [--limit 20]                   # Recent check log
./tutor save <slug>                                   # Emit compact pasteable SKILL.md save block
./tutor resume [--file path]                          # Restore session from stdin or file save block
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
  `connect`, `debug`, `exercise`, `edge_case`, `adversarial`, `teach_back`).
- **Level 4→5 (mastery)**: Same `>= 2` unprompted first-try floor + at least `1`
  `edge_case`/`adversarial` (or `devil_advocate=held`) pass AND at least `1` `teach_back` pass
  (in `open` mode: `steelman`/`adversarial`/`source_critique` + `teach_back`/`crux`/`synthesis`).
- **Anti-parroting, retry-after-nudge & scaffold guards**: Checks within 2 turns of
  `./tutor explain` auto-downgrade to `post_explanation`; passes immediately following a
  `partial`/`fail` nudge auto-downgrade to `prompted`; `recall=scaffold` stepping stones never
  count toward the `2+` floor, tallies, or failure streaks.
- **Spaced review lapse**: Any `fail` or `partial` on `--review` drops the subskill by 1
  level, clears current evidence, resets the review interval, propagates upward FIRe penalty,
  and switches focus back to it.
