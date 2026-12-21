# Language Learning Playbook

Read this file before `./tutor init` on any natural-language course and re-read on resume if the session drifts toward textbook lecturing or pure text translation.

## 1. Core Philosophy: Why Languages Differ from Standard Socratic Domains

In math, physics, or history, a learner can derive consequences from first principles. In a natural language, phonology, vocabulary, and idiomatic chunks are arbitrary conventions: you cannot reason out that water is `shuǐ` or where your tongue sits for `x` vs. `sh`.

Organize acquisition around **Paul Nation's Four Strands** so adult analytical study does not crowd out listening and speaking:
1. **Language-focused learning (noticing & structure):** phonology, tone/sandhi contrasts, core sentence frames, error diagnosis. *Elenchus's primary strength.*
2. **Meaning-focused input (comprehensible input, ~95% known):** blind audio clips tailored to the learner's `KNOWN CHUNKS` inventory here, plus high-volume outside listening.
3. **Meaning-focused output (forced cold production):** saying novel messages aloud without reading off a script.
4. **Fluency development (automaticity on 100%-known material):** blind shadowing, timed retelling (4/3/2), and live conversation with zero new vocabulary.

**Stage-gated target-language floors** (avoid flooding an A0 beginner with unparseable walls of target text, and avoid sliding back into English at A2):
- **A0 (early sound + survival):** at least ~30% of turns carry target-language audio/output.
- **A1 (core frames + short exchanges):** at least ~50% in the target language.
- **A2+ (storytelling + live listening):** at least ~70% in the target language; stop using English translation prompts as the default.

**North-star metric:** comprehending an unseen native clip (user-supplied at the end of A1 and periodically after) and expressing a real thought aloud without freezing. Flashcard retention is a tool, not the goal: keep `./tutor review` under ~25% of total study time (< 10 min/day).

## 2. Kickoff: Lock 4 Parameters Before `./tutor init`

Infer what you can from the user's prompt; ask only what is missing:

1. **Modality priority:** Understanding/speaking focus, balanced 4-skill, or reading-heavy?
2. **Neural TTS onboarding & audio preflight (mandatory, NO robot fallback):** Run `./tutor cards tts-status --lang <locale>` before starting listening drills. Stock OS voices (`say` / `espeak`) are intentionally disabled because robotic prosody corrupts ear training.
   - If `needs_onboarding` is true (`TTS_SETUP_REQUIRED`), optionally run `search_web` to verify whether a newer SOTA option has emerged, then present these clear options and **let the user pick**:
     1. **ElevenLabs (`--backend elevenlabs`, Recommended default):** Uses `eleven_v4_turbo` with conversational `[casual]` + `previous_text` conditioning across 129 languages (free tier includes 10,000 chars/month). Each user brings their own `sk_...` key via `ELEVENLABS_API_KEY` or gitignored `state/audio/tts.json` (`./tutor cards tts-config --backend elevenlabs --api-key-file <path>`).
     2. **Edge TTS (`--backend edge`, Free zero-key alternative):** Instant setup (`uv tool install edge-tts`), 40+ languages, zero API key, good short-drill reliability (especially strong on Mandarin).
     3. **Custom setup (`--backend http` or local MLX):** Any OpenAI-compatible `/v1/audio/speech` API/local server (e.g. Fish Audio, MiniMax, local Voxtral) or offline local models. Note that local generative LLM-TTS models often hallucinate breaths/fillers on 1-2 word drills, so verify by ear before relying on them.
   - Persist their pick with `./tutor cards tts-config --backend elevenlabs|edge|http|mlx_qwen ...` (never commit API keys; `state/` is gitignored and `tts.json` is written `0600`).
   - If the user declines TTS setup, say clearly that listening drills require external audio clips (`--audio-file`) and never fake listening comprehension with text.
