# Jane Street Socratic Tutor — Local Mastery Workspace

A rigorous, state-backed implementation of Jane Street's [`SKILL.md`](./SKILL.md) designed
for deep technical and quantitative mastery.

Bare-prompt Socratic tutoring breaks down over long sessions: models inflate grades, forget
which claims were parroted right after an explanation, skip spaced reviews, and lose track
of recurring misconceptions. This workspace fixes all of those with a zero-dependency local
state engine (`./tutor`) that enforces `SKILL.md`'s exact rules programmatically.

## What's Inside

| Path | Purpose |
| :--- | :--- |
| [`SKILL.md`](./SKILL.md) | Verbatim original Jane Street Socratic Tutor skill |
| [`.agents/skills/socratic-tutor/SKILL.md`](./.agents/skills/socratic-tutor/SKILL.md) | Workspace-wired Antigravity skill integrating `./tutor` |
| [`AGENTS.md`](./AGENTS.md) | Cross-agent workspace rules (Antigravity, Claude Code, Codex, etc.) |
| [`tutor`](./tutor) + [`tutor_engine/`](./tutor_engine/) | Pure Python 3 CLI, rule engine, ASCII renderer, exercise harness & HTML dashboard |
| [`curricula/`](./curricula/) | Curated 2-branch starter topic trees with prerequisite DAGs & facets (OCaml, CPU/lock-free, Linux networking, probability/EV, options/microstructure, Fall of the Roman Republic) |
| `state/` | Atomic per-topic JSON state, JSONL audit logs, and generated HTML mastery dashboards |
| `exercises/` | Practical, runnable exercises graded against real execution output |
| [`tests/`](./tests/) | Automated test suite verifying every `SKILL.md` rule and invariant |

## Quickstart

### 1. Learn with an AI Agent (Recommended)
Open this folder in Antigravity (or Claude Code / Codex) and say:
- `"Teach me the OCaml type system to full mastery"` (loads `curricula/ocaml-type-system.json` with target `5/5`)
- `"Tutor me on lock-free concurrency and memory ordering"`
- `"Drill me on options pricing and market microstructure"`
- `"Teach me Raft consensus"` (dynamically decomposes any custom topic into 4–10 subskills)

Anytime during a session, use the `SKILL.md` commands:
- `"show progress"` — exact `█`/`░` ASCII skill map
- `"harder"` / `"easier"` — adjust question difficulty
- `"just tell me"` — override Socratic mode for the current question only
- `"save state"` / `"resume from: ..."` — portable cross-session snapshot
- `"dashboard"` — generate a self-contained HTML mastery & calibration report

### 2. Inspect or Drive from the Terminal

```bash
./tutor curricula                                     # Browse starter blueprints
./tutor list                                          # See active & completed sessions
./tutor map <slug> --legend                           # View exact SKILL.md ASCII skill map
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
3. **Unannounced spaced review**: Tracks both turn-based and calendar-day intervals. Overdue
   subskills are surfaced only in `./tutor next` (never leaked on the user-facing map). A
   failed or partial review automatically drops the subskill by 1 level and pulls focus back.
4. **Misconception ledger & epistemic calibration**: Logs detected misconceptions until
   verified resolved, tracks devil's advocate resistance (`held` vs `caved`), and computes
   Brier score & high-confidence miss rates when confidence estimates are recorded.
5. **Final mixed assessment gate**: Course completion requires all active subskills at target
   level (`4/5` or `5/5`), a passing final question on every subskill, and a passing
   integrative problem. Any final failure drops that subskill and sends you back to the loop.
6. **Practical exercise verification**: `./tutor exercise create` & `./tutor exercise run`
   let you write real Python/OCaml/C/SQL/shell code (or `essay`/`debrief` drafts) and verify
   actual output.
7. **Model-chosen `exact` vs. `open` mode**: On `./tutor init` for custom topics, the tutor
   explicitly chooses `--mode exact` (formally/empirically verifiable domains) or `--mode open`
   (interpretive/contested domains like history, policy, or strategy; switchable anytime via
   `./tutor mode`). In `open` mode, skepticism scales with level (none at L0–2, light at L3,
   1–2 highest-leverage counter-arguments at L4, deep cross-examination only at L5/`harder`),
   anti-orthodoxy requires concrete `--flaw` tags instead of penalizing heterodox takes, and
   `./tutor thesis` tracks your claims & cruxes across spaced reviews.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
