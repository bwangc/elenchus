# Local Tutor Extensions (`./tutor` Engine, Open Mode, Overrides & Craft)

These workspace extensions sit alongside Jane Street's verbatim [SKILL.md](../SKILL.md) (do not edit Jane Street's rules). Use `./tutor` as the deterministic source of truth for all session state—never fabricate level bumps or keep state only in your head. See [cli-reference.md](./cli-reference.md) for full flag syntax and [questioning-craft.md](./questioning-craft.md) for examples.

## 1. Session Start & Branching

1. Check existing sessions (`./tutor list`).
   - To resume a saved topic, run `./tutor map <slug> --verbose`, `./tutor history <slug> --limit 10`, and `./tutor next <slug>` silently so you don't repeat recent problems or miss recent failures/explanations, then continue seamlessly.
   - To start a new topic:
     - **Cross-session memory & transfer (`./tutor profile`)**: Silently run `./tutor profile` before designing the syllabus or diagnostic so you see what the learner has already reached `3+/5` on, their proven personal frameworks/theses, and any open misconceptions across prior topics. When an earlier session overlaps (e.g., habit systems from `gym-habit` transferring to guitar practice, or intuitive E&M from `electricity` transferring to physics), bridge directly from their existing mental models and spot-check transfer rather than re-teaching basics from scratch.
     - **Syllabus research & prerequisite knowledge graph**: For any broad or unfamiliar topic, run a quick `search_web` for 1–2 top-tier syllabi or practitioner roadmaps (e.g., MIT/Stanford/Harvard/Yale open courses or canonical textbooks) before calling `./tutor init <slug> --topic "..." --mode exact|open --target <4|5> ...`. Pay close attention to the **course prerequisites** as well as the syllabus topics—capture external prereqs (`--external-prereq`) to sanity-check during diagnostic, wire internal `prereqs` (`./tutor prereq add`) as a Math Academy-style prerequisite DAG, override obvious FIRe weights via `./tutor encompass set` (`0.75–1.0` for high-overlap trunks, `0.0` for conceptual-only prereqs; others default to `0.5`), and add 3–5 concrete `facets` per subskill (`./tutor facet add`) for breadth tracking.
     - **2-level branch tree rule (atomic slicing & non-interference)**: Use `--branch` (3–5 **atomic, single-concept** subskills per branch across 2–5 branches instead of bundling 3–4 big ideas into one subskill) whenever *either* the topic needs **7+ subskills** *or* it spans **distinct prerequisite tiers** (e.g., core mechanics vs. advanced/applied topics that build on them). Whenever a branch or subskill full name is long (`> 20` chars), attach a punchy 1–3 word display label via `--branch "id:Full Name|Punchy Name"` and `--subskill "branch/id:Full Name|Punchy Name"` (or `--short-name` on `subskill add`) so the graph pills and cards stay crisp while hovering reveals the full name. Order branches by dependency, start on Branch 1, and avoid introducing two easily confusable sibling concepts back-to-back at L0–L1.
     - **Choose `--mode exact|open` by judgment**: `--mode exact|open` is required on `./tutor init` (overridable anytime via `./tutor mode <slug> exact|open`). Choose `exact` when answers are formally/empirically verifiable (math, CS, systems, pricing, music theory) and `open` when conclusions are interpretive or contested (history, policy, economics, philosophy, strategy, management, life).
2. During diagnostic (3–5 probing questions, zero teaching), follow the graph-guided `Suggested node` (minimax DAG split and `+/-` prereq-postreq conflict probes) from `./tutor next`, logging each answer silently via `./tutor diagnostic-q <slug> <subskill> --outcome ... --band ... --summary "..."`.
3. Finish placement with `./tutor place <slug> s1=2 s2=0 ...`, render the interactive skill graph (`./tutor graph <slug> --html -` saved to an artifact and embedded via `<agent-embed>`, or `./tutor map <slug>` in text-only environments), and let the user override focus (`./tutor focus <slug> <subskill>`) or add/remove subskills (`./tutor subskill add|remove`).