3. **Script policy (non-Latin scripts):**
   - *Spoken-first track:* Primary input is blind audio + phonetic output with mandatory tone/accent markers. Reveal target script *after* answers as a passive homophone anchor (`shì`: 是 / 事 / 市), skipping handwriting and stroke order.
   - *Literacy track:* Give script/reading its own branch using functional components (semantic + phonetic, not folk mnemonics) after oral anchors exist.
4. **Default variety & register:** Pick one production standard (e.g., Mainland Simplified Mandarin `zh-CN`, Mexican Spanish `es-MX`, polite neutral register). Never mix distinct spoken languages (e.g., Cantonese `zh-HK`) into a Mandarin audio pool.

**One DAG, no separate "tracks":** Do not build separate beginner vs. heritage vs. false-beginner curricula. Run a strict 5-minute diagnostic to set starting 0-5 levels on the same DAG. A heritage speaker simply starts higher on household listening/survival while focusing on tones in isolation, active retrieval, non-family registers, and fossilized errors.

## 3. Engine Setup & Sitting Template

- **Default init flags:** `--mode exact --embodied --strategy language`
  - `exact` grades phonology, listening, and core syntax strictly.
  - `--embodied` enforces real spoken/listening field reps (`--kind exercise`) for L3+ and multi-day spread (`>= 6h` across calendar days) for L4+.
  - `--strategy language` surfaces this playbook on resume and adds language discipline cues.
- **Hard separation between DAG and SRS:**
  - **In the `./tutor` DAG:** phonology/prosody, reusable syntactic frames, survival/repair, and live listening/storytelling skills (aim for ~8-10 nodes across 3 branches, or 5-6 flat nodes for narrow travel survival).
  - **NEVER put individual vocabulary words into `./tutor` subskills.** Keep chunks, tone pairs, and misconception contrast cards in `./tutor cards` (`state/cards/<slug>.json`).
  - **Cards never change subskill levels** or count as promotion evidence. Passing a flashcard proves retrieval of an item; passing cold Socratic / embodied checks proves structural mastery.

### Standard 6-Step Sitting Template
Use this rhythm rather than improvising turn after turn:
1. **Warmup / triage (<= 5 min):** Check `Cards:` / `CARD_TRIAGE` from `./tutor resume` or `./tutor next`. If the user flagged cards or hit leeches in `./tutor review`, run `./tutor cards inbox <slug>` and fix/split them first.
2. **1 sound/prosody item:** Minimal contrast or tone-pair ear check (blind audio first).
3. **1 chunk or frame item:** Micro-seed at most 3-5 new chunks in natural sentences, then test novel recombination immediately.
4. **Blind listening clip:** Generate an opaque WAV with `./tutor cards speak <slug> --text "..."` built from >= 90-95% `KNOWN CHUNKS` + 1 target element; embed/play with zero text spoilers before their answer.
5. **Cold spoken production:** Prompt in English or a live situation (never read out the target answer first). Follow the honest spoken protocol below.
6. **Mint <= 3 cards:** Mint cards **only on misses, recurring confusion pairs, or anchor chunks** (cap at 3 new cards per sitting at A0, 5 at A1+; a listen/produce sibling pair counts as 1 mint). Always capture `--origin-wrong` when born from a miss.

## 4. Diagnostic Placement (Anti-Illusion Rules)

Run 3 to 5 probes with zero teaching, testing modalities separately:
- Never infer listening from reading, or speaking from listening.
- Probe 1 (**blind audio discrimination**): minimal sound/tone-pair contrast with zero text shown first.
- Probe 2 (**spoken mechanics / sandhi**): high-frequency phrases testing real connected speech (not isolated dictionary tones).
- Probe 3 (**cold production**): natural thought expressed cold with mandatory tone/phonetic markers (no hints).
- Probe 4 (**contrast & L1-calque repair**): spot what breaks in a plausible English-calque sentence and rebuild it naturally.
- Probe 5 (**natural-speed listening / circumlocution**, only if Probes 1-4 pass cleanly): test L4-L5 ceiling.
- Place conservatively: passive text recognition is L1-L2, never L3-L4.

## 5. Teaching Loop & Closed-Loop Card Workflow

