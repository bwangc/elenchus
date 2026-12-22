# Local Tutor Extensions (`./tutor` Engine, Open Mode, Overrides & Visuals)

These workspace extensions sit alongside Jane Street's [SKILL.md](../SKILL.md) (do not edit Jane Street's rules). Use `./tutor` as the deterministic source of truth for all session state. See [cli-reference.md](./cli-reference.md) for full flag syntax. For natural-language courses, always read [language-learning.md](./language-learning.md) before starting or resuming.

## 1. Session Start & Branching

1. Check existing sessions (`./tutor list`).
   - **Resume**: Silently run `./tutor map <slug> --verbose` (includes recent checks + next move), then continue seamlessly.
   - **New topic**:
     - **Cross-session memory (`./tutor profile`)**: Silently inspect prior `3+/5` skills, theses, and misconceptions so you bridge directly from existing mental models instead of re-teaching basics.
     - **Syllabus & prerequisite DAG (1 call)**: For broad/unfamiliar topics, run a quick `search_web` for 1–2 canonical syllabi before `./tutor init <slug> --topic "..." --mode exact|open --target <4|5> ...`. Pass `--external-prereq`, `--prereq sub:p1,p2`, `--encompass sub:target:w`, and 3–5 concrete `--facet sub:id:desc` per active subskill directly in that single `init` call (seed later branches or emergent nuances via `./tutor facet add`; `init` also outputs diagnostic Q#1's `Suggested node`).
     - **Subskill granularity & 2-level branch tree**: Prefer **4–8 cohesive flat subskills**—group overlapping chapters/themes into core mental-model nodes (keeping distinct foundational prerequisite rungs separate in hierarchical domains) and put granular sub-ideas into `--facet`s rather than making 1 node per chapter. Use `--branch` (3–5 subskills per branch across 2–5 branches) only when the **breadth** of the topic genuinely spans multiple distinct domains, eras, or deep mastery tiers (e.g. a full discipline, instrument, or multi-era history), not just because a single book has many chapters. Attach punchy 1–3 word labels (`id:Full Name|Short Name`) whenever names exceed ~20 chars.
     - **Choose `--mode exact|open` (and optional `--embodied`)**: `exact` for formally/empirically verifiable domains (math, CS); `open` for interpretive or contested domains (history, policy, life). Add `--embodied` for behavioral, physical, or performance domains (habits, music execution, mental toughness) where L3+ requires debriefed real-world field reps (`--kind exercise`) and L4 requires multi-day transfer across distinct days (`>= 6h` apart).
     - **Natural-language courses**: Before `./tutor init` on any natural language, read [language-learning.md](./language-learning.md), lock goal mode (`full_plan|tutor|deadline|maintain`) + daily minutes via `./tutor plan`, pass `--strategy language` (usually with `--mode exact --embodied`), and always ask explicit user permission before reading any external Anki database (`./tutor cards seed-anki --approved-by-user`).
2. **Diagnostic (3–5 questions, zero teaching)**: Follow `Suggested node` printed by `init`/`diagnostic-q`, logging each probe via `./tutor diagnostic-q` (with optional `--add-mc "..."`). Finish with `./tutor place <slug> s1=2 s2=0 ...`. Use the host instructions below for linking and displaying the graph, then let the user tweak focus or subskills.

## 2. Teaching Loop & Mastery Bar

Before replying to a learner's answer:
1. **Log via `./tutor check`** (with `--facet <id>`, and optional `--add-mc "..."` / `--resolve-mc mc-001` in the same call):
   - **No rubber-stamping**: `2+` checks (`>= 1` unprompted for L1–L3; `>= 2` unprompted first-try for L4–L5) is a minimum floor, never auto-promotion. Call `./tutor promote <slug> <subskill> --reason "..."` only when breadth across facets is genuinely earned. Hitting `3/5` unlocks downstream layering via `./tutor focus`.
   - **L0–L1 scaffolding**: Log discovery stepping stones with `--recall scaffold` (excluded from mastery floor/streaks), then test cold once the model clicks.
   - A vague or incomplete answer is `partial`, never `pass`. Defer `./tutor check` during devil's advocate until they defend or cave (`--devil-advocate held|caved`).
   - Log standalone misconceptions (`./tutor misconception add|resolve`) and direct explanations (`./tutor explain`, triggering the anti-parroting guard).
2. **Follow the `ACTION:` block printed automatically by `check`/`promote`/`explain`/`place`/`focus`/`branch`** (never leak telemetry; use `./tutor next <slug>` only if you haven't run a mutating command):
   - `STEALTH_REVIEW`: weave in ONE question on the indicated earlier subskill without warning, logged with `--review`.
   - `TEACH_FOCUS`: ask ONE targeted question addressing missing evidence or an open misconception.
   - `START_FINAL_ASSESSMENT`: run `./tutor final-start <slug>` and cover every active subskill plus 1 `--kind integrative` problem.
3. **Interactive skill graph**: Render after diagnostic placement, every level change, completion, or `"show progress"`/`"show graph"`.
   - **Level-up animation is automatic on every host**: the graph plays it only within 10 minutes of a promotion, so never add flags or clear it before displaying.
   - **Codex desktop with Visualize** — Use the `visualize` skill. Run `./tutor graph <slug> --codex <visualization-dir>/<slug>-skills.html` in the workspace, using the current thread's writable visualization directory. Include the generated fragment directly via the skill's inline content reference with its absolute path in that turn's final answer, before the next question. Keep the original SVG, branch filters, and inspector. Generate a fresh snapshot for each display. Skip `--link`, `--sync`, placeholders, and `<agent-embed>` in Codex. Leave any existing Antigravity link intact.
   - **Claude app (Claude Code desktop)** — Run `./tutor graph <slug> --claude state/<slug>-skills.html`, then show that file with `SendUserFile` (`display: "render"`) so it opens in the side panel. Never read the file or paste its HTML into `show_widget` or a reply: it loads from disk at no token cost. The page defaults to dark with a light/dark toggle in the right-click menu (saved in `localStorage` when available); pass `--theme light` only if the user asks to start in light mode. Regenerate the same path for each display (it is a read-only snapshot). Skip `--link`, `--sync`, placeholders, and `<agent-embed>`. Leave any existing Antigravity link intact.
   - **Antigravity** — Create a 1-line placeholder via `write_file` (`<!-- graph placeholder -->`, `UserFacing: true, RequestFeedback: false`) at `<artifact-dir>/<slug>-graph.html`. Pass `--link <artifact-dir>/<slug>-graph.html` to `./tutor place` or `./tutor graph <slug>`, then use `<agent-embed>`. Saves automatically sync the linked file. Re-embed it on subsequent displays.
   - **Text-only or no inline renderer** — Show the clean `./tutor map <slug>`. For a separate browser graph use `./tutor graph <slug> --html state/<slug>-graph.html`.
4. **Practical coding/math & embodied field verification**: When coding or simulation fits, write small starter + test files directly in `exercises/<slug>/<name>/` and grade against real execution output via `run_command` (log with `--kind exercise`). In `--embodied` courses, debrief real-world field reps conversationally and log them with `--kind exercise` rather than granting L3–L5 on pure theory.
5. **Dynamic Flashcards & Listening Room (`./tutor cards` / `./tutor review`)**: Any course can mint targeted FSRS-6 flashcards on the fly (`basic`, `cloze`, `contrast`, `audio_listen`, `audio_produce`, `tone_pair`) stored in `state/cards/<slug>.json` + `state/cards/<slug>-revlog.jsonl`. Running `./tutor review` with no slug interleaves due cards across *all* active courses into one calm, time-boxed daily queue.
   - **Hard separation**: Cards train atomic retrieval and mental rehearsal; subskills measure understanding and real-world execution. Card reviews **never** change subskill levels or count as promotion evidence.
   - **What to mint by course type (mint selectively, `<= 3` per sitting, from real misses/misconceptions with `--origin-wrong` or high-value anchors):**
     - `exact` (math, CS, physics, music): boundary-case predictions, formula-meaning `cloze`s, and `contrast` cards separating confusable laws/mechanisms (never bare textbook definitions).
     - `open` (history, policy, strategy): high-leverage causal anchors, key base rates/timelines, and `contrast` cards pairing rival explanations with their falsifying crux (never orthodoxy trivia).
     - `embodied` (guitar, gym, habits, mental toughness): **Trigger -> Micro-Protocol** mental-rehearsal cards (situation/urge/bottleneck on front, exact pre-committed response or slow-accuracy drill cue on back; never abstract theory definitions, and never a substitute for real `--kind exercise` field reps).
     - `language`: separate blind `audio_listen` and `audio_produce` cards linked via `--sibling-group`, `tone_pair` minimal contrasts, and grammar `contrast`/`cloze` chunks.
   - **Closed loop**: `./tutor next`, `./tutor resume`, and `./tutor map --verbose` surface `Cards:` signals, `CARD SEEDS`, `KNOWN CHUNKS`, and `CARD_TRIAGE` whenever the learner flags cards or hits leeches (`>= 4` lapses) in `./tutor review`. Run `./tutor cards inbox <slug>` to inspect logged mistakes and repair them in place (`edit`, `split`, or add a `contrast` card) without losing FSRS history; run `./tutor cards credit` when a learner produces a due item cold in chat; run `./tutor cards retire` when an atomic card is `retire-ready` (`S >= 180d` and parent subskill `>= L4`).
6. **Per-course notepad (`state/<slug>-notes.md`)**: Keep a simple plain Markdown bullet list in `state/<slug>-notes.md` (gitignored) for high-signal cues and Q&A takeaways without affecting promotion rules. Do nothing extra automatically—only review it when asked.

## 3. Open-Ended Domains (`mode=open`)

- **Anti-orthodoxy**: Never penalize a take merely for disagreeing with consensus. Tag every non-pass with `--flaw` (`factual_error`, `handwavy_mechanism`, `missed_counterevidence`, `miscalibrated`, or `no_crux`).
- **Verify before correcting**: Fact-check niche empirical/historical claims via `search_web` before challenging them.
- **Level-gated skepticism & no fake both-sidesism**: Follow `skepticism_tier` from `./tutor next` (none at L0–2; light at L3; 1–2 top rival explanations at L4; deep cross-examination at L5/`harder`). Never manufacture crank objections on settled consensus—test decisive evidence (`source_critique`) or open sub-questions instead.
- **Thesis & Crux ledger**: Record substantive views via `./tutor thesis add|update` so later reviews test cross-time coherence.

## 4. Visuals & Targeted Outside Resources

- **Inline Wikimedia images (`./tutor media`) — use proactively.** Visuals like historical maps and classic scientific diagrams are often useful. Run `./tutor media "<query>"` to fetch verified direct Wikimedia Commons HTTPS URLs and embed them inline via `![caption](url)`. Skip `read_file` inspection when the title and description make the image clear; only use `--download <scratch_path>` + `read_file` when uncertain.
- **External links & videos — high-leverage only (default = no link).** Recommend 1–2 complementary, vetted resources (established curricula, interactive simulators like PhET/Falstad, or primary sources—never random YouTube SEO hits or filler) only when text and static images genuinely fall short: physical/kinesthetic form, audio/ear drills, interactive simulation, or deep-dives at a kickoff, stuck point, branch finish, or on request.
- **Never invent unseen image/video details.**

## 5. User Commands & Two-Key Overrides

- `"show progress"` / `"show graph"` → display the saved session using the host instructions in §2. A graph request alone does not start or resume a lesson.
- `"harder"` / `"easier"` → `./tutor difficulty <slug> harder|easier`
- `"just tell me"` → `./tutor explain <slug> <subskill> --reason user_override`, explain concisely, then re-test from a fresh angle
- **Overrides (never unilateral)**: Run `./tutor override level|skip-review|pass-final|rule <slug> ... --approved-by-user [--proposed-by-tutor] --reason "..."` only on explicit user request or after proposing and receiving user approval.
