# Elenchus — the Socratic learning engine

A local, state-backed extension of [Jane Street's Socratic Tutor skill](https://github.com/janestreet/agent_skills/blob/master/socratic-tutor/SKILL.md) paired with a zero-dependency Python engine (`./tutor`) for mastery tracking, prerequisite graphs, spaced repetition, and cross-session memory. Also adds upfront curriculum research, open-ended & embodied modes, and anti-drift guardrails.

![Interactive prerequisite skill graph for How Electricity Works](./docs/electricity-skill-graph.jpg)

![Music theory skill graph paired with an interactive ear-training fretboard drill](./docs/music-theory-ear-drill.jpg)


## Why this exists when Jane Street’s skill is already really good

Raw LLMs just freestyle stuff with no long-term vision and weak theory of mind.

Example when I tried to learn how electricity worked: the original skill would keep introducing tons of terms all at once, and then it’d give textbook-style practice problems about current when I had no intuition for what current really was. This version looks up curricula and then does a lot of [Math Academy](https://www.justinmath.com/files/the-math-academy-way.pdf) type prerequisite graph stuff, so it began by building everything up from first principles starting with charge, and everything made way more sense to me.

LLMs are also sycophantic and prone to persona drift even though the skill says to be tough. After a while even the best model will forget the level-up rules and tell you you’re right even when your answer was garbage.

Solution: model calls `./tutor` every turn. The engine saves what you said, keeps the schedule and the level-up rules, and reminds the model what its next reply should look like, starting with whether you got it right. What to ask, and why you're stuck, is left to the model, because that takes reading your answers.

Overall, I think the original skill gives 80% of the results for 20% of the internal complexity. But since knowledge compounds, any improvement in efficiency may be worth a lot.


## Quickstart

**In a Claude project**, paste this into the project chat:

> Set up https://github.com/bwangc/elenchus and teach me linear algebra.

Claude sets itself up and saves progress in the project's files under `elenchus/`, so any thread can continue. You need a Claude plan that includes projects. Claude may ask you to connect GitHub once.

**On your computer**, give your coding agent this GitHub URL and ask it to install Elenchus. Progress stays on your machine. Open the folder in Antigravity, Codex, or Claude Code and start a course:
- `"Tutor me on how electricity works"`
- `"Let's build a music theory course augmented by some kind of audio tool"`
- `"Teach me how the world really works through the lenses of both Vaclav Smil and Robert Caro"`

As of Dec 2026 I find this tool to work best with Claude Opus 5.6 on low or medium effort, or Sonnet 5.6 on high. They came out on top in a blind test of 24 model and effort combinations, using simulated learners. Codex users: disable message predictions in Settings -> General -> Composer -> Show predictions.

To pick up where you left off in a fresh chat, say `"let's continue electricity"` (or whichever course you started). Regular one-off questions (`"what is X?"`) still get direct answers without starting a quiz.

**Commands during a session:**
- `"show progress"` / `"show graph"` to render the interactive skill graph
- `"review"` (or `"review, skip guitar today"`) for five due questions mixed from all your active courses
- `"harder"` / `"easier"` to adjust difficulty
- `"just tell me"` to explain the current question directly, then re-test from a fresh angle

**Skill graph notes:**
- Antigravity and Codex display the skill graph inline; Claude Code opens it in a side panel. Right-click the graph to switch light/dark theme in Claude Code.

### If you're the agent someone gave this link to

1. Clone the repo unless you already have it: `git clone https://github.com/bwangc/elenchus`. Only Python 3 is needed.
2. Read `AGENTS.md` in the clone, because it may not have loaded on its own.
3. If the user said what they want to learn, run `./tutor start` from the clone and begin. If they didn't, ask them that one question first.
4. In a Claude project, teach in a thread, not in the project chat. Offer to add this to the project instructions so later threads know, but don't add it unless they say yes:

   > For lessons and reviews, clone https://github.com/bwangc/elenchus, read its AGENTS.md, and run `./tutor start`.

## How it works

From Jane Street:
- **Diagnostic placement first**: New courses begin with a few questions spread across the topic to place each skill from `0/5` (unaware) up to `3/5` (can do with help), instead of starting from zero. Nothing gets called mastered from a couple of answers up front.
- **One question at a time**: Teaches through targeted questions rather than lectures, using narrower follow-ups to expose contradictions instead of handing over answers.
- **No illusion of competence**: Levels are earned across multiple independent, unprompted checks, with occasional devil's advocate challenges and a final mixed assessment before finishing.

Additions:
- **Upfront curriculum research**: Looks up canonical syllabi online before starting a course so the prerequisite DAG and granular facets mirror how the subject is actually taught, rather than improvising subskills on the fly.
- **Prerequisite graph, FIRe & knockout reviews**: Every course is mapped as a prerequisite DAG inspired by Math Academy's knowledge graph. Practicing advanced skills implicitly credits the fundamentals underneath them (FIRe), learning-speed scaling adapts review intervals per skill, and knockout reviews pick higher-level skills that refresh multiple prerequisites at once. Reaching `3/5` unlocks downstream skills so you layer and interleave instead of grinding one topic to death.
- **No cramming**: You can't take a skill from `1/5` to `4/5` (can do independently) in one evening. Lessons move on at `3/5`, and `4/5` needs an unaided answer on a later day. If that's all that's left, the tutor tells you you're done for today. After a break you get one warm-up question instead of a pile of reviews.
- **First answer vs. last answer**: Each course opens with the question it will end on. Your first answer is saved word for word, so you can see it next to your last one.
- **Programmatic anti-drift & anti-parroting guards**: Enforces the mastery bar in code instead of relying on prompt willpower. Checks right after an explanation or after a hint auto-downgrade so parroting never counts, L0-L1 scaffolding steps don't inflate progress, and promotions require an explicit second step after the floor is met. The tutor saves its questions and your answers, so you can check whether a level-up was earned.
- **Cross-course review**: Say `"review"` and get five questions mixed from whatever's due across your courses, without losing your place in any of them. Misses get fixed on the spot and come back in about a day. You can skip a course for the day or switch it off.
- **Interactive skill graph**: Auto-syncs with branch filters, level-up animations, and visible prereqs.
- **Three domain styles**:
  - **Exact subjects** (physics, math, programming, music theory): testable predictions, derivations, and practical coding or interactive drills.
  - **Open-ended subjects** (history, policy, strategy): tracks your evolving theses and probes reasoning and counterevidence without penalizing non-consensus views.
  - **Embodied skills** (guitar, training, habits): requires real-world practice reps rather than letting you level up on theory alone.
- **Cross-session memory**: Reads your mastered skills, active theses, and open misconceptions across separate courses so a new topic bridges directly from mental models you already know.
- **Verified visuals & vetted resources**: Pulls real Wikimedia Commons diagrams and maps inline (`./tutor media`), and links online resources when text falls short.
- **Local & private**: All sessions, automatic backups, and per-course notepads (`state/<slug>-notes.md`) stay on your machine in `state/` (gitignored). In a Claude project, these go in the project's files under `elenchus/` instead.
- **Optional sync**: To use the same courses on several computers or in cloud sessions, keep `state/`, `exercises/`, and `music-audio/` in a private repo of your own named `elenchus-lessons`. Clone it next to this folder on a new machine, and `./tutor` pulls before each command and pushes after it.

## Checking progress from the terminal

The agent runs `./tutor` behind the scenes during lessons, so you never have to use the CLI yourself. If you want to inspect your courses directly:

```bash
./tutor list                                         # Your courses, reviews due, and what you still remembered later
./tutor map <slug>                                   # ASCII skill map
./tutor summary <slug>                               # Where answers slipped, misconceptions, and what has held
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