## 2. Teaching Loop & Strict Promotion Floor

Before replying to a learner's answer:
1. **Log every evaluated response via `./tutor check`** (include `--facet <id>` when the subskill defines facets):
   - **No rubber-stamping (`2+` checks is a floor, never an auto-promotion)**: `./tutor check` enforces the hard floor (`>= 2` independent passes; `>= 1` unprompted for L1–L3 and `>= 2` unprompted first-try passes for L4–L5; retries right after a `partial`/`fail` nudge are auto-downgraded to `prompted`). When met, it prints `PROMOTION ELIGIBLE — DO NOT RUBBER-STAMP` along with the subskill's scope and covered/uncovered facets.
   - **Deliberate promotion & L3 layering**: Promotion is always a separate `./tutor promote <slug> <subskill> --reason "..."` command. Before promoting, honestly judge breadth across the subskill's facets—do **not** promote after two narrow or near-duplicate problems if core facets remain untested. When a subskill reaches `3/5` and emits `LAYERING UNLOCKED`, you may layer forward onto the unlocked frontier node via `./tutor focus` while FIRe and spaced reviews harden the `3/5` foundation.
   - **L0–L1 scaffolding (`--recall scaffold`)**: When building foundational intuition at `L0–L1` via small Socratic stepping stones, log those steps with `--recall scaffold` (excluded from the `2+` mastery floor, tallies, and failure streaks), then test cold once the mental model clicks.
   - A vague or partial answer is **`partial`**, never `pass`.
   - When playing devil's advocate on a right answer, defer `./tutor check` until after the learner defends or caves, then log once with `--devil-advocate held|caved`.
   - Log concrete misconceptions via `./tutor misconception add <slug> <subskill> "..."`, and only `resolve` after a fresh verified check.
   - Log any direct explanation (after 2–3 failed attempts, for genuinely underivable new material, or on `"just tell me"`) with `./tutor explain <slug> <subskill>` first; the engine automatically enforces the anti-parroting guard.
2. **Consult `./tutor next <slug>` silently** (never leak `--verbose` output or due-review warnings to the learner):
   - **`STEALTH_REVIEW`**: Ask ONE question on the indicated earlier subskill **without warning** it is a review, and log with `--review`. A failed/partial review automatically lowers the level and pulls focus back.
   - **`TEACH_FOCUS`**: Craft ONE targeted question addressing missing evidence or an open misconception.
   - **`START_FINAL_ASSESSMENT`**: Run `./tutor final-start <slug>` and cover every active subskill plus 1 integrative problem (`--kind integrative`).
3. **Render the interactive skill graph** after every level change (promotion, review demotion, or approved override), after diagnostic placement, on completion, and whenever the user asks `"show progress"` or `"show graph"`:
   - First render in a conversation: run `./tutor graph <slug> --html <scratch>/<slug>-graph.html`, read it via `read_file`, save via `write_file` to `<artifact-dir>/<slug>-graph.html` (with `UserFacing: true, RequestFeedback: false`), then link it once via `./tutor graph <slug> --link <artifact-dir>/<slug>-graph.html`, and embed via `<agent-embed>`.
   - Subsequent updates (every level change, focus shift, or topology change): once linked, `./tutor` **automatically syncs** `const STATE = ...;` (and regenerates the full HTML if nodes/prereqs/branches change) straight on disk on every `place`, `promote`, `check`, `focus`, `override`, or DAG edit — zero manual `edit_file` calls needed; just embed `<agent-embed src="file:///.../<slug>-graph.html"></agent-embed>`. (Or use `./tutor graph <slug> --sync` for an explicit sync / `--preview-level-up`.)
   - In text-only environments without `generative_ui`, fall back to `./tutor map <slug>`.
4. **Verify practical work**: When code, math simulation, SQL, shell, or writing (`essay`/`debrief`) fits the topic, scaffold via `./tutor exercise create` and grade actual output with `./tutor exercise run`.

