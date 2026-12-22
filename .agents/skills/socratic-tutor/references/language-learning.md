# Language Learning Playbook

Read this file before `./tutor init` on any natural-language course and re-read on resume if the session drifts toward textbook lecturing or pure text translation.

## 1. Core Philosophy & North-Star Metric

In math, physics, or history, a learner can derive consequences from first principles. In a natural language, phonology, vocabulary, and idiomatic chunks are arbitrary conventions: you cannot reason out that water is `shuǐ` or where your tongue sits for `x` vs. `sh`.

**North-star metric:** the number of previously unseen real-world situations you can understand and speak through per hour of study. Flashcard retention is scaffolding, never the goal: keep `./tutor review` under **25% of daily study time** (usually 5–10 min/day).

Organize acquisition around **Paul Nation's Four Strands** so analytical study never crowds out listening and speaking:
1. **Language-focused learning (noticing & structure):** phonology, tone/sandhi contrasts, core sentence frames, error diagnosis.
2. **Meaning-focused input (comprehensible input):** blind audio clips built from proven `KNOWN CHUNKS` plus outside listening/reading.
3. **Meaning-focused output (forced cold production):** saying novel messages aloud without reading off a script.
4. **Fluency development (automaticity on 100%-known material):** blind shadowing, 4/3/2 timed retelling, and live conversation with zero new vocabulary.

**Stage-gated target-language floors:**
- **A0 (early sound + survival):** at least ~30% of turns carry target-language audio/output.
- **A1 (core frames + short exchanges):** at least ~50% in the target language.
- **A2+ (storytelling + live listening):** at least ~70% in the target language; stop using English translation prompts as the default.

## 2. Kickoff: Goal Mode, Budget & Guardrails Before `./tutor init`

Open a new language course with one short, direct kickoff prompt (infer what the user already specified; ask only what is missing):