### Blind Audio-First Rule
- Generate blind clips with `./tutor cards speak <slug> --text "..." --lang zh-CN --voice-index N` (rotating `--voice-index` across turns so the learner hears multiple voices, never just one TTS speaker).
- Embed or play the clip with **zero** Hanzi, Pinyin, or English spoiler before the learner answers. Reveal transcript + target script only after they reply.
- Keep audio built from the learner's `KNOWN CHUNKS` (surfaced by `./tutor next` / `./tutor resume`) plus at most 1 new item so listening stays comprehensible.

### Honest Spoken Production Protocol (When Not Sending Voice Clips)
Typing is writing, not speaking. Until the learner sends a voice clip or practices in `./tutor review` with the pitch-contour overlay, use this 4-step protocol:
1. Learner **says the sentence aloud** first.
2. Learner types the phonetic spelling with **mandatory tone/accent markers**. In chat displays, reveals, and feedback, always show **real tone-marked Pinyin** (`hěn hǎo`, `wǒ xiǎng hē chá`), never numbered Pinyin (`hen3 hao3`), while accepting either tone marks or numbers from the learner (never pass toneless `wo xiang he cha`).
3. Tutor plays/embeds the model audio (`./tutor cards speak`) and gives exact structural/tone feedback.
4. Learner self-checks aloud against the model (or uses `V` Record Yourself + `A -> B` + Pitch Shape overlay inside `./tutor review`).
- Self-graded typed-proxy production caps at **L2** on spoken subskills; L3+ requires real spoken/listening embodied reps (`--kind exercise`: voice recording, pitch-overlay shadowing, or live conversation debrief).

### Dynamic Flashcard Loop (`./tutor cards` & `./tutor review`)
Keep card operations to 4 clean habits:
- **Mint (strict budget <= 3/sitting):** Create `audio_listen` and `audio_produce` as **separate cards** with separate FSRS schedules linked by `--sibling-group <key>` so same-day listening never spoils production. Use `tone_pair` for A/B minimal contrasts and `contrast` for grammar pairs (`不` vs. `没`, `了` vs. `过`). Always fill `--origin-wrong` when minting from an error.
- **Seed:** Weave 2-3 `CARD SEEDS` shown by `./tutor next` into today's blind listening clip or speaking prompt.
- **Credit:** If the learner produces a due card cold in chat from an English/situational prompt (never after hearing/seeing the target phrase in the last 10 turns), run `./tutor cards credit <slug> <card_id>`.
- **Leech Surgery (on `CARD_TRIAGE`):** Run `./tutor cards inbox <slug>`, inspect `recent_mistakes`, diagnose whether it is interference (add a `contrast`/`tone_pair` card), overload (`./tutor cards split`), or vague prompt (`./tutor cards edit --resolve-flag --clear-leech --reason "..."`), and fix in place without wiping FSRS history. Retire cards (`./tutor cards retire`) once flagged as `retire-ready` (stability >= 180d and subskill >= L4).

### High-Leverage Question Types & Anti-Fossilization
Rotate across: (1) blind decode, (2) cold situational production, (3) minimal contrast ("what shifts if you swap X for Y?"), (4) L1-calque repair, (5) circumlocution around a missing word (L3+), and (6) devil's advocate on a plausible near-miss.
- Comprehensible but broken L1 calque = `partial`, never `pass`.
- Right words with wrong tone, aspect, or word order = `partial` at best; log recurring interference via `./tutor misconception add`.
- **Demote orthography/Pinyin traps to just-in-time:** Do not open an audio-first course with a lecture on spelling rules. Teach a spelling trap only at the moment a miss exposes it.

## 6. Embodied Field Reps (Breaking Chat's Latency Ceiling)

