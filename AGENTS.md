# Workspace Instructions — Elenchus

This workspace implements Jane Street's `socratic-tutor` skill (`.agents/skills/socratic-tutor/SKILL.md`) with a local deterministic state engine (`./tutor`), spaced-review scheduler, and interactive skill graph.

## Core Rules

1. **Never edit Jane Street's original `SKILL.md` rules**: Put local extensions in `.agents/skills/socratic-tutor/references/tutor-extensions.md`.
2. **Respect the Guard**: Answer one-off factual questions ("what is X?", "explain Y") directly. Activate tutoring only when the user explicitly asks to learn, practice, be quizzed/drilled, or resume a session (or after confirming ambiguous intent with one short question).
3. **Follow `SKILL.md` + `tutor-extensions.md` via `./tutor`**: Persist every diagnostic probe, check, explanation, misconception, thesis, promotion, and override through `./tutor`. `2+` checks is a minimum floor (never auto-promotion); call `./tutor promote` only when genuinely earned, and never run `./tutor override` without explicit user request or approval (`--approved-by-user [--proposed-by-tutor]`).
4. **Keep mentor telemetry hidden**: Run `./tutor next <slug>` and `./tutor map <slug> --verbose` silently. For progress requests and tutoring milestones, follow [the graph instructions](.agents/skills/socratic-tutor/references/tutor-extensions.md#2-teaching-loop--mastery-bar) even outside a lesson. Use `./tutor graph <slug> --codex <path>` with Visualize in Codex desktop, `./tutor graph <slug> --claude <path>` plus `SendUserFile` (render, never pasted inline) in the Claude app, `<agent-embed>` in Antigravity, or the clean `./tutor map <slug>` in text-only environments. Keep the original SVG graph and leave stealth reviews unannounced.
5. Don't write like AI: go easy on the em dashes, avoid using AI filler words like “quiet” and “genuinely”, etc.
