# Elenchus — Local Mastery Workspace

A rigorous, state-backed implementation of Jane Street's [`SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) with a zero-dependency Python engine (`./tutor`) that enforces mastery floors, spaced reviews, knowledge graphs, and cross-session memory programmatically.

![Interactive prerequisite skill graph for How Electricity Works](./docs/electricity-skill-graph.jpg)

*Interactive prerequisite DAG with branch filters, mastery progress, focus glow, and skill inspector.*

![Music theory skill graph paired with an interactive ear-training fretboard drill](./docs/music-theory-ear-drill.jpg)

*Live tutoring session pairing the skill graph with an inline interactive audio ear-training drill.*

## What's Inside

| Path | Purpose |
| :--- | :--- |
| [`.agents/skills/socratic-tutor/SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) | Jane Street Socratic Tutor skill wired to `./tutor` extensions |
| [`.agents/skills/socratic-tutor/references/`](./.agents/skills/socratic-tutor/references/) | Local tutor extensions (`tutor-extensions.md`) and CLI reference (`cli-reference.md`) |
| [`AGENTS.md`](./AGENTS.md) | Cross-agent workspace rules (Antigravity, Claude Code, Codex, etc.) |
| [`tutor`](./tutor) + [`tutor_engine/`](./tutor_engine/) | Pure Python 3 CLI, rule engine, prerequisite DAG (FIRe/compression), interactive SVG/HTML skill graph widget, cross-session profile, and Wikimedia media lookup |
| `state/` | Local per-topic JSON state and `state/<slug>-notes.md` notepads (gitignored) |
| `personal/` | Standalone personal docs and notes outside specific courses (gitignored) |
| [`tests/`](./tests/) | Automated unit test suite verifying every rule and CLI flow |

## Quickstart

### 1. Learn with an AI Agent
Open this folder in Antigravity (or Claude Code / Codex) and say:
- `"Tutor me on how electricity works"`
- `"Let's build a music theory course augmented by some kind of audio tool"`
- `"Teach me how the world really works through the lenses of both Vaclav Smil and Robert Caro"`

Commands during a session:
- `"show progress"` / `"show graph"` — render the auto-synced interactive skill graph
- `"harder"` / `"easier"` — adjust difficulty
- `"just tell me"` — explain the current question directly, then re-test from a fresh angle

In Codex desktop with Visualize available, try `"Show my guitar graph"` with a saved guitar course. The tutor renders the same interactive SVG as Antigravity, including the branch filters, focus glow, prerequisite highlighting, and skill inspector. Click a card to pin it. Selecting a card only changes the view.

Fresh Codex progress views open on **All** so you can see earned glows across branches. Select a branch to highlight it. The tutor keeps your teaching focus, and level-up animations still open on the active branch.

In the Claude desktop app (Code tab), the tutor writes the same widget as a self-contained page with `./tutor graph <slug> --claude state/<slug>-skills.html` and opens it in the side panel. The file loads from disk, so showing the graph costs no tokens. The side panel can't detect the app theme, so the page is dark by default; pass `--theme light` if you use the app in light mode.

Each Codex or Claude graph is a snapshot of the shared local session. New graphs appear after placement, level changes, completion, and progress requests. Earlier Codex messages keep their snapshots; the Claude file is rewritten in place. The Antigravity link stays in the session, and text-only clients use `./tutor map`.

### 2. Inspect from the Terminal

```bash
./tutor list                              # Active & completed sessions
./tutor map <slug> --verbose              # Standard mentor view for resuming a lesson
./tutor profile                           # Cross-session learner memory digest
./tutor map <slug>                        # ASCII skill map
./tutor graph <slug> --codex <path.html>  # Inline fragment for Codex with Visualize
./tutor graph <slug> --claude <path.html> # Self-contained page for the Claude app side panel
./tutor graph <slug> --html <path.html>   # Standalone document for a browser
./tutor summary <slug>                    # Weakest areas, misconceptions & calibration
./tutor history <slug>                    # Audit log of checks & level changes
./tutor media "<query>"                   # Verified Wikimedia Commons image URLs
```

For optional read-only previews, `./tutor resume <slug>` shows the latest five diagnostic probes or four checks in the active branch plus the next action. `./tutor profile --brief` lists courses, skills at 3+/5, active theses and open misconceptions. Both omit detail. The tutor continues to use `map --verbose` and the full `profile` for lessons.

### 3. Protect and recover a course

Each course keeps one previous JSON save in `state/.backups/<slug>.json`. The first save creates the recovery copy. Later saves rotate it automatically, including an explicit `init --overwrite`. The course, backup and lock files stay local and are ignored by Git. Notes and exercises are separate files outside this backup.

```bash
./tutor recover <slug>            # Restore a missing or damaged session
./tutor recover <slug> --replace  # Swap a readable session with its previous save
```

Recovery validates the backup and refreshes the restored course’s linked graph. A damaged original is preserved in `state/.backups/<slug>.damaged`. To undo a swap, repeat `--replace` before the next save.

Commands that edit the same course run one at a time. Python callers saving an outdated copy get a conflict error and must reload before applying their change. Use an HTML file for graphs. Graph writes reject session files and aliases pointing to them.

### 4. Resume a diagnostic or assessment

During a diagnostic, `map --verbose` includes all probe summaries from the active branch. Placement runs once per branch. Switching branches preserves each final assessment, and repeating `final-start` continues an active attempt. Each skill needs its own passing check plus a separate integrative problem for the branch. Starting early with `--force` still requires reaching the target to complete. A later review that drops a skill below target reopens that branch for teaching.

## Key Engine Invariants

1. **Strict anti-inflation floor + deliberate promotion**: Leveling up requires `>= 2` independent passing checks since the last level change (`>= 1` unprompted for L1–L3; `>= 2` unprompted first-try for L4–L5), no caving under devil's advocate, and a separate `./tutor promote --reason "..."` call guided by internal `facets`.
2. **Anti-parroting & scaffolding guards**: Immediate checks after `./tutor explain` auto-downgrade to `post_explanation`; retries after nudges auto-downgrade to `prompted`; L0–L1 discovery steps (`--recall scaffold`) never inflate the mastery floor.
3. **Prerequisite DAG, FIRe & Knockout Reviews**: Cycle-checked prerequisite DAG with FIRe implicit review credit, upward failure penalties, learning-speed interval scaling, knockout review selection, minimax diagnostic probing, and `3/5` downstream layering unlocks.
4. **Interactive Auto-Syncing Skill Graph**: `./tutor graph <slug> --html` + `--link <path>` auto-syncs live mastery state, focus glow, and level-up pulses on every session save (a level-up animates only within 10 minutes of the promotion, so reopening an old graph never replays it). Renders inline in Antigravity (`<agent-embed>`), and works standalone in any browser (`open state/<slug>-graph.html`, refreshing as it auto-syncs) alongside ASCII `./tutor map <slug>` in terminal agents like Claude Code and Codex CLI.
5. **Model-chosen `exact` vs. `open` mode**: Supports both verifiable STEM/CS (`exact`) and contested/interpretive domains (`open`) with level-gated skepticism, `--flaw` anti-orthodoxy tags, and `./tutor thesis` claim/crux tracking.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