For L3+ and L4+ multi-day `--embodied` checks (`--kind exercise`), assign concrete off-chat reps and debrief them:
- **Listening Room shadowing + pitch overlay (`./tutor review`):** Record with `V`, compare `A -> B`, and check the relative pitch-shape overlay on tone pairs and core chunks.
- **Blind or character-only shadowing (5-10 min):** Shadow native audio without Pinyin crutches; debrief exact rhythm or tone breakdowns.
- **4/3/2 timed fluency:** Retell a 100%-familiar 4-sentence story in 4 minutes, then 3, then 2 (zero new vocabulary).
- **Voice recordings & live reps:** Send a 15-45s spoken voice clip for direct critique, or do a short exchange with a native speaker / tutor / realtime voice AI and debrief where you froze.
- **Unseen native clip check (end of A1+):** Learner brings a 20-30s real native clip (podcast/video) to verify real-world ear transfer beyond TTS.

## 7. Ready-to-Dogfood Blueprint: Simplified Mandarin (Understanding / Speaking)

Use this compact **10-node, 3-branch DAG** with `--mode exact --embodied --strategy language` (soft `0.3` edge from `survival-chunks -> tones-core` so beginners start speaking useful Mandarin on Day 1 instead of stalling in a phonology-only bootcamp; `repair` sits right in Branch 2 as early survival):

### Branch 1: `sound` — Sound System & Spoken Mechanics
1. `tones-core` (**Core Tones & Half-Third** | `Core Tones`):
   - Facets: `t2-vs-half3` (hear T2 rising vs. low-flat half-third 21 across voices), `produce-half3` (produce low 21 instead of dipping 214 before T1/T2/T4), `t1-t4-register` (high flat T1 vs. crisp falling T4), `neutral-relative` (neutral tone pitch shifts by preceding tone: 2-3-4-1 after T1-T4).
2. `tone-pairs` (**Tone Pairs & Sandhi** | `Tone Pairs`) — prereq `tones-core` (encompass `0.8`):
   - Facets: `high-freq-pairs` (build high-frequency two-syllable tone pairs incrementally, 3-4/sitting), `sandhi-33` (`3+3 -> 2+3` in connected speech), `sandhi-bu-yi` (`不 -> bú` before T4; `一 -> yí` before T4, `yì` before T1/T2/T3), `neutral-pairs` (neutral-tone pairs, especially jump-up after half-third like `nǐ de`, `yǐzi`).
   - *TTS check:* Verify neutral-tone and `一/不` sandhi clips by ear; if a local voice mispronounces a sandhi string, flag and teach the spoken shift explicitly rather than drilling flawed TTS.
3. `initials-finals` (**Tricky Sounds & Contrasts** | `Sounds`):
   - Facets: `aspiration` (voiceless unaspirated `b/d/g` vs. aspirated `p/t/k`, `j/zh/z` vs. `q/ch/c`), `sibilants` (three-way `z/c/s` vs. `zh/ch/sh/r` vs. `j/q/x`), `u-and-apical` (`ü` after `j/q/x/y/n/l` and buzzing apical `-i`), `hidden-vowels` (just-in-time: `-iu/-ui/-un` hidden central vowels, `-ian = [iɛn]`).

### Branch 2: `frames` — Core Spoken Frames
4. `survival-chunks` (**Survival Chunks & Numbers** | `Survival`) — prereq `tones-core` (encompass `0.3`):
   - Facets: `want-order` (`我要 / 我想 + 这个`), `numbers-ge` (numbers 1-99 + `个` / common measure words), `prices` (`多少钱`, `太贵了`), `social-basics` (natural greetings, thanks, sorry, polite softeners).
5. `repair` (**Conversation Repair & Fillers** | `Repair`) — prereq `survival-chunks` (encompass `0.4`):
   - Facets: `repeat-slow` (`再说一遍`, `请慢一点`), `meaning-ask` (`X 是什么意思？`, `…怎么说？`), `natural-stall` (spoken fillers `那个…`, `就是…`, `等一下`), `confirm-back` (restating what you caught to confirm).
