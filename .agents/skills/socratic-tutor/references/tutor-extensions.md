# Local Tutor Extensions (`./tutor` Engine, Open Mode, Overrides & Visuals)

These workspace extensions sit alongside Jane Street's [SKILL.md](../SKILL.md) (do not edit Jane Street's rules). Use `./tutor` as the deterministic source of truth for all session state. See [cli-reference.md](./cli-reference.md) for full flag syntax.

## 1. Session Start & Branching

1. Check existing sessions (`./tutor list`).
   - **Resume**: Silently run `./tutor map <slug> --verbose`, `./tutor history <slug> --limit 10`, and `./tutor next <slug>`, then continue seamlessly.
   - **New topic**:
     - **Cross-session memory (`./tutor profile`)**: Silently inspect prior `3+/5` skills, theses, and misconceptions so you bridge directly from existing mental models instead of re-teaching basics.
     - **Syllabus & prerequisite DAG**: For broad/unfamiliar topics, run a quick `search_web` for 1–2 canonical syllabi before `./tutor init <slug> --topic "..." --mode exact|open --target <4|5> ...`. Capture `--external-prereq`, wire internal `prereqs` (`./tutor prereq add`), override obvious FIRe weights (`./tutor encompass set`), and add 3–5 concrete `facets` per subskill (`./tutor facet add`).
     - **2-level branch tree**: Use `--branch` (3–5 atomic subskills per branch across 2–5 branches) whenever the topic needs **7+ subskills** or spans distinct prerequisite tiers. Attach punchy 1–3 word labels (`id:Full Name|Short Name`) whenever names exceed ~20 chars.
     - **Choose `--mode exact|open`**: `exact` for formally/empirically verifiable domains (math, CS); `open` for interpretive or contested domains (history, policy, life).
2. **Diagnostic (3–5 questions, zero teaching)**: Follow `Suggested node` from `./tutor next`, logging each probe via `./tutor diagnostic-q`. Finish with `./tutor place <slug> s1=2 s2=0 ...`, render the interactive skill graph, and let the user tweak focus or subskills.

## 2. Teaching Loop & Mastery Bar

Before replying to a learner's answer:
1. **Log via `./tutor check`** (with `--facet <id>` when defined):
   - **No rubber-stamping**: `2+` checks (`>= 1` unprompted for L1–L3; `>= 2` unprompted first-try for L4–L5) is a minimum floor, never auto-promotion. Call `./tutor promote <slug> <subskill> --reason "..."` only when breadth across facets is genuinely earned. Hitting `3/5` unlocks downstream layering via `./tutor focus`.
   - **L0–L1 scaffolding**: Log discovery stepping stones with `--recall scaffold` (excluded from mastery floor/streaks), then test cold once the model clicks.
   - A vague or incomplete answer is `partial`, never `pass`. Defer `./tutor check` during devil's advocate until they defend or cave (`--devil-advocate held|caved`).
   - Log misconceptions (`./tutor misconception add|resolve`) and direct explanations (`./tutor explain`, triggering the anti-parroting guard).
2. **Consult `./tutor next <slug>` silently** (never leak telemetry):
   - `STEALTH_REVIEW`: weave in ONE question on the indicated earlier subskill without warning, logged with `--review`.
   - `TEACH_FOCUS`: ask ONE targeted question addressing missing evidence or an open misconception.
   - `START_FINAL_ASSESSMENT`: run `./tutor final-start <slug>` and cover every active subskill plus 1 `--kind integrative` problem.
3. **Interactive skill graph**: Render after diagnostic placement, every level change, completion, or `"show progress"`/`"show graph"`.
   - First render: create a 1-line placeholder artifact via `write_file` (`<!-- graph placeholder -->`, `UserFacing: true, RequestFeedback: false`) at `<artifact-dir>/<slug>-graph.html`, link it once via `./tutor graph <slug> --link <artifact-dir>/<slug>-graph.html` (which writes the full HTML directly on disk without loading it into context), and embed via `<agent-embed>`.
   - Subsequent updates: `./tutor` auto-syncs the linked HTML file on every save—just re-embed `<agent-embed>`. On `"show progress"` / `"show graph"`, run `./tutor graph <slug> --sync` first so any expired level-up pulse clears cleanly. Fall back to `./tutor map <slug>` in text-only environments.
4. **Practical coding/math verification**: When coding, SQL, or simulation fits, write small starter + test files directly in `exercises/<slug>/<name>/` and grade against real execution output via `run_command` (log with `--kind exercise`).
5. **Per-course notepad (`personal/<slug>-notes.md`)**: Keep a simple plain Markdown bullet list in `personal/<slug>-notes.md` (gitignored) for high-signal cues and Q&A takeaways without affecting promotion rules. Do nothing extra automatically—only review it when asked.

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

- `"show progress"` / `"show graph"` → `./tutor graph <slug> --sync`, then embed `<agent-embed>` (`./tutor map <slug>` in text-only environments)
- `"harder"` / `"easier"` → `./tutor difficulty <slug> harder|easier`
- `"just tell me"` → `./tutor explain <slug> <subskill> --reason user_override`, explain concisely, then re-test from a fresh angle
- `"save state"` / `"resume from:"` → `./tutor save <slug>` / pipe into `./tutor resume`
- **Overrides (never unilateral)**: Run `./tutor override level|skip-review|pass-final|rule <slug> ... --approved-by-user [--proposed-by-tutor] --reason "..."` only on explicit user request or after proposing and receiving user approval.
