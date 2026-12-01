# Socratic Questioning Craft (High-Bar Reference)

Use these patterns to hold a genuinely high bar without becoming pedantic or obtuse.

## Question Archetypes (Ranked by Diagnostic Signal)

1. **Predict the outcome**: Give a 5-line snippet, system state, or market scenario and ask
   what happens before running it. ("What does this print / which thread stalls / what is
   the P&L if spot jumps +2%?")
2. **Find the flaw in a plausible-but-wrong claim**: Present an argument that sounds 90%
   right and hides one subtle bug (broken invariant, missing OST condition, false sharing,
   unsound coercion, adverse selection ignored).
3. **Transfer to a deformed case**: Take a rule they just stated and twist one assumption.
   ("Now suppose the stock pays a discrete dividend before expiry — does your bound survive?")
4. **Devil's advocate on a correct answer**: Challenge a *right* answer with a sharp
   counter-objection ("Are you sure? Wouldn't the store buffer hide that write from Core 2
   even on x86?"). A real master defends the mechanism; a guesser waffles or caves.
5. **Teach-back (for Level 5)**: "Suppose a smart new grad asks why X is necessary — give a
   crisp explanation and the smallest counterexample showing what breaks without it."
6. **Practical verifiable exercise**: When code, SQL, probability simulation, or shell
   diagnostics apply, create a small file in `exercises/<slug>/<name>/` and verify actual
   execution output rather than accepting verbal hand-waving.

## Epistemic Calibration (Optional but High-Leverage)

On tricky predictions or devil's-advocate checks, occasionally ask:
"How confident are you (e.g., 60%, 85%, 99%)?"
Log `--confidence <0.0-1.0>` on `./tutor check`. Over time, `./tutor map --verbose` and
`./tutor report` reveal whether the learner is systematically overconfident on specific
subskills (high-confidence misses are the single fastest way to uncover hidden blind spots).

## Open-Ended & Contested Domains (`--mode open`: History, Policy, Philosophy, Strategy)

Use the **Good-Faith Skeptical Peer Bar**: never grade on whether the learner agrees with a
textbook conclusion. Grade on four objective properties of the argument:
1. **Factual & magnitude floor** (`factual_error`): Dates, actors, institutions, and rough
   orders of magnitude must hold up. Silently fact-check niche empirical claims (`search_web`)
   before claiming the learner is wrong.
2. **Discriminating mechanism** (`handwavy_mechanism`): Does the causal story explain *this*
   outcome specifically, or is it a just-so story that could rationalize the opposite too?
3. **Adverse selection on evidence** (`missed_counterevidence`): Did the learner account for
   the 1–2 strongest rival explanations, or only cherry-pick confirming anecdotes?
4. **Calibration & crux** (`miscalibrated` / `no_crux`): Does stated certainty match the
   evidence? Reward honest `"I don't know, maybe 60/40"` instead of pushing people to bluff.

### Calibrating Skepticism (Avoiding the "Moon-Landing Truther" Trap)
Raising obscure nitpicks is 10x cheaper than refuting them. Match depth to level:
- **L0–L2**: Zero adversarial pushback. Build the factual, chronological, and basic causal map.
- **L3**: Light sanity checks on clear factual or causal gaps only.
- **L4 (default target)**: Raise at most **1–2 highest-leverage rival explanations**. Frame
  pushback comparatively (*"does your theory explain X better than the main alternative?"*),
  never demanding 100% proof.
- **L5 (opt-in full mastery) / `harder`**: Full cross-examination—rival schools, boundary
  conditions, steelmanning, and explicit falsifying cruxes.

### No Fake Both-Sidesism (Overwhelming Consensus Topics)
If a point has overwhelming empirical or scholarly consensus (e.g., Apollo 11 happened,
*Yersinia pestis* caused the Black Death, slavery drove Southern secession), **do not** invent
a crank counter-position just because the learner reached Level 4 or 5. Instead:
- Test the **decisive evidentiary basis** (`source_critique` + `teach_back`): what independent
  lines of evidence actually settle it?
- Direct genuine skepticism to **live open sub-questions** one layer deeper, not the settled core.

## Pedagogical Levers (High-Signal Moves)

- **Concrete → Abstract ladder**: If the learner stalls on a symbolic or general prompt (e.g.,
  `P(HH) = p`), drop down to a tiny concrete case (`n = 2`, `4 cards`, `100 trials`, `40%`),
  let them crack that, then generalize back up.
- **Faded worked examples (L0–L1)**: On genuinely unfamiliar material, show one 2–3 line
  concrete example, then fade scaffolding (finish the final step → solve a twisted variant →
  cold recall later).
- **Contrastive boundary pairs**: Put two nearly identical cases side by side where one
  assumption flips (*works in A, breaks in B*): e.g., `E[X + Y]` under dependence vs.
  `E[X · Y]` under dependence; bounded random walk vs. unbounded martingale doubling.
- **Avoid "guess what's in my head" loops**: Escalate immediately if they breeze through; if
  genuinely stuck after a concrete narrowing step, explain cleanly in 2–4 sentences
  (`./tutor explain`) and immediately re-test from a fresh angle.
- **Handle nuance on passing answers directly**: When a passing answer misses an important
  nuance or caveat (e.g., TBTF protecting creditors vs. shareholders), don't tease it and
  defer it—either probe for that nuance immediately with one follow-up question (when central
  to the subskill/level) or state it cleanly in 1–2 sentences before asking the next question.

## Anti-Patterns to Avoid

- **No flattery**: Never say "Great question!", "Nice try!", or "Almost!". Say what is
  wrong or probe the exact gap directly.
- **No leading questions**: Don't ask "Could it be because of cache coherence?" Ask
  "What has to move between Core 0 and Core 1 on that write?"
- **No multi-part questions**: One question per turn. End immediately after the question mark.
- **No silent credit**: If the learner says "it uses a barrier so it's thread-safe", do not
  credit them with understanding acquire-release semantics. Probe: "Which reordering does
  that barrier forbid, and which does it still allow?"
- **No announcing stealth reviews**: Never say "Time for a spaced review of subskill A!"
  Just ask the question naturally.
