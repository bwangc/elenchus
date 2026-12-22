# `./tutor` CLI Reference

All commands run from the workspace root (`./tutor <command> ...`). State is atomically
saved to `state/<slug>.json`.

## Discovery & Setup

```bash
./tutor list                                          # List existing sessions
./tutor profile [--json | --brief] [--exclude <slug>] [--all]   # Cross-session learner memory digest (3+/5 skills, theses, misconceptions)
./tutor media "<query>" [--limit 5] [--width 1200] [--download <path> --index 1]  # Search Wikimedia Commons for direct image URLs
./tutor init <slug> --topic "Title" --mode exact|open --target 4 [--embodied] [--strategy language] \
  [--external-prereq "..."] \
  --subskill "s1:Full Subskill Name|Punchy Name" --subskill "s2:Short Name" \
  [--prereq "s2:s1"] [--encompass "s2:s1:0.75"] [--facet "s1:fid:Description"] [--link <artifact_path>]
./tutor mode <slug> exact|open                        # Switch evaluation mode anytime
./tutor embodied <slug> on|off                        # Toggle real-world field-rep gating (L3+ exercise, L4+ multi-day)
./tutor strategy <slug> language|none                 # Set or clear a domain playbook strategy (surfaces playbook + anti-drift cues)
./tutor init <slug> --topic "Broad Topic" --mode exact|open \
  --branch "b1:Full Branch One|Short One" --branch "b2:Full Branch Two|Short Two" \
  --subskill "b1/s1:Full Subskill Name|Punchy Name" --subskill "b2/s2:Subskill 2"
```

## Diagnostic Phase

```bash
./tutor diagnostic-q <slug> <subskill> --outcome pass|partial|fail --band easy|medium|hard|edge-case [--add-mc "..."] --summary "..."
./tutor place <slug> s1=2 s2=0 s3=3 [--focus s2] [--link <artifact_path>]
```

## Teaching Loop

Mutating commands (`init`, `place`, `check`, `promote`, `explain`, `focus`, `branch`) and `map --verbose` automatically print the next recommended `ACTION:` block, so you rarely need a separate `./tutor next` call.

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
  [--transfer imitation|unfamiliar] \
  [--add-mc "misconception description"] \
  [--resolve-mc mc-001] \
  --note "what they actually showed"
./tutor promote <slug> <subskill> --reason "..."      # Deliberate promotion once floor met AND breadth genuinely earned
./tutor facet add <slug> <subskill> <id> "Description" # Add a competency facet (internal breadth checklist)
./tutor facet list <slug> <subskill>                  # Inspect covered vs uncovered facets
./tutor explain <slug> <subskill> --reason after_failures|user_override|new_material --note "..."
./tutor focus <slug> <subskill>                       # Override current focus
./tutor branch <slug> <branch_id>                     # Switch branch in a 2-level topic tree
./tutor branch <slug> --flatten                       # Merge every branch into one course, keeping levels and history
./tutor subskill add <slug> <id> "Full Name" [--short-name "Punchy"] [--level 0-5] [--position start|end] [--prereq <id>]
./tutor subskill remove <slug> <id>                   # Remove a subskill mid-session
./tutor prereq add|remove <slug> <subskill> <prereq>  # Wire/remove DAG prerequisite edges (cycle-checked)
./tutor encompass set|remove <slug> <subskill> <target> [0.0-1.0] # Override FIRe implicit credit weight
./tutor difficulty <slug> easier|normal|harder        # Adjust difficulty
```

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
./tutor summary <slug>                                # Final map + weakest/most-fragile areas + calibration
./tutor history <slug> [--limit 20]                   # Recent check log
```

## Language Plan, Phase Gates & Immersion/Output Logs (`--strategy language`)

```bash
./tutor plan <slug> --goal full_plan|tutor|deadline|maintain --minutes 15|30|60 \
  [--lang zh-CN|de-DE|...] [--script spoken_first|literacy] [--phase P1|P2|P3|P4] [--gloss-lang en] [--deadline YYYY-MM-DD] [--demote-existing] [--approved-by-user]
./tutor plan <slug> --show [--json]                   # Inspect goal, daily split, pace, and phase gate status
./tutor plan <slug> --advance-phase                   # Deterministically advance P1->P2->P3->P4 when gate passes
./tutor input <slug> <minutes> <source> <25|50|75|95> [--note "..."]      # Log outside comprehensible listening/reading
./tutor clip-check <slug> --speaker "..." --speed 1.0 --score 0.80 \
  --verified-via transcript|multimodal_audio [--clip-id "..."] [--note "..."] # Unseen native clip gate check
./tutor output <slug> <minutes> <chat|voice|human> [--error mc-001] [--note "..."] # Spoken output + recurring error IDs
```

## Dynamic Flashcards & Local Reviewer (`./tutor cards` / `./tutor review`)

Cards live in `state/cards/<slug>.json` (+ append-only `state/cards/<slug>-revlog.jsonl`), scheduled with FSRS-6. Cards **never** mutate `Session` subskill levels or count as promotion evidence.

