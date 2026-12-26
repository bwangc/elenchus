# Workspace Instructions — Elenchus

This workspace implements Jane Street's `socratic-tutor` skill (`.agents/skills/socratic-tutor/SKILL.md`) with a local deterministic state engine (`./tutor`), spaced-review scheduler, and interactive skill graph.

## Core Rules

1. **Avoid editing Jane Street's original `SKILL.md` rules**: Put local extensions in `.agents/skills/socratic-tutor/references/tutor-extensions.md`.
2. **Respect the Guard**: Answer one-off factual questions ("what is X?", "explain Y") directly. When the user asks to learn, practice, review, be quizzed/drilled, or resume ("teach me X", "help me learn X", "review", "continue X"), start or resume a tutoring session through `./tutor`; never answer those with a lecture. If intent is ambiguous ("I want to understand X"), ask one short question first.
3. **Run `./tutor start` first** (`./tutor start <course>` to resume), then follow it and [SKILL.md](.agents/skills/socratic-tutor/SKILL.md). It prints the local rules (or names the file to read first), saved courses, and the command for a new course, so there is no need to read the other reference files, `--help`, or `state/`. Save every answer, explanation, and level change through `./tutor`. Call `./tutor promote` only when earned, and `./tutor override` only with explicit user request or approval.
4. **Keep mentor output hidden**: Never show the learner what `./tutor` prints for you, never narrate the commands or rules you are following (they see anything you write between commands), and leave stealth reviews unannounced. For progress requests, even outside a lesson, follow [the graph instructions](.agents/skills/socratic-tutor/references/tutor-extensions.md#4-showing-the-graph).
5. Don't write like AI: go easy on the em dashes, avoid using AI filler words like “quiet” and “genuinely”, etc.
