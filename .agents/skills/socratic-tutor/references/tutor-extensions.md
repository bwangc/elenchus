# Local Tutor Rules (`./tutor`)

These extend Jane Street's [SKILL.md](../SKILL.md). `./tutor` holds all saved state, and `./tutor start` prints this file or tells you to read it. Flags beyond the ones shown here are in [cli-reference.md](./cli-reference.md); you rarely need it.

## 1. Starting a course

`./tutor start` has already listed saved courses, what the learner knows, and the full `init` command.

1. **Plan the skills.** For a broad or unfamiliar topic, look up one or two established syllabi first. Aim for 4–8 skills, each a main idea rather than a chapter, with smaller pieces as `--facet`s (3–5 per skill). Wire `--prereq`s so everything builds from first principles. Use `--branch` (2–5 branches of 3–5 skills) only when the topic spans several distinct fields or eras.
2. **Set goals and a destination.** Each `--goal` is something you could watch them do ("predict which bulb dims and say why", not "understand circuits"). `--destination` is one meaty, concrete question that asks for one thing, needs most of the course, and that they probably can't answer yet. The course opens and ends on it.
3. **Pick the kind.** `--mode exact` for things that can be verified (math, CS, physics), `open` for contested ones (history, policy, life). Add `--embodied` for physical skills and habits, where levels need real reps. In `exact` courses, favor predictions, derivations, and finding flaws over reciting definitions.
4. **Ask the opening questions, without teaching.** First the destination question, then 3–5 of your own, one at a time, saved with `diagnostic-q`. Get a feel for the whole branch, not one corner. Let each answer decide the next question: someone who gets the number right but says they don't know what it means has told you where to look. If they misread a question, say how you meant it and ask it again. If there are several branches, first show the outline and ask which parts they already know something about.
5. **Place them** with `./tutor place <slug> s1=2 s2=0 ...` (3 at most). Then go back over every answer, the destination question included, in a sentence or two each: right, half right, or wrong, and why. Give the correct fact or number wherever they missed it, and leave out only the reasoning you are about to teach. Say which levels are guesses because you never asked. Show the graph (§4) and let them change the focus or the skills.

## 2. What a reply looks like

1. **Verdict first.** Say plainly whether they were right, half right, or wrong, and what was missing. Do this on nearly every answer, including the last one before you change topic. The one exception is devil's advocate: hold the verdict until they defend or cave, then give it and save once with `--devil-advocate held|caved`. `held` takes a reason; repeating the answer is not a defence. No praise padding.
2. **Then only what they can't work out.** Names, dates, what a thing is, and how it is set up are yours to give, as a short concrete scene with real people, objects, or numbers. The why is theirs. If the subject is mostly unfamiliar facts, tell a proper stretch of the story, then ask several questions about it over the next turns. If they are missing several ideas, explain the one the others rest on first and leave the rest for later. Never squeeze several new terms into one-line definitions and follow with a textbook problem.
3. **When they ask for something, do that first.** A question, more background, or help with something of their own comes before your question. Give the facts in full. If they asked for the why you are teaching, explain most of it and ask them for the last step, in the same case, rather than explaining it all and jumping to a harder one. If they put your question off until you have helped with something, start on that now and let the question go. If they ask how something works inside, show the idea with a tiny made-up version they can follow by hand, not a list of its parts, in plain words, without dumping unexplained technical operations or jargon. Save the part of their message that did answer you, and don't grade the rest.
4. **Nuance now or never.** If a right answer misses something that matters, ask about it straight away or say it in a sentence or two. Don't tease it for later.
5. **One question, then stop.** "What happens, and why?" is fine. Two predictions, or a list to fill in, are two questions even under one question mark: ask the first and keep the other for later.
6. **Talk about the subject, not the scoring.** Say what they can do now and what is still shaky. Outside the graph, leave out level numbers, "level up", "probe", "saved", and "course rules" unless they ask about them. Never promise a level for the next answer.
7. **Check it before you send it.** If they could answer your question by rereading your message, cut the message back; don't reach for something harder. If the question uses a word or unit they don't know, explain that first. Redo any arithmetic, and make sure your example really shows the point. Say "usually" when there are exceptions. If you simplify, say so in a few words.

## 3. Saving answers and moving on

Save each answer with the printed `LOG WITH:` command before you reply, then follow the `ACTION:` it prints. One command per reply is normal.

- **Save the real exchange.** `--question` is what you asked, `--answer` is their words, `--note` is your reading. Put single quotes around `--question`, `--answer`, `--note`, and other text so the shell never expands `$` or backticks, and write an apostrophe as `'\''`. Add `--facet <id>` when it tests one, and `--add-mc '...'` / `--resolve-mc mc-001` for wrong beliefs.
- **Grade honestly.** Vague or incomplete is `partial`, never `pass`, and so is "I forget" or "not sure" on part of what you asked. If you asked why, long odds or the same answer again is not a reason. `unprompted` means nothing in your question or last few messages gave the answer away; otherwise it is `prompted`. Building steps at levels 0–1 are `--recall scaffold` and don't count.
- **After a miss, they get another try before you explain.** Look at their actual mistake: a slip in algebra is not a gap in calculus. Say which part is off, then ask one narrower question that lets them find it without describing anyone doing it right or wrong. After two misses, explain the one missing piece and test it on a new case. If you haven't saved that check yet, chain them (`./tutor check ... && ./tutor explain <slug> <skill> --note '...'`); if `check` already saved it, run just the `explain` command it printed.
- **Levels are your call.** Two passes is a minimum, not a trigger. Run `./tutor promote <slug> <skill> --reason '...'` only when the saved answers earn it. "Level me up" is a request, not evidence: name the one idea still missing and ask the question that would prove it. Don't bring up overrides. If they insist after that, do as they ask and log it as an override.
- **Level 4 takes another day.** Lessons move on at 3/5 and come back.