```bash
./tutor review [slug] [--port 8765] [--lan] [--no-open]   # Launch The Listening Room local web reviewer (all courses or 1 course)
./tutor cards phrase <slug> [subskill] --text "昨天我去了北京。" --reading "zuótiān wǒ qù le Běijīng." --meaning "I went to Beijing yesterday." \
  [--gap "qù le" [--cue "Use qù (to go)"] [--anchor "zuótiān"]] [--kinds listen,speak,cloze] [--script "<native script if --text is romanized>"] \
  [--explanation "..."] [--origin-wrong "..."] [--facet <id>] [--misconception <id>] [--wave 1] [--lang zh-CN] [--tag <t>] [--next-day] [--force] [--json]
./tutor cards scene <slug> --file - [--taught "你 吗"] [--replace]   # Queue an unheard 2-4 turn conversation after the next review (JSON on stdin)
./tutor cards scene <slug>                                           # Show the conversation still waiting
# Standard way to mint language cards: linked Listen + Speak (+ Cloze with --gap), one card per phrase per day, counted as 1 mint.
./tutor cards add <slug> [subskill] --kind basic|cloze|contrast|audio_listen|audio_produce|tone_pair \
  --front "..." --back "..." [--anchor "zuótiān"] [--wave 1] [--facet <id>] [--misconception <id>] [--sibling-group <key>] \
  [--hint "..."] [--explanation "..."] [--origin-wrong "..."] [--tag grammar|cue|crux|formula|boundary] \
  [--left "A|body|note"] [--right "B|body|note"] \
  [--audio-text "..." [--audio-text-b "..."] | --audio-file <clip> [--audio-file-b <clip>]] \
  [--lang zh-CN --hanzi "..." --pinyin "..." [--sandhi-pinyin "..."] --english "..."] [--next-day] [--force]
# --next-day: first review at the next study day (4 AM local) instead of now.
# Language courses reject clozes, audio_listen, and audio_produce without audio (clozes and audio_listen also need --english),
# and grammar-label cloze cues ("past tense"); --force overrides on add, edit, and split.
./tutor cards list <slug> [--status active|suspended|retired|all] [--due] [--leeches] [--flagged] [--subskill <id>] [--json]
./tutor cards due [slug] [--all] [--limit N] [--json]      # Preview time-boxed daily queue (revlog-capped; wave-gated; debt-free re-entry)
./tutor cards pace <slug> [--daily-cap N] [--new-cap N] [--retention 0.85] [--minutes N] [--wave N] [--json] # Pace, active wave gate & 30d load forecast
./tutor cards seed-anki <slug> --approved-by-user [--anki-db <path>] [--deck "<substr>"] [--min-ivl 90] [--dry-run] [--json]
# Read-only Anki knowledge seed: ALWAYS ask user permission first; mature cards (>=90d) seed KNOWN CHUNKS only (never creates cards).
./tutor cards inbox [slug] [--json]                        # Flagged, leech, intraday-stuck, incomplete, and retire-ready cards
./tutor cards leeches [slug] [--json]                      # Leech cards with logged wrong answers side-by-side
./tutor cards edit <slug> <card_id> --reason "..." [--front ...] [--back ...] [--explanation ...] [--audio-text ...] [--english ...] [--resolve-flag] [--clear-leech] [--force]
./tutor cards split <slug> <card_id> --reason "..." --child "front|back[|hint[|audio_text[|english[|pinyin[|hanzi]]]]]" --child "..." [--child-kind <kind>] [--force]
# Children inherit the parent's audio locale, and its anchor when both are clozes.
./tutor cards retire <slug> <card_id> --reason "..." [--superseded-by <id>]
./tutor cards credit <slug> <card_id> [--note "..."]       # Good-equivalent FSRS credit from cold chat output (anti-parroting guarded)
./tutor cards flag <slug> <card_id> [--note "..."]         # Flag card for tutor triage
./tutor cards review-cli <slug> <card_id> --rating 1|2|3|4 [--typed "..."] [--ms N]
./tutor cards speak <slug> --text "..." [--lang zh-CN] [--voice auto] [--voice-index N] [--rate 1.0] [--context "..."] [--out <path>]
./tutor cards tts-status [--lang zh-CN] [--json]           # Inspect active neural TTS, hardware, or emit TTS_SETUP_REQUIRED onboarding
./tutor cards tts-config --backend elevenlabs|edge|http|mlx_qwen|none [--model ...] [--api-key-file <path>] [--url ...] [--voices ...]
# Recommended: ElevenLabs (eleven_v4_turbo, user supplies own ELEVENLABS_API_KEY or --api-key-file into gitignored 0600 state/audio/tts.json);
# alternatives: edge-tts (free, zero API key) or custom (--backend http / ELENCHUS_TTS_URL). No robotic stock OS TTS fallback.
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
  `steelman`, `crux`, `source_critique`, `synthesis`).
- **Level 4→5 (mastery)**: Same `>= 2` unprompted first-try floor + at least `1`
  `edge_case`/`adversarial` (or `devil_advocate=held`) pass AND at least `1` `teach_back` pass
  (in `open` mode: `steelman`/`adversarial`/`source_critique` + `teach_back`/`crux`/`synthesis`).
- **Embodied mode (`--embodied` / `./tutor embodied <slug> on`)**: For behavioral, physical, or performance skills where verbal chat alone cannot prove independent mastery. Leaves L0→L2 unchanged, requires `>= 1` `--kind exercise` real-world field rep for L2→L3, `>= 2` unprompted `--kind exercise` reps spanning `>= 2` distinct local calendar days (`>= 6h` apart) for L3→L4, and `>= 1` unprompted high-load/transfer `--kind exercise` rep in addition to standard L5 bars for L4→L5. In `--strategy language`, L4 and L5 also require `>= 1` unprompted `--kind exercise --transfer unfamiliar` rep (shadowing/`--transfer imitation` alone cannot graduate L4+).
- **Anti-parroting, retry-after-nudge & scaffold guards**: Checks within 2 turns of
  `./tutor explain` auto-downgrade to `post_explanation`; passes immediately following a
  `partial`/`fail` nudge auto-downgrade to `prompted`; `recall=scaffold` stepping stones never
  count toward the `2+` floor, tallies, or failure streaks.
- **Spaced review lapse**: Any `fail` or `partial` on `--review` drops the subskill by 1
  level, clears current evidence, resets the review interval, propagates upward FIRe penalty,
  and switches focus back to it.
