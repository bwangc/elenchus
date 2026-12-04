# Jane Street Socratic Tutor — Local Mastery Workspace

A rigorous, state-backed implementation of Jane Street's [`SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) with a zero-dependency Python engine (`./tutor`) that enforces mastery floors, spaced reviews, knowledge graphs, and cross-session memory programmatically.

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
- `"Teach me the OCaml type system to full mastery"`
- `"Teach me how electricity works"`
- `"Tutor me on the Israeli-Palestinian conflict"`
- `"Teach me physics & power (Smil + Caro)"`

Commands during a session:
- `"show progress"` / `"show graph"` — render the auto-synced interactive skill graph
- `"harder"` / `"easier"` — adjust difficulty
- `"just tell me"` — explain the current question directly, then re-test from a fresh angle
- `"save state"` / `"resume from: ..."` — portable cross-session snapshot

### 2. Inspect from the Terminal

```bash
./tutor list                              # Active & completed sessions
./tutor profile                           # Cross-session learner memory digest
./tutor map <slug>                        # ASCII skill map
./tutor graph <slug>                      # Mentor knowledge graph & frontier
./tutor summary <slug>                    # Weakest areas, misconceptions & calibration
./tutor history <slug>                    # Audit log of checks & level changes
./tutor media "<query>"                   # Verified Wikimedia Commons image URLs
```

## Key Engine Invariants

1. **Strict anti-inflation floor + deliberate promotion**: Leveling up requires `>= 2` independent passing checks since the last level change (`>= 1` unprompted for L1–L3; `>= 2` unprompted first-try for L4–L5), no caving under devil's advocate, and a separate `./tutor promote --reason "..."` call guided by internal `facets`.
2. **Anti-parroting & scaffolding guards**: Immediate checks after `./tutor explain` auto-downgrade to `post_explanation`; retries after nudges auto-downgrade to `prompted`; L0–L1 discovery steps (`--recall scaffold`) never inflate the mastery floor.
3. **Prerequisite DAG, FIRe & Knockout Reviews**: Cycle-checked prerequisite DAG with FIRe implicit review credit, upward failure penalties, learning-speed interval scaling, knockout review selection, minimax diagnostic probing, and `3/5` downstream layering unlocks.
4. **Interactive Auto-Syncing Skill Graph**: `./tutor graph <slug> --html` + `--link <path>` auto-syncs live mastery state, focus glow, and level-up pulses on every session save. Renders inline in Antigravity (`<agent-embed>`), and works standalone in any browser (`open state/<slug>-graph.html`, refreshing as it auto-syncs) alongside ASCII `./tutor map <slug>` in terminal agents like Claude Code and Codex CLI.
5. **Model-chosen `exact` vs. `open` mode**: Supports both verifiable STEM/CS (`exact`) and contested/interpretive domains (`open`) with level-gated skepticism, `--flaw` anti-orthodoxy tags, and `./tutor thesis` claim/crux tracking.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