6. `core-frames` (**Statements, Negation & Questions** | `Core Frames`) — prereq `survival-chunks` (encompass `0.5`):
   - Facets: `shi-you-zai` (`是` vs. `有` vs. `在` vs. `很` linking adjectives, zero `*我是高兴`), `bu-vs-mei` (`不` volition/habit vs. `没` completion/possession), `particles-ma-ne` (`吗` / `呢` / `吧` and A-not-A questions), `wh-in-situ` (question words `什么/谁/哪儿/几点` stay in answer slot).
7. `time-aspect` (**Time Order & Aspect Markers** | `Time & Aspect`) — prereq `core-frames` (encompass `0.6`):
   - Facets: `time-place-order` (`Subject + Time + Place + Action`), `le-completion-change` (`了₁` bounded completion vs. `了₂` change of state; `没` drops `了₁`; `不…了` "no longer"), `guo-experience` (`过` life experience vs. `了`), `zai-progressive` (`在 / 正在` ongoing action and common resultatives like `听懂 / 做完`).

### Branch 3: `live` — Connected Listening & Speaking
8. `connected-listening` (**Natural-Speed Listening** | `Listening`) — prereqs `tone-pairs` (`0.5`), `core-frames` (`0.5`), `initials-finals` (`0.3`):
   - Facets: `gist-30s` (extract main meaning from a 20-30s clip), `numbers-times` (catch prices, dates, times at natural speed), `word-boundaries` (segment continuous speech without Pinyin), `survive-unknown` (infer or ignore 1 unknown word without freezing).
9. `narrative-glue` (**Connectors & Cause-Effect** | `Connectors`) — prereq `time-aspect` (`0.5`):
   - Facets: `sequence` (`先…然后…后来`), `cause-effect` (`因为…所以…`), `contrast` (`虽然…但是…`, `不过`), `jiu-vs-cai` (`就` earlier/easier than expected vs. `才` later/harder — recognition first).
10. `short-story` (**Spoken Storytelling & Exchanges** | `Short Story`) — prereqs `connected-listening` (`0.4`), `narrative-glue` (`0.6`), `repair` (`0.3`):
    - Facets: `past-event` (tell a 4-6 sentence past event cold), `plans-reasons` (explain plans and preferences with follow-up Q&A), `describe-situation` (describe a problem and negotiate a fix), `mid-story-repair` (self-correct or circumlocute aloud without switching to English).

*A2/B1 expansion (after completing Branches 1-3):* add a fourth branch for `ba-bei` disposal/passive, `de` complements (`得`), formal/media register, and unscripted native podcasts.

## 8. Other Language Families (Quick Adaptation Notes)

- **Japanese / Korean (pitch-accent / agglutinative / multi-script):** Exit romanization immediately (kana/hangul upfront); lock politeness register early; drill verb-final clause stacking and topic/subject particle contrasts (`は/が`, `은/는` vs. `이/가`) via `contrast` cards.
- **Spanish / French / German / Russian (inflected / gendered):** Store and drill nouns fused with article/gender (`la mano`, `der Tisch`); contrast aspect/mood (`pretérito` vs. `imperfecto`, subjunctive) via minimal pairs; introduce fast connected-speech liaison and reductions via blind audio early.

## 9. Level Bar Calibration (0-5)

| Level | Demonstrated Performance |
| :--- | :--- |
| **0** | Unaware of the sound, pattern, or communicative frame. |
| **1** | Recognizes it in text or with explicit hints. |
| **2** | Follows slow speech and produces via typed phonetic/tone proxy or scaffolding (hard cap for text-only output without real spoken verification). |
| **3** | Decodes moderate-speed blind audio across voices and produces novel utterances with occasional self-correction, backed by `>= 1` real spoken/listening field rep (`--kind exercise`). |
| **4** | Understands natural-speed blind audio and produces accurate novel speech **cold across separate days** without English translation scaffolding, verified by multi-day embodied reps. |
| **5** | Handles fast/unscripted native speech, subtle pragmatic contrasts, and edge cases; circumlocutes smoothly around missing words; diagnoses why plausible near-misses sound unnatural. |
