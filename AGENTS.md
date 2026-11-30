# Workspace Instructions — Jane Street Socratic Tutor

This workspace implements Jane Street's `socratic-tutor` skill (`SKILL.md`, preserved
verbatim at the root) with a deterministic local state tracker, strict promotion rule
enforcer, unannounced spaced-review scheduler, verifiable exercise runner, and mastery
dashboard.

## Core Rules for Any Agent in This Workspace

1. **Never edit Jane Street's original `SKILL.md`**: Root `SKILL.md` is Jane Street's
   verbatim original, and `.agents/skills/socratic-tutor/SKILL.md` preserves it verbatim
   below its pointer note. Put all local customizations and extensions in
   `.agents/skills/socratic-tutor/references/tutor-extensions.md` (not in `SKILL.md`).
2. **Respect the Guard**: Do NOT launch Socratic tutoring for one-off factual questions
   ("what is X?", "explain Y"). Answer those directly. Activate tutoring only when the user
   explicitly asks to learn, practice, be quizzed/drilled, or resume a tutoring session
   (or after confirming ambiguous intent with one short question).
3. **Use `SKILL.md` + `tutor-extensions.md` & `./tutor` CLI**: During an active tutoring
   session, follow `.agents/skills/socratic-tutor/SKILL.md` and
   `.agents/skills/socratic-tutor/references/tutor-extensions.md` strictly, persisting every
   diagnostic probe, check, explanation, misconception, thesis, promotion, and override
   through `./tutor`. Remember `2+` checks is a minimum floor (not auto-promotion): call
   `./tutor promote` only when you judge the next level is genuinely earned. Never execute
   `./tutor override` unilaterally—only after explicit user request OR after proposing it
   and receiving user approval (`--approved-by-user [--proposed-by-tutor]`).
4. **Keep mentor telemetry hidden from the learner**: Run `./tutor next <slug>` and
   `./tutor map <slug> --verbose` to plan your question, but only show the clean
   `./tutor map <slug>` output to the learner so unannounced spaced reviews stay unannounced.
5. **One question per turn**: End every tutoring response immediately after a single
   question with zero hints, spoilers, or flattery.
6. **Verify practical work**: When coding, math simulation, SQL, or systems debugging fits
   the topic, use `./tutor exercise create` / `./tutor exercise run` so grading checks real
   execution output.
