# Jane Street Socratic Tutor — Local Mastery Workspace

A rigorous, state-backed implementation of Jane Street's [`SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) designed
for deep technical and quantitative mastery.

Bare-prompt Socratic tutoring breaks down over long sessions: models inflate grades, forget
which claims were parroted right after an explanation, skip spaced reviews, and lose track
of recurring misconceptions. This workspace fixes all of those with a zero-dependency local
state engine (`./tutor`) that enforces `SKILL.md`'s exact rules programmatically.

## What's Inside

| Path | Purpose |
| :--- | :--- |
| [`.agents/skills/socratic-tutor/SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) | Verbatim Jane Street Socratic Tutor skill wired to `./tutor` extensions |
| [`AGENTS.md`](./AGENTS.md) | Cross-agent workspace rules (Antigravity, Claude Code, Codex, etc.) |
| [`tutor`](./tutor) + [`tutor_engine/`](./tutor_engine/) | Pure Python 3 CLI, rule engine, Math Academy knowledge graph (FIRe/compression), ASCII renderer, exercise harness & HTML dashboard |
| `state/` | Atomic per-topic JSON state, JSONL audit logs, and generated HTML mastery dashboards |
| `exercises/` | Practical, runnable exercises graded against real execution output |
| [`tests/`](./tests/) | Automated test suite verifying every `SKILL.md` rule and invariant |

## Quickstart

### 1. Learn with an AI Agent (Recommended)
Open this folder in Antigravity (or Claude Code / Codex) and say:
- `"Teach me the OCaml type system to full mastery"` (target `5/5`)
- `"Tutor me on lock-free concurrency and memory ordering"`
- `"Drill me on options pricing and market microstructure"`
- `"Teach me how electricity works"` (dynamically researches syllabi and builds an atomic prerequisite DAG)

Anytime during a session, use the `SKILL.md` commands:
- `"show progress"` — exact `█`/`░` ASCII skill map
- `"harder"` / `"easier"` — adjust question difficulty
- `"just tell me"` — override Socratic mode for the current question only
- `"save state"` / `"resume from: ..."` — portable cross-session snapshot
- `"dashboard"` — generate a self-contained HTML mastery & calibration report

### 2. Inspect or Drive from the Terminal

```bash
./tutor list                                          # See active & completed sessions
./tutor map <slug>                                    # View exact SKILL.md ASCII skill map
./tutor graph <slug>                                  # View mentor knowledge graph & frontier
./tutor summary <slug>                                # Weakest areas, misconceptions & calibration
./tutor report <slug>                                 # Generate state/<slug>-dashboard.html
./tutor history <slug>                                # Audit log of checks & level changes
```

## Rules Enforced Programmatically by `./tutor`

1. **Strict anti-inflation floor + facet-guided judgment (no rubber-stamping)**: Raising a
   subskill requires `>= 2` independent passing checks since the last level change (`>= 1`
   unprompted for L1–L3; `>= 2` unprompted first-try passes for L4–L5), no caving under
   devil's advocate, and an explicit, separate `./tutor promote --reason "..."` call. Both
   immediate post-explanation answers and immediate retries after a `partial`/`fail` nudge are
   auto-downgraded so they never count as `unprompted`. Subskills can carry internal `facets`
   (breadth checklists) surfaced in `./tutor next` and `PROMOTION ELIGIBLE` so the tutor judges
   breadth honestly without cluttering the learner's ASCII skill map.
2. **Anti-parroting guard**: After `./tutor explain` (whether from `"just tell me"` or after
   2–3 failed attempts), an immediate follow-up check within 2 turns is automatically
   downgraded to `post_explanation` so parroting an explanation never earns unprompted credit.
3. **Math Academy Knowledge Graph, FIRe & Knockout Compression**: Models prerequisites as a
   cycle-checked DAG with optional FIRe `encompasses` weights (`0.0–1.0`). Unprompted passes
   trickle early-discounted implicit review credit downward to refresh ancestor timers; fails
   propagate upward penalties; `due_reviews()` scales intervals by per-topic learning speed and
   picks knockout reviews covering the most overdue ancestors; diagnostics use minimax DAG splits
   with `+/-` prereq-postreq conflict detection; and hitting `3/5` unlocks downstream layering.
4. **L0–L1 Foundational Build (`--recall scaffold`) & Periodic Discipline Pulse**: Separates
   discovery stepping stones (`--recall scaffold`, excluded from mastery floors and devil's
   advocate) at `L0–L1` from cold testing at `L2+`, and injects a 6-line anti-drift Socratic
   pulse every 3 turns.
5. **Misconception ledger & epistemic calibration**: Logs detected misconceptions until
   verified resolved, tracks devil's advocate resistance (`held` vs `caved`), and computes
   Brier score & high-confidence miss rates when confidence estimates are recorded.
6. **Final mixed assessment gate**: Course completion requires all active subskills at target
   level (`4/5` or `5/5`), a passing final question on every subskill, and a passing
   integrative problem. Any final failure drops that subskill and sends you back to the loop.
7. **Practical exercise verification**: `./tutor exercise create` & `./tutor exercise run`
   let you write real Python/OCaml/C/SQL/shell code (or `essay`/`debrief` drafts) and verify
   actual output.
8. **Model-chosen `exact` vs. `open` mode**: On `./tutor init`, the tutor explicitly chooses
   `--mode exact` (formally/empirically verifiable domains) or `--mode open` (interpretive or
   contested domains like history, policy, or strategy; switchable anytime via `./tutor mode`).
   In `open` mode, skepticism scales with level (none at L0–2, light at L3, 1–2 highest-leverage
   counter-arguments at L4, deep cross-examination only at L5/`harder`), anti-orthodoxy requires
   concrete `--flaw` tags instead of penalizing heterodox takes, and `./tutor thesis` tracks
   your claims & cruxes across spaced reviews.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
