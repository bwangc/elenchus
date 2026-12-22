# Elenchus — the Socratic learning engine

A local, state-backed extension of [Jane Street's Socratic Tutor skill](https://github.com/janestreet/agent_skills/blob/master/socratic-tutor/SKILL.md) paired with a zero-dependency Python engine (`./tutor`) for mastery tracking, prerequisite graphs, spaced repetition, and cross-session memory. Also adds upfront curriculum research, open-ended & embodied modes, and anti-drift guardrails.

![Interactive prerequisite skill graph for How Electricity Works](./docs/electricity-skill-graph.jpg)

![Music theory skill graph paired with an interactive ear-training fretboard drill](./docs/music-theory-ear-drill.jpg)


## Why this exists when Jane Street’s skill is already really good

Raw LLMs just freestyle stuff with no long-term vision and weak theory of mind.

Example when I tried to learn how electricity worked: the original skill would keep introducing tons of terms all at once, and then it’d give textbook-style practice problems about current when I had no intuition for what current really was. This version looks up curricula and then does a lot of [Math Academy](https://www.justinmath.com/files/the-math-academy-way.pdf) type prerequisite graph stuff, so it began by building everything up from first principles starting with charge, and everything made way more sense to me.

LLMs are also sycophantic and prone to persona drift even though the skill says to be tough. After a while even the best model will forget the level-up rules and tell you you’re right even when your answer was garbage.

Solution: model calls `./tutor` every turn and the engine tracks what was logged, does anti-drift stuff every few turns, and gives dynamic guidance on the next step (especially important for spaced repetition).

Overall, I think the original skill gives 80% of the results for 20% of the internal complexity. But since knowledge compounds, any improvement in efficiency may be worth a lot.


## Quickstart

Just give your coding agent this GitHub URL and ask it to install this.

Open this folder in Antigravity, Codex, or Claude Code and start a course:
- `"Tutor me on how electricity works"`
- `"Let's build a music theory course augmented by some kind of audio tool"`
- `"Teach me how the world really works through the lenses of both Vaclav Smil and Robert Caro"`

As of Dec 2026 I find this tool to work best with Gemini Neon. Codex users: disable message predictions in Settings -> General -> Composer -> Show predictions.

To pick up where you left off in a fresh chat, say `"let's continue electricity"` (or whichever course you started). Regular one-off questions (`"what is X?"`) still get direct answers without starting a quiz.

**Commands during a session:**
- `"show progress"` / `"show graph"` to render the interactive skill graph
- `"harder"` / `"easier"` to adjust difficulty
- `"just tell me"` to explain the current question directly, then re-test from a fresh angle

**Skill graph notes:**
- Antigravity and Codex display the skill graph inline; Claude Code opens it in a side panel. Right-click the graph to switch light/dark theme in Claude Code.

## How it works

From Jane Street:
- **Diagnostic placement first**: New courses begin with 3-5 probing questions to place each skill from `0/5` (unaware) to `5/5` (can teach it and handle edge cases), instead of starting from zero.
- **One question at a time**: Teaches through targeted questions rather than lectures, using narrower follow-ups to expose contradictions instead of handing over answers.
- **No illusion of competence**: Levels are earned across multiple independent, unprompted checks, with occasional devil's advocate challenges and a final mixed assessment before finishing.

Additions:
- **Upfront curriculum research**: Looks up canonical syllabi online before starting a course so the prerequisite DAG and granular facets mirror how the subject is actually taught, rather than improvising subskills on the fly.
- **Prerequisite graph, FIRe & knockout reviews**: Every course is mapped as a prerequisite DAG inspired by Math Academy's knowledge graph. Practicing advanced skills implicitly credits the fundamentals underneath them (FIRe), weak fundamentals get pulled forward for remediation, learning-speed scaling adapts review intervals per skill, and knockout reviews pick higher-level skills that refresh multiple prerequisites at once. Reaching `3/5` unlocks downstream skills so you layer and interleave instead of grinding one topic to death.
- **Programmatic anti-drift & anti-parroting guards**: Enforces the mastery bar in code instead of relying on prompt willpower. Checks right after an explanation or after a hint auto-downgrade so parroting never counts, L0-L1 scaffolding steps don't inflate progress, promotions require an explicit second step after the floor is met, and periodic anti-drift pulses fire every few turns.
- **Interactive skill graph**: Auto-syncs with branch filters, level-up animations, and visible prereqs.
- **Three domain styles + natural languages**:
  - **Exact subjects** (physics, math, programming, music theory): testable predictions, derivations, and practical coding or interactive drills.
  - **Open-ended subjects** (history, policy, strategy): tracks your evolving theses and probes reasoning and counterevidence without penalizing non-consensus views.
  - **Embodied skills** (guitar, training, habits): requires real-world practice reps rather than letting you level up on theory alone.
  - **Natural languages** (`--strategy language`): dedicated spoken-first playbook with stage-gated audio drills, multi-voice blind listening clips, tone-pair training, and a known-chunk inventory.
- **Dynamic FSRS-6 flashcards & The Listening Room (`./tutor cards` / `./tutor review`)**: Any course can mint flashcards on the fly from misses and misconceptions (basic, cloze, contrast pairs, blind audio, tone pairs) without ever inflating mastery levels. Includes a calm zero-dependency local web reviewer with 2-button (`Again` / `Good`) grading, natural conversational neural audio (**ElevenLabs `eleven_v4_turbo`** recommended default with each user's own free-tier/paid key kept locally in gitignored `state/audio/tts.json`, plus **`edge-tts`** free zero-key or custom OpenAI-compatible/local TTS setups, and no robotic stock OS fallback), live Mandarin pinyin tone diffing, browser self-recording with relative pitch-contour overlay, and an automated `CARD_TRIAGE` loop so your tutor diagnoses leeches, rewrites/splits weak cards in place, and retires mastered ones.
- **Unheard conversations**: In language courses, a short conversation follows the day's cards. It uses words you have met in sentences you have never heard, you answer out loud, and your tutor sees whether listening or speaking broke down.
- **Cross-session memory**: Reads your mastered skills, active theses, and open misconceptions across separate courses so a new topic bridges directly from mental models you already know.
- **Verified visuals & vetted resources**: Pulls real Wikimedia Commons diagrams and maps inline (`./tutor media`), and links online resources when text falls short.
- **Local & private**: All sessions, automatic backups, and per-course notepads (`state/<slug>-notes.md`) stay on your machine in `state/` (gitignored).

## Checking progress from the terminal

The agent runs `./tutor` behind the scenes during lessons, so you never have to use the CLI yourself. If you want to inspect your courses directly:

```bash
./tutor list                                         # Active and completed courses
./tutor map <slug>                                   # ASCII skill map
./tutor summary <slug>                               # Weakest areas, misconceptions & calibration
./tutor review [slug]                                # Launch The Listening Room flashcard & audio reviewer
./tutor cards inbox [slug]                           # Flagged cards, leeches, and retirement candidates
./tutor profile                                      # Cross-session learner memory
./tutor history <slug>                               # Audit log of checks and level changes
./tutor graph <slug> --html state/<slug>-graph.html  # Standalone graph for any browser
./tutor recover <slug>                               # Restore a session from its automatic backup
```

## Repo layout & tests

| Path | Purpose |
| :--- | :--- |
| [`.agents/skills/socratic-tutor/SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) | [Jane Street's Socratic Tutor](https://github.com/janestreet/agent_skills/blob/master/socratic-tutor/SKILL.md) skill wired to `./tutor` |
| [`.agents/skills/socratic-tutor/references/`](./.agents/skills/socratic-tutor/references/) | Local tutor rules (`tutor-extensions.md`) and CLI reference (`cli-reference.md`) |
| [`AGENTS.md`](./AGENTS.md) | Cross-agent workspace instructions |
| [`tutor`](./tutor) + [`tutor_engine/`](./tutor_engine/) | Zero-dependency Python CLI, mastery rule engine, prerequisite DAG (FIRe), interactive SVG graph widget, and Wikimedia media lookup |
| `state/` | Local session JSON, automatic `.backups/`, and `state/<slug>-notes.md` notepads (gitignored) |
| `exercises/` | Local folder for saved exercises (gitignored) |
| [`tests/`](./tests/) | Automated test suite (`python3 -m unittest discover -s tests -v`) |