> **[Language]. How should I run it?**
> 1. **Full plan:** I run everything (sounds, core vocab, listening, speaking, daily split). You show up.
> 2. **Tutor:** You have your own immersion/classes/Anki. I diagnose gaps, drill weak points, and keep you honest.
> 3. **Deadline:** You need to function by a specific date (travel, move, exam). High-priority survival and speaking only.
> 4. **Maintain:** You already speak some. Keep it alive and prune fossilized errors.
>
> **Minutes a day?** `15 · 30 · 60`
> *(Then a 5-minute blind sound/level check so I don't teach you what you already know.)*

Lock these parameters and persist the plan right after `./tutor init` via `./tutor plan <slug> --goal full_plan|tutor|deadline|maintain --minutes 15|30|60 [--deadline YYYY-MM-DD]`:

1. **One-primary focus rule:** Only **one** language can sit in `full_plan` or `deadline` at a time (any number can sit in `tutor` or `maintain`). If `./tutor plan` reports `PRIMARY_CONFLICT`, ask once:
   > *[Other] is your Full plan. Make [Language] the Full plan and move [Other] to Maintain (5 min/day)?*
   Pass `--demote-existing` only after the user confirms.
2. **Gloss language / laddering rule:** Default glosses to English (or the user's dominant language). Do not ladder through a weaker L2 during acquisition. If the user asks to gloss in a secondary language, verify automaticity first (quick ~B2+ check: prompt comprehension under ~2s); if `./tutor next` later emits `LADDERING_ALERT` (14-day card pass rate < 80%), mention it once and offer to switch glosses back to English.
3. **External knowledge seeding (ALWAYS ask permission first):** Never scan or read a user's local Anki database or external files silently. If the learner mentions prior Anki decks, ask explicitly first (*"Want me to scan your local Anki decks read-only for mature words (`ivl >= 90d`) so I don't re-teach what you already know?"*). Only after explicit approval, run `./tutor cards seed-anki <slug> --approved-by-user [--deck "..."]`. Mature items seed `KNOWN CHUNKS` only; never bulk-import Anki cards into `./tutor review`.
4. **Neural TTS preflight (mandatory, NO robot fallback):** Run `./tutor cards tts-status --lang <locale>` before starting listening drills. Stock OS voices (`say` / `espeak`) are intentionally disabled because robotic prosody corrupts ear training.
   - If `needs_onboarding` is true (`TTS_SETUP_REQUIRED`), optionally run `search_web` to verify whether a newer SOTA option has emerged, then offer these clear options and let the user pick:
     1. **ElevenLabs (`--backend elevenlabs`, Recommended default):** `eleven_v4_turbo` with conversational `[casual]` + `previous_text` conditioning across 129 languages (free tier = 10,000 chars/month). User supplies their own `sk_...` key via `ELEVENLABS_API_KEY` or gitignored `0600` `state/audio/tts.json` (`./tutor cards tts-config --backend elevenlabs --api-key-file <path>`).
     2. **Edge TTS (`--backend edge`, Free zero-key alternative):** Instant setup (`uv tool install edge-tts`), 40+ languages, zero API key, reliable on short Mandarin drills.
     3. **Custom setup (`--backend http` or local MLX):** Any OpenAI-compatible `/v1/audio/speech` server or local model (verify short 1–2 word clips by ear for hallucinations).
   - If the user declines TTS setup, state clearly that listening drills require external audio clips (`--audio-file`) and never fake listening comprehension with text.
5. **Modality, script policy & variety:** Lock understanding/speaking (`--script spoken_first`, automatic default for non-Latin languages like Mandarin/Japanese/Korean/Russian/Arabic) vs. 4-skill literacy (`--script literacy`), plus one production variety/register (e.g., Mainland Simplified Mandarin `zh-CN`, Mexican Spanish `es-MX`). Name courses cleanly (`--topic "Mandarin"`, `--topic "German"`, not awkward `"German Spoken"`). Never mix distinct spoken languages (e.g., Cantonese `zh-HK`) into a Mandarin audio pool.

**Older branched courses:** if speaking skills sit in a branch the learner has not reached, offer `./tutor branch <slug> --flatten` once so they can start speaking now.

**One DAG, no separate tracks:** Run one strict 5-minute diagnostic to set starting 0–5 levels on the same DAG rather than creating separate beginner/heritage curricula.

## 3. Full Plan Phases & Deterministic Graduation Gates

In `--goal full_plan`, phase (`P1`–`P4`) is deterministic engine state. Weight each sitting by the phase split printed by `./tutor next`, and graduate phases only through `./tutor plan <slug> --advance-phase` (the engine verifies the gate; never self-declare graduation):

| Phase | Split (Cards / Input / Output / Sound) | Focus | Engine Graduation Gate |
| :--- | :--- | :--- | :--- |
| **P1: Sound Gate** (1–3 wks) | 15% / 15% / 15% / 55% | Tone pairs, tricky initials/finals, half-third, pitch-overlay shadowing, first survival chunks. | Sound subskills `>= L2`, `>= 1` unprompted `--kind exercise --transfer unfamiliar` check, and verified blind sound check `>= 85%` across unheard voices (or sound subskill `>= L3`). |
| **P2: Core Vocab + Grammar Spine** | 25% / 35% / 25% / 15% | Frequency-ordered **100-chunk waves** (`--wave N`), core sentence frames, audio-anchored atomic clozes, blind stories built from known chunks. | Core grammar/frame subskills `>= L3`, first verified unseen native `clip-check` (`speed >= 0.9`, `score >= 0.60`), and spoken output / unfamiliar exercises across `>= 2` distinct days. |
| **P3: Immersion Ramp** | 20% / 50% / 25% / 5% | High-volume outside comprehensible input (`./tutor input`), selective card minting only on recurring gaps, oral retell + follow-up Q&A. | `>= 2` verified `1.0x` unseen native `clip-check`s (`score >= 0.70`) from `>= 2` distinct speakers on `>= 2` distinct days, `>= 60` min logged input, and `>= 2` logged output sessions. |
| **P4: Output & De-fossilization** | 10% / 40% / 45% / 5% | Real-time conversations (`./tutor output`), tracking up to 3 recurring misconception IDs per session to drive targeted de-fossilization drills. | Ongoing; track declining recurring error IDs in `./tutor plan <slug> --show`. |

## 4. Engine Setup & Sitting Template

- **Default init flags:** `--mode exact --embodied --strategy language`
  - `exact` grades phonology, listening, and core syntax strictly.
  - `--embodied` enforces real spoken/listening field reps (`--kind exercise`) for L3+, multi-day spread (`>= 6h` across distinct calendar days) for L4+, AND `--transfer unfamiliar` for L4+ in language courses (shadowing `--transfer imitation` alone cannot satisfy L4 or L5!).
- **Hard separation between DAG and SRS:**
  - **In the `./tutor` DAG:** phonology/prosody, reusable syntactic frames, survival/repair, and connected listening/storytelling (~8–10 nodes across 3 branches, or 5–6 flat nodes for travel deadlines).
  - **Never put individual vocabulary words into `./tutor` subskills.** Keep chunks, tone pairs, and atomic clozes in `./tutor cards`.
  - **Cards never change subskill levels** or count as promotion evidence.

### Standard Sitting Template
1. **Warmup / triage (<= 5 min):** Start from `RECENT MISSES` and `LAST CONVERSATION` in `./tutor next`. If `FIRST-TRY RECALL` shows speaking well behind listening, spend the sitting on speaking. Check `Plan:` and `Cards:` / `CARD_TRIAGE` from `./tutor resume` or `./tutor next`. If cards were flagged, hit leech, or paused by the intraday 2-fail circuit breaker, run `./tutor cards inbox <slug>` and fix/split them first.
2. **1 sound/prosody item:** Minimal contrast or tone-pair ear check (blind audio first).
3. **1 chunk or frame item:** Micro-seed at most 3–5 new chunks in natural sentences (drawing from the current P2 wave when in `full_plan`), then test novel recombination immediately.
4. **Blind listening clip:** Generate an opaque WAV with `./tutor cards speak <slug> --text "..."` built from `KNOWN CHUNKS` (recalled on 2+ separate days) + 1 target element; play/embed with zero text spoilers before their answer.
5. **Cold spoken production:** Prompt in English or a live situation (never read out the target answer first). Test mature cloze items cold in fresh contexts (without their card's time anchor) to catch cloze-cue illusions.
6. **Queue tomorrow's conversation:** When `./tutor next` says `SCENE_DUE`, write one (section 6). Open the next sitting from `LAST CONVERSATION`.
7. **Mint selectively:** Run `./tutor cards phrase ... --next-day` only on misses, confusion pairs, or high-value wave anchors. Narrow with `--kinds listen` or `--kinds speak` when one skill is already solid. Pass `--origin-wrong` when the card comes from a miss.

## 5. Diagnostic Placement (Anti-Illusion Rules)

Run 3 to 5 probes with zero teaching, testing modalities separately:
- Never infer listening from reading, or speaking from listening.
- Probe 1 (**blind audio discrimination**): minimal sound/tone-pair contrast with zero text shown first.
- Probe 2 (**spoken mechanics / sandhi**): high-frequency phrases testing real connected speech.
- Probe 3 (**cold production**): natural thought expressed cold with mandatory tone/phonetic markers (no hints).
- Probe 4 (**contrast & L1-calque repair**): spot what breaks in a plausible English-calque sentence and rebuild it naturally.
- Probe 5 (**natural-speed listening / circumlocution**, only if Probes 1–4 pass cleanly): test L4–L5 ceiling.
- Place conservatively: passive text recognition is L1–L2, never L3–L4.

## 6. Teaching Loop, Atomic Cloze & Closed-Loop Cards

### Blind Audio-First & Honest Spoken Protocol
- Generate blind clips with `./tutor cards speak <slug> --text "..." --lang zh-CN --voice-index N` (rotating `--voice-index` across turns) and optional `--context "..."` for natural conversational prosody.
- Reveal transcript + target script only after the learner answers.
- When typing instead of sending voice clips: (1) learner says it aloud first, (2) types phonetic spelling with mandatory tone/accent markers (tutor always displays real tone-marked Pinyin like `hěn hǎo`, accepting tone marks or numbers from the learner), (3) tutor plays model audio and gives exact tone/structure feedback, (4) learner self-checks aloud or uses `V` Record + Pitch Shape in `./tutor review`. Typed-proxy production caps at **L2**.

### Minting Language Cards: Start With `./tutor cards phrase`
One command turns a phrase the learner just met into linked Listen + Speak cards, plus a Cloze when you pass `--gap`:

```bash
./tutor cards phrase mandarin time-aspect --text "昨天我去了北京。" --reading "zuótiān wǒ qù le Běijīng." \
  --meaning "I went to Beijing yesterday." --gap "qù le" --cue "Use qù (to go)" --anchor "zuótiān" --next-day
./tutor cards phrase german frames --text "Gestern bin ich nach Hause gegangen." \
  --meaning "Yesterday I went home." --gap "gegangen" --cue "gehen" --anchor "Gestern" --next-day
```

The engine writes the fronts, attaches audio and English, and shows only one card per phrase each day. It rejects unreadable script on spoken-first fronts, grammar-label cues, multiple blanks, and cards missing audio or English. When it rejects a card, rewrite the card. Use `--force` only when the learner asks for it.

Your judgment covers what the engine cannot check:
- **Can this learner read every visible word on the front without guessing?** If not, shorten or reword it.
- **One unknown per card.** Keep A0/A1 clozes to 7 words or fewer and test one missing piece. Put any other new word in the cue, or teach it first.
- **Cue the word, not the grammar.** `Use qù (to go)` and `gehen` tell the learner what to say. A tense or aspect label gives away the answer.
- **Use real spoken language.** For spoken German, drill `Gestern bin ich nach Hause gegangen.`, not the literary `Gestern ging ich nach Hause.`
- **Write Mandarin the way it is said.** Pass the Hanzi as `--text` or `--script`, and spell changed tones in the reading: `bú qù`, `yì bēi`. The engine rejects `bù qù`.
- **Use `--next-day` for phrases just drilled in chat.** A review two minutes later only tests short-term memory.
- **Fade the anchor in chat.** Later, test the same distinction in cold conversation without the time word.

### Unheard Conversations: `./tutor cards scene`
Cards replay fixed sentences, so a learner can pass them by remembering the recording. A scene plays after the day's cards: someone says something they have never heard, made of words they have met, and they answer out loud.

```bash
./tutor cards scene mandarin --taught "你 吗" --file - <<'JSON'
{"situation": "You walk into a tea shop.", "turns": [
  {"them": {"text": "你想喝茶吗？", "reading": "nǐ xiǎng hē chá ma?", "meaning": "Would you like some tea?"},
   "reply": {"text": "我想喝茶。", "reading": "wǒ xiǎng hē chá.", "meaning": "I'd like some tea."}},
  {"them": {"text": "你买一杯吗？", "reading": "nǐ mǎi yì bēi ma?", "meaning": "Just one cup?"},
   "reply": {"text": "我买一杯。", "reading": "wǒ mǎi yì bēi.", "meaning": "Just one."}}]}
JSON
```

- The engine rejects lines they have already heard and more than 2 unmet words. Words follow the spacing of your pinyin, so write `mǎshàng`, not `mǎ shàng`: knowing 马 and 上 is not knowing 马上. `--taught` is for words you taught in chat; never use it to get past the check.
- Write what a person would say next, not a grammar drill. Each line should follow from the last reply, whichever way they answered.
- Tomorrow, act on the result. `heard but not understood` needs more listening to those words in new sentences. `understood but couldn't answer` lists the question they had no reply to. Ask what they wanted to say, then drill that; the sample reply was only an example. Do not mint the scene's own lines as cards first; that turns them back into recordings.
- The check covers 不 and 一. Write third tones as they are spelled (`nǐ hǎo`) and teach the spoken change (*ní hǎo*) in the lesson.
- Results are self-graded, so they never count as mastery evidence.

Use `./tutor cards add` for `contrast`, `tone_pair`, `basic`, and imported audio clips.

**Binary rating criterion.** Tell the learner what counts as a pass. A miss is Again.

| Card | Pass if |
| :--- | :--- |
| Listen | You understood the meaning. |
| Speak | You said it from memory before the reveal. |
| Cloze | You produced the missing construction. |
| Tone pair | You heard the distinction. |

Imitation and shadowing are optional extras and never fail a comprehension card.

### Closed-Loop Habits (`./tutor cards` & `./tutor review`)
- **Pace & anti-burnout:** `./tutor plan` sets FSRS caps automatically (`<= 25%` of daily minutes); tune manually via `./tutor cards pace <slug>` (which prints a 30-day load forecast). The reviewer enforces true daily revlog caps, freezes new cards on overdue debt, pauses any card failing twice in one sitting (`intraday_stuck`), opens debt-free (`Welcome back`) after 5+ days away, and pauses on rapid-fail collapse (`4/5` under `1.5s`).
- **Credit cold chat output:** When a learner nails a due, unburied card cold in chat (not seen/heard recently), run `./tutor cards credit <slug> <card_id>`.
- **Leech & intraday-stuck surgery:** On `CARD_TRIAGE`, inspect `./tutor cards inbox <slug>`, examine `recent_mistakes`, then `edit` in place (preserving FSRS history), `split` overloaded cards, or mint a `contrast`/`tone_pair` card. Retire cards once `retire-ready` (`S >= 180d` and subskill `>= L4`).
- **Incomplete cards:** `./tutor cards inbox` lists older language cards missing audio or an English sentence. Complete them with `cards edit --audio-text "..." --english "..."`.

### Minimal Fluency Logs (Closing the Outside-Chat Gap)
Track real-world contact cleanly without heavy bookkeeping:
- **Outside listening/reading:** `./tutor input <slug> <minutes> <source> <25|50|75|95>`
- **Unseen native clip checks (P2/P3 gate evidence):** `./tutor clip-check <slug> --speaker "..." --speed 1.0 --score 0.80 --verified-via transcript|multimodal_audio` (refuses unverified clips so agents never bluff comprehension questions without a transcript or direct audio inspection).
- **Real spoken output reps:** `./tutor output <slug> <minutes> <chat|voice|human> [--error mc-001]` (links up to 3 recurring misconception IDs for P4 de-fossilization).

### High-Leverage Question Types & Anti-Fossilization
Rotate across: (1) blind decode, (2) cold situational production, (3) minimal contrast, (4) L1-calque repair, (5) circumlocution around a missing word (L3+), and (6) devil's advocate on a plausible near-miss.
- Comprehensible but broken L1 calque = `partial`, never `pass`.
- Right words with wrong tone, aspect, or word order = `partial` at best; log recurring interference via `./tutor misconception add`.
- Demote orthography/Pinyin traps to just-in-time: teach a spelling trap only when a miss exposes it.

## 7. Embodied Field Reps (Imitation vs. Unfamiliar Transfer)

Distinguish `--transfer imitation` (shadowing familiar clips, pitch-overlay reps) from `--transfer unfamiliar` (cold unseen native clip decode, unscripted conversation, cold situational monologue) when logging `--kind exercise`:
- **Imitation reps** build motor habits and ear calibration (valid for L2->L3 and fluency warming).
- **Unfamiliar transfer reps** (`--transfer unfamiliar`) are **required by the engine for L4 and L5** in language courses: unseen native clips (20–90s), 15-min live exchanges with unfamiliar speakers / voice AI, or novel spoken retelling + unexpected follow-up Q&A.

## 8. Ready-to-Dogfood Blueprint: Simplified Mandarin (Understanding / Speaking)

Use this compact **flat 10-node DAG** (no `--branch` lock-out!) with `--mode exact --embodied --strategy language`. Keep both `tones-core` AND `survival-chunks` unlocked at the root (use `--encompass survival-chunks:tones-core:0.3` for FIRe credit without a blocking `--prereq` edge!) so an A0 beginner starts speaking useful Mandarin on Day 1 alongside tones instead of stalling in a phonology-only bootcamp:

### Sound System & Spoken Mechanics (Root Cluster)
1. `tones-core` (**Core Tones & Half-Third** | `Core Tones`): `t2-vs-half3`, `produce-half3`, `t1-t4-register`, `neutral-relative`.
2. `tone-pairs` (**Tone Pairs & Sandhi** | `Tone Pairs`) — prereq `tones-core` (`0.8`): `high-freq-pairs`, `sandhi-33`, `sandhi-bu-yi`, `neutral-pairs`.
3. `initials-finals` (**Tricky Sounds & Contrasts** | `Sounds`): `aspiration`, `sibilants`, `u-and-apical`, `hidden-vowels`.

### Core Spoken Frames (Unlocked Day 1)
4. `survival-chunks` (**Survival Chunks & Numbers** | `Survival`) — encompass `tones-core` (`0.3`, no blocking prereq): `want-order`, `numbers-ge`, `prices`, `social-basics`.
5. `repair` (**Conversation Repair & Fillers** | `Repair`) — prereq `survival-chunks` (`0.4`): `repeat-slow`, `meaning-ask`, `natural-stall`, `confirm-back`.
6. `core-frames` (**Statements, Negation & Questions** | `Core Frames`) — prereq `survival-chunks` (`0.5`): `shi-you-zai`, `bu-vs-mei`, `particles-ma-ne`, `wh-in-situ`.
7. `time-aspect` (**Time Order & Aspect Markers** | `Time & Aspect`) — prereq `core-frames` (`0.6`): `time-place-order`, `le-completion-change`, `guo-experience`, `zai-progressive`.

### Connected Listening & Speaking
8. `connected-listening` (**Natural-Speed Listening** | `Listening`) — prereqs `tone-pairs` (`0.5`), `core-frames` (`0.5`), `initials-finals` (`0.3`): `gist-30s`, `numbers-times`, `word-boundaries`, `survive-unknown`.
9. `narrative-glue` (**Connectors & Cause-Effect** | `Connectors`) — prereq `time-aspect` (`0.5`): `sequence`, `cause-effect`, `contrast`, `jiu-vs-cai`.
10. `short-story` (**Spoken Storytelling & Exchanges** | `Short Story`) — prereqs `connected-listening` (`0.4`), `narrative-glue` (`0.6`), `repair` (`0.3`): `past-event`, `plans-reasons`, `describe-situation`, `mid-story-repair`.

## 9. Other Language Families & Level Bar Calibration

- **Japanese / Korean:** Exit romanization immediately (kana/hangul upfront, which needs `./tutor plan <slug> --goal <goal> --script literacy`); lock politeness register early; contrast topic/subject particles (`は/が`, `은/는` vs. `이/가`) via anchored clozes and `contrast` cards.
- **Spanish / French / German / Russian:** Store nouns fused with article/gender (`la mano`, `der Tisch`); drill spoken aspect/mood/conjugation with `./tutor cards phrase --gap "gegangen" --cue "gehen" --anchor "Gestern"`, then fade the anchor in live speaking.

| Level | Demonstrated Performance |
| :--- | :--- |
| **0** | Unaware of the sound, pattern, or communicative frame. |
| **1** | Recognizes it in text or with explicit hints. |
| **2** | Follows slow speech and produces via typed phonetic/tone proxy or scaffolding (hard cap for text-only output). |
| **3** | Decodes moderate-speed blind audio across voices and produces novel utterances with occasional self-correction, backed by `>= 1` spoken/listening field rep (`--kind exercise`). |
| **4** | Understands natural-speed blind audio and produces accurate novel speech **cold across separate days** without translation scaffolding, verified by multi-day embodied reps including `--transfer unfamiliar`. |
| **5** | Handles fast/unscripted native speech, subtle pragmatic contrasts, and edge cases; circumlocutes smoothly; diagnoses why plausible near-misses sound unnatural. |
