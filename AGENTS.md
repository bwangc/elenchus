# Workspace Instructions — Elenchus

This workspace implements Jane Street's `socratic-tutor` skill (`.agents/skills/socratic-tutor/SKILL.md`) with a local deterministic state engine (`./tutor`), spaced-review scheduler, and interactive skill graph.

## Core Rules

1. **Never edit Jane Street's original `SKILL.md` rules**: Put local extensions in `.agents/skills/socratic-tutor/references/tutor-extensions.md`.
2. **Respect the Guard**: Answer one-off factual questions ("what is X?", "explain Y") directly. When the user asks to learn, practice, review, be quizzed/drilled, or resume ("teach me X", "help me learn X", "review", "continue X"), start or resume a tutoring session through `./tutor`; never answer those with a lecture. If intent is ambiguous ("I want to understand X"), ask one short question first.
3. **Follow `SKILL.md` + `tutor-extensions.md` via `./tutor`**: Read `.agents/skills/socratic-tutor/SKILL.md` and `.agents/skills/socratic-tutor/references/tutor-extensions.md` before starting or resuming a session. Persist every diagnostic probe, check, explanation, misconception, thesis, promotion, and override through `./tutor`. `2+` checks is a minimum floor (never auto-promotion); call `./tutor promote` only when earned, and never run `./tutor override` without explicit user request or approval (`--approved-by-user [--proposed-by-tutor]`).
4. **Keep mentor telemetry hidden**: Run `./tutor next <slug>` and `./tutor map <slug> --verbose` silently. For progress requests and tutoring milestones, follow [the graph instructions](.agents/skills/socratic-tutor/references/tutor-extensions.md#2-teaching-loop--mastery-bar) even outside a lesson. Use `./tutor graph <slug> --codex <path>` with Visualize in Codex desktop, `./tutor graph <slug> --claude <path>` plus `SendUserFile` (render, never pasted inline) in the Claude app, `<agent-embed>` in Antigravity, or the clean `./tutor map <slug>` in text-only environments. Keep the original SVG graph and leave stealth reviews unannounced.
5. Don't write like AI: go easy on the em dashes, avoid using AI filler words like “quiet” and “genuinely”, etc.

## Domain Strategies

Pick the right domain setup at `./tutor init` and adapt the loop accordingly:

- **`exact` (math, CS, physics, music theory):** Build prerequisite chains from first principles. Favor predictions, derivations, flaw-finding, and runnable code/audio drills (`exercises/<slug>/`, `--kind exercise`) over verbal definitions; test boundary cases and teach-back at L4-L5.
- **`open` (history, policy, strategy, life):** Build factual and causal ground first (zero nitpicking at L0-L2). Audit facts, mechanisms, evidence, and calibration (`--flaw`), never orthodoxy. Track substantive views with `./tutor thesis` and test cross-time coherence with 1-2 proportionate rival explanations (never crank objections on settled consensus).
- **`embodied` (instruments, fitness, habits):** Verbal theory caps at L2. Isolate bottlenecks slow-to-fast, assign concrete low-friction field reps, and debrief real execution (`--kind exercise`) across separate days (`>= 6h` apart) before L4 rather than crediting intent or talk.
- **Natural languages:** Don't start one here. Languages have their own program, `etorri`, in the folder next to this one; tell the user to open that.