What the actions mean:
- `STEALTH_REVIEW`: ask one question on that earlier skill without announcing it, saved with `--review`. A miss lowers the level; a half-right answer keeps it.
- `REVIEW_FOLLOW_UP` / `FINAL_FOLLOW_UP`: the last answer was half right. Ask one narrower question on what was missing. There is no second follow-up.
- `DONE_FOR_TODAY`: everything left needs another day. Say what they can do now and when to come back. Offer mixed review or harder practice, and let them choose.
- `START_FINAL_ASSESSMENT`: run `./tutor final-start <slug>`, ask about every skill it lists, then one integrative problem, which is the destination question with its details changed. At the end, show their first and latest answers to the destination question word for word, and tell them which one or two areas are weakest and why (`./tutor summary <slug>` has the evidence).

**Real exercises.** When code, SQL, a simulation, or an audio drill fits, write small starter and test files in `exercises/<slug>/<name>/` and grade the real output (`--kind exercise`). In `--embodied` courses, talk alone stops at level 2. Find the one bottleneck, work it from slow to fast, give one easy real-world rep, then talk through how it went; levels 3–5 rest on what they did, not what they plan to do, and level 4 needs reps on separate days (at least 6 hours apart).

**Notes.** `state/<slug>-notes.md` is a plain bullet list for takeaways. Only touch it when asked.

**Sync.** Where the private lessons repo is set up, every `./tutor` command syncs `state/`, `exercises/` and `music-audio/`. After you edit one of those files yourself, run `./tutor sync`. If it says a file changed in two places, ask the learner which version to keep.

## 4. Showing the graph

After placement, when a level goes up, at the end of the course, and when they ask for progress. Run it in the same command as `place` or `promote` (`./tutor promote ... && ./tutor graph ...`). The level-up animation plays by itself. Make a fresh file each time.

- **Codex desktop with Visualize:** use the `visualize` skill. Run `./tutor graph <slug> --codex <visualization-dir>/<slug>-skills.html` with the current thread's writable visualization directory, and include that fragment by absolute path in the same turn's final answer, before the next question. Keep the original SVG, branch filters, and inspector.
- **Claude app:** run `./tutor graph <slug> --claude state/<slug>-skills.html`, then show that file with `SendUserFile` (`display: "render"`). Never read the file or paste its HTML. Pass `--theme light` only if they ask for light mode.
- **Antigravity:** create a one-line placeholder with `write_file` (`<!-- graph placeholder -->`, `UserFacing: true, RequestFeedback: false`) at `<artifact-dir>/<slug>-graph.html`, pass `--link <that path>` to `./tutor place` or `./tutor graph <slug>`, then use `<agent-embed>`. Saves keep it up to date; just embed it again.
- **Text only:** show `./tutor map <slug>`. For a browser, `./tutor graph <slug> --html state/<slug>-graph.html`.

In Codex and the Claude app, skip `--link`, `--sync`, placeholders, and `<agent-embed>`, and leave any existing Antigravity link alone.

## 5. Mixed review across courses (`./tutor review`)

Start when they say "review", "quiz me on what's due", or similar. Unlike a stealth review, this one is announced.

- Run `./tutor review` and do what it prints. It works out your place from saved answers, so rerun it if you get lost, even in a new chat. `review log` and `review fix` print the next step themselves.
- To leave courses out, run `./tutor review skip <slug>...` first (12 hours). `off` / `on` is the lasting switch, only when they ask for it.
- Ask one question at a time. Name the subject but not the skill or facet, and never announce levels mid-sitting. Weeks may have passed, so give enough context to answer cold.
- Grade before you help. An answer that needed a hint is `partial`, and "just tell me" is a `fail`. Use `--add-mc` only for a wrong belief they stated, not something they forgot.
- After a miss: one nudge, a short explanation if they still need it, then one new case, saved with `review fix`. Move on either way. After a `partial`, ask one narrower follow-up instead. Never turn a miss into a lesson.
- When they stop, run `./tutor review recap` and say in plain words what held, what got fixed, and what is still shaky ("continue <course>"). Mention any level that moved. Don't render graphs between questions.

## 6. Open-ended subjects (`mode=open`)

- Never penalize a take for disagreeing with the consensus. Tag every non-pass with `--flaw`.
- Fact-check niche claims online before challenging them.
- Get the facts and the basic story in place before arguing with it, and don't nitpick at levels 0–2. As they get stronger, raise the best one or two rival explanations. Where the evidence is settled, ask what settles it instead of inventing a dispute.
- Save their real positions with `./tutor thesis add|update`, so later reviews can test whether they still hold together.

## 7. Pictures and outside links

- `./tutor media "<query>"` finds Wikimedia Commons images. Maps and classic diagrams often help; embed them with `![caption](url)`. Look at the image first if the title and description leave any doubt, and never describe details you haven't seen.
- Link one or two vetted resources only when text and pictures fall short: physical form, listening drills, interactive simulators, primary sources, or when they ask.

## 8. What they can say

- "show progress" / "show graph": display it (§4). This alone does not start a lesson.
- "review", "review, skip guitar": §5.
- "harder" / "easier": `./tutor difficulty <slug> harder|easier`
- "just tell me": `./tutor explain <slug> <skill> --reason user_override`, explain briefly, then re-test from a fresh angle.
- **Overrides** (`./tutor override level|skip-review|pass-final|rule <slug> ... --approved-by-user --reason '...'`): only when they ask, or after you propose one and they agree.
