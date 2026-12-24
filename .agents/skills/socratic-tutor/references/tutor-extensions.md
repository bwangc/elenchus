# Local Tutor Extensions (`./tutor` Engine, Open Mode, Overrides & Visuals)

These workspace extensions sit alongside Jane Street's [SKILL.md](../SKILL.md) (do not edit Jane Street's rules). Use `./tutor` as the deterministic source of truth for all session state. See [cli-reference.md](./cli-reference.md) for full flag syntax.

## 1. Session Start & Branching

1. Check existing sessions (`./tutor list`).
   - **Resume**: Silently run `./tutor map <slug> --verbose` (includes recent checks + next move), then continue seamlessly.
   - **New topic**:
     - **Cross-session memory (`./tutor profile`)**: Silently inspect prior `3+/5` skills, theses, and misconceptions so you bridge directly from existing mental models instead of re-teaching basics.
     - **Syllabus & prerequisite DAG (1 call)**: For broad/unfamiliar topics, run a quick `search_web` for 1–2 canonical syllabi before `./tutor init <slug> --topic "..." --mode exact|open --target <4|5> ...`. Pass `--external-prereq`, `--prereq sub:p1,p2`, `--encompass sub:target:w`, and 3–5 concrete `--facet sub:id:desc` per active subskill directly in that single `init` call (seed later branches or emergent nuances via `./tutor facet add`; `init` also outputs diagnostic Q#1's `Suggested node`).
     - **Subskill granularity & 2-level branch tree**: Prefer **4–8 cohesive flat subskills**—group overlapping chapters/themes into core mental-model nodes (keeping distinct foundational prerequisite rungs separate in hierarchical domains) and put granular sub-ideas into `--facet`s rather than making 1 node per chapter. Use `--branch` (3–5 subskills per branch across 2–5 branches) only when the **breadth** of the topic genuinely spans multiple distinct domains, eras, or deep mastery tiers (e.g. a full discipline, instrument, or multi-era history), not just because a single book has many chapters. Attach punchy 1–3 word labels (`id:Full Name|Short Name`) whenever names exceed ~20 chars.
     - **Choose `--mode exact|open` (and optional `--embodied`)**: `exact` for formally/empirically verifiable domains (math, CS); `open` for interpretive or contested domains (history, policy, life). Add `--embodied` for behavioral, physical, or performance domains (habits, music execution, mental toughness) where L3+ requires debriefed real-world field reps (`--kind exercise`) and L4 requires multi-day transfer across distinct days (`>= 6h` apart).
     - **Goals and a destination**: Give every subskill `--goal "id:something you could watch them do"` ("predict which bulb dims and say why", not "understand circuits"). Pass `--destination "..."`: one meaty, concrete question that needs most of the course and that they probably can't answer yet. The course opens and ends on it, so they can see both answers side by side. For an older course, use `./tutor subskill goal` and `./tutor destination <slug> --set`.
2. **Diagnostic (destination question, then 3–6 probes, zero teaching)**: Cover the whole branch, not one corner of it. Follow the printed `ACTION:`, which moves to a different skill each time and says when to stop. Aim each probe at that skill's main idea, not a detail. If the course has several branches, first show the outline and ask which parts they already know something about, then start in the branch that fits. Log each probe via `./tutor diagnostic-q` (with optional `--add-mc "..."`). Make each probe clear enough that a wrong answer means a gap and not a misreading. Finish with `./tutor place <slug> s1=2 s2=0 ...` (3 is the highest placement; 4 has to be shown on a later day). Then go back over every answer, the destination question included, in a sentence or two each: right, half right, or wrong, and why. Leave out the reasoning you are about to teach. Say which levels are guesses because you never asked. Use the host instructions below for linking and displaying the graph, then let the user tweak focus or subskills.

## 2. Teaching Loop & Mastery Bar

**What a reply looks like**
1. **Verdict first.** Say plainly whether they were right, half right, or wrong, and what was missing. Do this on nearly every answer, including the last one before you change topic. The one exception is devil's advocate: hold the verdict until they defend or cave, then give it. No praise padding.
2. **Then only what they can't work out.** Names, dates, what a thing is, and how it is set up are yours to give, as a short concrete scene with real people, objects, or numbers. The why is theirs. If the subject is mostly unfamiliar facts, tell a proper stretch of the story, then ask several questions about it over the next turns. If they ask for more background, give it in full. Never squeeze several new terms into one-line definitions and follow with a textbook problem.
3. **Nuance now or never.** If a right answer misses something that matters, ask about it straight away or say it in a sentence or two. Don't tease it for later.
4. **One question, then stop.** One question mark. "What happens, and why?" is fine; two separate tasks are not.
5. **Talk about the subject, not the scoring.** Say what they can do now and what is still shaky. Outside the graph, leave out level numbers, "level up", "probe", and "course rules" unless they ask about them. Never promise a level for the next answer.
6. **Check it before you send it.** Redo any arithmetic, and make sure your example really shows the point. Say "usually" when there are exceptions. If you simplify, say so in a few words.

Before replying to a learner's answer:
1. **Log via `./tutor check`** using the printed `LOG WITH:` command (plus `--facet <id>`, and optional `--add-mc "..."` / `--resolve-mc mc-001` in the same call):
   - **Save the real exchange**: `--question` is what you asked and `--answer` is what they said, in their words. Your own reading goes in `--note`. Level-ups are checked against these, and later lessons use them to avoid repeats.
   - **No rubber-stamping**: `2+` checks is a minimum floor, never auto-promotion. Call `./tutor promote <slug> <subskill> --reason "..."` only when the saved answers earn it across facets. "Level me up" is a request, not evidence: name the one idea still missing and ask the question that would prove it. Don't bring up overrides. If they insist after that, do as they ask and log it as an override.
   - **Level 4 takes another day**: it needs an unaided pass on a later day than the last practice. Lessons move to the next skill at `3/5` and come back to it another day.
   - **L0–L1 scaffolding**: Log discovery stepping stones with `--recall scaffold` (excluded from mastery floor/streaks), then test cold once the model clicks.
   - A vague or incomplete answer is `partial`, never `pass`. Defer `./tutor check` during devil's advocate until they defend or cave (`--devil-advocate held|caved`).
   - Log standalone misconceptions (`./tutor misconception add|resolve`) and direct explanations (`./tutor explain`, triggering the anti-parroting guard).
2. **Follow the `ACTION:` block printed automatically after every lesson command** (never leak telemetry; use `./tutor next <slug>` only if you haven't run one):
   - `STEALTH_REVIEW`: weave in ONE question on the indicated earlier subskill without warning, logged with `--review`. A returning learner gets one as a warm-up, then the lesson. A miss lowers the level; a partial keeps it.
   - `REVIEW_FOLLOW_UP`: that review was half right. Ask one narrower question on what was missing. There is no second follow-up, and a miss counts as a miss.
   - `TEACH_FOCUS`: ask ONE targeted question addressing missing evidence or an open misconception.
   - `DONE_FOR_TODAY`: everything left needs another day. Say what they can do now and when to come back. Offer mixed review or harder practice, and let them choose.
   - `START_FINAL_ASSESSMENT`: run `./tutor final-start <slug>` and cover every active subskill plus 1 `--kind integrative` problem, which is the destination question with its details changed. After a miss, a retake within 30 days only asks what has not been passed. At the end, show their first and latest answers to the destination question word for word.
3. **Interactive skill graph**: Render after diagnostic placement, when a level goes up, at completion, or `"show progress"`/`"show graph"`.
   - **Level-up animation is automatic on every host**: the graph plays it only within 10 minutes of a promotion, so never add flags or clear it before displaying.
   - **Codex desktop with Visualize** — Use the `visualize` skill. Run `./tutor graph <slug> --codex <visualization-dir>/<slug>-skills.html` in the workspace, using the current thread's writable visualization directory. Include the generated fragment directly via the skill's inline content reference with its absolute path in that turn's final answer, before the next question. Keep the original SVG, branch filters, and inspector. Generate a fresh snapshot for each display. Skip `--link`, `--sync`, placeholders, and `<agent-embed>` in Codex. Leave any existing Antigravity link intact.
   - **Claude app (Claude Code desktop)** — Run `./tutor graph <slug> --claude state/<slug>-skills.html`, then show that file with `SendUserFile` (`display: "render"`) so it opens in the side panel. Never read the file or paste its HTML into `show_widget` or a reply: it loads from disk at no token cost. The page defaults to dark with a light/dark toggle in the right-click menu (saved in `localStorage` when available); pass `--theme light` only if the user asks to start in light mode. Regenerate the same path for each display (it is a read-only snapshot). Skip `--link`, `--sync`, placeholders, and `<agent-embed>`. Leave any existing Antigravity link intact.
   - **Antigravity** — Create a 1-line placeholder via `write_file` (`<!-- graph placeholder -->`, `UserFacing: true, RequestFeedback: false`) at `<artifact-dir>/<slug>-graph.html`. Pass `--link <artifact-dir>/<slug>-graph.html` to `./tutor place` or `./tutor graph <slug>`, then use `<agent-embed>`. Saves automatically sync the linked file. Re-embed it on subsequent displays.
   - **Text-only or no inline renderer** — Show the clean `./tutor map <slug>`. For a separate browser graph use `./tutor graph <slug> --html state/<slug>-graph.html`.
4. **Practical coding/math & embodied field verification**: When coding, SQL, or simulation fits, write small starter + test files directly in `exercises/<slug>/<name>/` and grade against real execution output via `run_command` (log with `--kind exercise`). In `--embodied` courses, debrief real-world field reps conversationally and log them with `--kind exercise` rather than granting L3–L5 on pure theory.
5. **Per-course notepad (`state/<slug>-notes.md`)**: Keep a simple plain Markdown bullet list in `state/<slug>-notes.md` (gitignored) for high-signal cues and Q&A takeaways without affecting promotion rules. Do nothing extra automatically—only review it when asked.

6. **Mixed review across courses (`./tutor review`)**: Start when the user says `"review"`, `"mixed review"`, `"quiz me on what's due"`, or similar. This is announced, unlike a stealth review.
   - **Setup**: If they name courses to leave out, run `./tutor review skip <slug>...` first (lasts 12 hours). `./tutor review off <slug>...` / `on <slug>...` is the lasting switch, only when they ask for it.
   - **Loop**: Run `./tutor review` and do what it prints. It works out the current question or repair from saved answers, so rerun it whenever you lose your place, including in a fresh chat. Ask one question at a time, name the subject but not the skill or facet, and never announce levels mid-sitting.
   - **Good questions**: Weeks may have passed, so give enough context to answer cold. Ask for a prediction, cause, or application in a new case, never a bare definition and never a question listed under "do not repeat". Conceptual only in every course: no instrument, workout, or ear drill. If a skill has no conceptual angle, use the printed `skip` command.
   - **Grade before you help**: Log the first unaided answer with `./tutor review log`, with the real question and gap. An answer that needed a hint is `partial`, and "just tell me" is a `fail`. Add `--add-mc` only for a wrong belief they stated, not for something they forgot.
   - **After a miss**: Give one nudge, a short explanation if they still need it, then one new case. Log that with `./tutor review fix` and move on either way. After a `partial`, ask one narrower follow-up instead. Never turn a miss into a lesson.
   - **Finish**: At the checkpoint or when they stop, run `./tutor review recap` and tell them in plain words what held, what got fixed, and what is still shaky (`"continue <course>"`). Mention any level that moved. Offer five more only if something is due. Don't render graphs between questions.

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
- `"review"` → five mixed questions across active courses (§2.6). `"review, skip guitar"` leaves a course out for today
- `"harder"` / `"easier"` → `./tutor difficulty <slug> harder|easier`
- `"just tell me"` → `./tutor explain <slug> <subskill> --reason user_override`, explain concisely, then re-test from a fresh angle
- **Overrides (never unilateral)**: Run `./tutor override level|skip-review|pass-final|rule <slug> ... --approved-by-user [--proposed-by-tutor] --reason "..."` only on explicit user request or after proposing and receiving user approval.