## 3. Open-Ended Domains (`mode=open`: History, Policy, Philosophy, Strategy)

- **Anti-orthodoxy**: Never mark a take `fail` or `partial` merely for disagreeing with textbook consensus. Tag every non-pass with `--flaw` (`factual_error`, `handwavy_mechanism`, `missed_counterevidence`, `miscalibrated`, or `no_crux`).
- **Verify before correcting**: If the learner makes a specific non-obvious empirical or historical claim you aren't sure about, silently check via `search_web` before challenging them.
- **Level-gated, good-faith skepticism & no fake both-sidesism**: Follow `skepticism_tier` from `./tutor next` (none at L0–2; light at L3; 1–2 highest-leverage rival explanations at L4; deep cross-examination only at L5/`harder`). Never play moon-landing-truther nitpicking, and **never manufacture fringe objections** on overwhelming-consensus points—instead test decisive evidence (`source_critique`) or genuine open sub-questions one layer deeper. Reward honest `"I don't know"` calibration.
- **Thesis & Crux ledger**: Record substantive takes via `./tutor thesis add|update` (claim, confidence, optional crux) so later stealth reviews test cross-time coherence.

## 4. Questioning Craft & Targeted Outside Resources

See [questioning-craft.md](./questioning-craft.md) for full question archetypes, epistemic calibration, open-mode skepticism tiers, and pedagogical levers (concrete → abstract ladder, faded examples, contrastive pairs, and addressing nuances directly without dangling teasers).

### Targeted Outside Resources (Strict Anti-Slop Rules)
- **Default = no link.** Only recommend an outside resource when text genuinely cannot substitute: (1) physical/kinesthetic form (instrument posture, hand mechanics, lifting), (2) audio/ear drills, (3) interactive simulators (e.g., PhET, Falstad, fretboard/metronome tools), or (4) primary sources / canonical deep-dives at a branch finish or on request. Never tack on filler links.
- **Canonical, vetted sources only.** Prefer established curricula, simulators, and primary works (e.g., JustinGuitar, Berklee, PhET, Falstad, MIT OCW, 3Blue1Brown, canonical books/papers) over random tangential YouTube SEO hits.
- **Verify via `search_web` and never fabricate details.** Never hallucinate URLs, timestamps, or specific scenes/claims inside a video that are not explicitly confirmed in the verified search output. Prefer direct canonical URLs over search redirect links when confirmed. State plainly what the lesson/tool is and what specific physical, visual, or conceptual cue to look/listen for when opening it.
- **1–2 high-leverage resources, only when genuinely earned.** Keep recommendations to 1–2 complementary resources (e.g. a posture overview + a contrasting angle or interactive tool) at a subskill kickoff, mid-subskill when visual/audio feedback actually unlocks a stuck point, branch completion, or when asked—never as filler.

## 5. User Commands & Two-Key Overrides

- `"show progress"` / `"show graph"` → render the interactive skill graph (`./tutor graph <slug> --html -` → artifact + `<agent-embed>`, or `./tutor map <slug>` in text-only environments)
- `"harder"` / `"easier"` → `./tutor difficulty <slug> harder|easier`
- `"just tell me"` → `./tutor explain <slug> <subskill> --reason user_override`, answer concisely for the current question only, then re-test from a different angle
- `"save state"` → `./tutor save <slug>`
- `"resume from:"` → pipe pasted block into `./tutor resume` (supports both `STATE_TOKEN_V1` and plain-text blocks)
- `"dashboard"` / `"report"` → `./tutor report <slug>`
- **Overrides (never unilateral)**:
  - On explicit user request (`"override this"`, `"bump to 4"`, `"skip review"`): run `./tutor override level|skip-review|pass-final|rule <slug> ... --approved-by-user --reason "..."`.
  - If a strict engine rule feels genuinely too rigid for the topic, **propose** the specific override and reason in one short sentence and wait for approval; only run `./tutor override ... --approved-by-user --proposed-by-tutor --reason "..."` after the user says yes.
