# `./tutor` CLI Reference

All commands run from the workspace root (`./tutor <command> ...`). State is atomically
saved to `state/<slug>.json`.

## Discovery & Setup

```bash
./tutor start [course]                                # Rules (or where to read them), then the saved course, or courses + profile (newest that fit) + the init command
./tutor list                                          # List existing sessions
./tutor profile [--json | --brief] [--only <slug>] [--exclude <slug>] [--all]   # Cross-session learner memory digest (3+/5 skills, theses, misconceptions)
./tutor media "<query>" [--limit 5] [--width 1200] [--download <path> --index 1]  # Search Wikimedia Commons for direct image URLs
./tutor init <slug> --topic "Title" --mode exact|open --target 4 [--embodied] \
  [--external-prereq "..."] \
  --subskill "s1:Full Subskill Name|Punchy Name" --subskill "s2:Short Name" \
  --goal "s1:Observable task" --destination "Question the course ends on" \
  [--prereq "s2:s1"] [--encompass "s2:s1:0.75"] [--facet "s1:fid:Description"] [--link <artifact_path>]
./tutor destination <slug> [--set 'question'] [--answer 'their words']   # Show, set, or answer it (first answer is kept, later ones update "now")
./tutor mode <slug> exact|open                        # Switch evaluation mode anytime
./tutor embodied <slug> on|off                        # Toggle real-world field-rep gating (L3+ exercise, L4+ multi-day)
./tutor init <slug> --topic "Broad Topic" --mode exact|open \
  --branch "b1:Full Branch One|Short One" --branch "b2:Full Branch Two|Short Two" \
  --subskill "b1/s1:Full Subskill Name|Punchy Name" --subskill "b2/s2:Subskill 2"
```

In a branched course every command takes a skill as `s1` or `b1/s1`.

## Diagnostic Phase

```bash
./tutor diagnostic-q <slug> <subskill> --outcome pass|partial|fail --band easy|medium|hard|edge-case --question '...' --answer 'their words' --note '...' [--add-mc '...']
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
  [--add-mc 'misconception description'] \
  [--resolve-mc mc-001] \
  --question 'what you asked' --answer 'their words' --note 'what it shows'   # --summary works as --note
./tutor promote <slug> <subskill> --reason '...'      # Deliberate promotion once floor met AND breadth genuinely earned
./tutor facet add <slug> <subskill> <id> "Description" # Add a competency facet (internal breadth checklist)
./tutor facet list <slug> <subskill>                  # Inspect covered vs uncovered facets
./tutor explain <slug> <subskill> --reason after_failures|user_override|new_material --note '...'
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
./tutor review log <slug> <subskill> --outcome pass|partial|fail --question '...' --answer 'their words' [--gap '...'] \
  [--kind apply] [--facet <id>] [--flaw ...] [--add-mc '...'] [--resolve-mc mc-001]   # First unaided answer (--gap required unless pass)
./tutor review fix <slug> <subskill> --outcome pass|fail --question '...' [--answer '...'] [--gap '...']  # Close the one repair or follow-up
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
./tutor misconception resolve <slug> mc-001 --note 'Correctly analyzed store-buffering litmus test'
./tutor misconception list <slug> [--only-open]

./tutor thesis add <slug> <subskill> "Claim..." [--confidence 0.7] [--crux "Evidence that would shift me"]
./tutor thesis update <slug> th-001 [--claim '...'] [--confidence 0.5] [--status active|revised|abandoned] [--note '...']
./tutor thesis list <slug> [--only-active]
```

## Graphs, Maps, Final Assessment & History

```bash
./tutor map <slug> [--all-branches]                   # Exact SKILL.md ASCII map (user-facing)
./tutor map <slug> --verbose                          # Everything: evidence, facets, due reviews, theses, recent checks & next move
./tutor resume <slug>                                 # Where the course stands, recent answers, and the next action
./tutor graph <slug> --codex <path.html|->               # Read-only Codex inline snapshot
./tutor graph <slug> --claude <path.html|-> [--theme dark|light] # Read-only self-contained page for the Claude app side panel (dark by default, right-click light/dark toggle)
./tutor graph <slug> --html <path|->                  # Generate compact interactive HTML card-DAG widget (first render)
./tutor graph <slug> --link <artifact_path>           # Link created HTML artifact so every session save renders it again (hand edits are lost)
./tutor graph <slug> --sync [path]                    # Render an existing artifact again now (saves already do this)
./tutor graph <slug> --unlink                         # Detach linked HTML artifact path
./tutor final-start <slug> [--force]                  # Unlock final mixed assessment (requires all active >= target unless --force)
./tutor recover <slug> [--replace]                    # Restore a missing/damaged session from backup (or roll back one save with --replace)
./tutor summary <slug>                                # Final map, where answers slipped, what has held from memory, first and latest destination answers
./tutor history <slug> [--limit 20]                   # Recent check log
```

## Judgment-Call Overrides (Requires explicit user request OR tutor proposal + user approval)

```bash
./tutor override level <slug> <subskill> <0-5> --approved-by-user [--proposed-by-tutor] --reason '...'
./tutor override skip-review <slug> <subskill> --approved-by-user [--proposed-by-tutor] --reason '...'
./tutor override pass-final <slug> --approved-by-user [--proposed-by-tutor] --reason '...'
./tutor override rule <slug> [--subskill <id>] --approved-by-user [--proposed-by-tutor] --reason '...'
./tutor override list <slug>
```

## What the engine enforces

`./tutor` prints what is missing for the next level, so there is no need to memorize this.

- **Up to 3**: two passes since the last level change, at least one unprompted. In every step the latest pass must be unprompted too, except in embodied courses.
- **3 to 4**: two unprompted passes, one that uses the idea (any kind but `recall`), and one on a later day than the last practice.
- **4 to 5**: also an edge case or adversarial question (or a defended devil's advocate) and a teach-back. In `open` mode: `steelman`, `adversarial`, or `source_critique`, plus `teach_back`, `crux`, or `synthesis`.
- **Embodied**: a real rep (`--kind exercise`) for 3, two on different days for 4, another for 5.
- **What does not count as unprompted**: an answer within two turns of an explanation, or a pass right after a miss. A pass on a different `--facet` from the ones just missed does count.
- **Same answer twice**: saving it again is refused.
- **Reviews** come the next day, then after about 3, 7, 14, and 30 days. A miss lowers the level by one. A half-right answer keeps it and gets one follow-up.
- **Final**: a half-right answer gets one follow-up. A miss ends it and lowers that skill by at least one, to below the target. A retake within 30 days only asks what has not been passed, plus the integrative problem.
