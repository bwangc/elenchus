"""Short conversations the learner has never heard, built from words they already know.

Cards rehearse fixed sentences, so passing them can mean remembering a recording. A scene asks
whether the same words survive a new situation. Results are self-graded: they tell the tutor what
to teach next and never change subskill levels or card schedules.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Any, Optional

from .fsrs import study_day_key
from .models import CardDeck
from .store import _NON_LATIN_SCRIPT_RE, enforce_spoken_line, pair_words, spoken_text
from ..language_plan import resolve_course_lang
from ..models import parse_utc_iso

MIN_SCENE_TURNS = 2
MAX_SCENE_TURNS = 4
MAX_NEW_TOKENS = 2
MIN_KNOWN_FOR_SCENE = 5
# ok = understood and answered; not_caught = a listening miss; no_answer = a speaking miss;
# no_sound = the audio failed, so the turn says nothing about the learner
SCENE_RESULTS = ("ok", "not_caught", "no_answer", "no_sound")
_UNSPACED_LANGS = ("zh", "ja", "th", "yue")


def _line_key(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in norm if ch.isalnum() or unicodedata.category(ch).startswith("M"))


def _tokens(text: str, lang: str) -> list[str]:
    """Characters for scripts written without spaces, words otherwise, in order and without repeats."""
    norm = unicodedata.normalize("NFC", text).casefold()
    # Vowel signs in scripts such as Devanagari and Thai belong to the letter before them.
    mark = "".join({ch for ch in norm if unicodedata.category(ch).startswith("M")})
    letter = rf"(?:[^\W\d_][{mark}]*)" if mark else r"[^\W\d_]"
    if lang.lower().split("-")[0] in _UNSPACED_LANGS:
        found = [tok for tok in re.findall(rf"[a-z0-9]+(?:-[a-z0-9]+)*|{letter}", norm) if tok[0].isalpha()]
    else:
        found = re.findall(rf"{letter}+(?:['’]{letter}+)*", norm)
    return list(dict.fromkeys(found))


def _played_turns(deck: CardDeck) -> list[dict[str, Any]]:
    """Turns the learner answered after actually hearing them."""
    return [t for s in deck.scenes for t, result in zip(s["turns"], s["results"]) if result != "no_sound"]


def _unmet_words(deck: CardDeck, lines: list[dict[str, str]], lang: str, taught: str) -> list[str]:
    """Words in these lines that no reviewed card, mature import, or played conversation contains."""
    met_lines = [
        (spoken_text(c.audio) or c.back, str((c.audio or {}).get("pinyin") or "")) for c in deck.cards if c.reps > 0
    ]
    met_lines += [(str(seed.get("text") or ""), str(seed.get("reading") or "")) for seed in deck.known_seeds]
    met_lines += [(t[side]["text"], t[side]["reading"]) for t in _played_turns(deck) for side in ("them", "reply")]
    texts = [text for text, _ in met_lines] + [taught]
    if not lang.lower().startswith("zh"):
        met = {tok for text in texts for tok in _tokens(text, lang)}
        return [tok for tok in _tokens("\n".join(line["text"] for line in lines), lang) if tok not in met]
    # Knowing 马 and 上, or 骑马 and 上班, does not mean knowing 马上. Mark word breaks and match whole words.
    met_text = taught.casefold()
    for text, reading in met_lines:
        for clause in pair_words(text, reading) if reading else [None]:
            met_text += "\n" + ("|".join(word for word, *_ in clause) if clause else text.casefold())

    def is_met(word: str) -> bool:
        spelled = r"\|?".join(map(re.escape, word))
        return word in met_text or bool(re.search(rf"(?m)(?:^|\|){spelled}(?:$|\|)", met_text))

    words: list[str] = []
    for line in lines:
        paired = pair_words(line["text"], line["reading"])
        if None in paired:
            words += _tokens(line["text"], lang)
        else:
            words += [word for clause in paired for word, *_ in clause]
            words += [tok for tok in _tokens(line["text"], lang) if tok.isascii()]
    return [word for word in dict.fromkeys(words) if not is_met(word.casefold())]


def is_finished(scene: dict[str, Any]) -> bool:
    return len(scene["results"]) >= len(scene["turns"])


def waiting_scene(deck: CardDeck) -> Optional[dict[str, Any]]:
    return next((s for s in deck.scenes if not is_finished(s)), None)


def _clean_line(raw: Any, *, where: str, deck: CardDeck) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be an object with text, reading, and meaning.")
    line = {k: unicodedata.normalize("NFC", str(raw.get(k) or "")).strip() for k in ("text", "reading", "meaning")}
    if not line["text"] or not line["meaning"]:
        raise ValueError(f"{where} needs text and meaning.")
    if deck.script_policy == "spoken_first":
        if _NON_LATIN_SCRIPT_RE.search(line["reading"] or line["text"]):
            raise ValueError(f"{where} needs a romanized reading in a spoken-first course.")
        enforce_spoken_line(resolve_course_lang(None, deck), line["text"], line["reading"], where=where)
    return line


def add_scene(
    deck: CardDeck,
    *,
    situation: str,
    turns: list[Any],
    taught: str = "",
    replace: bool = False,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Queue one conversation, or explain exactly which line or word disqualifies it.

    `taught` lists words the tutor taught in chat that no reviewed card shows yet.
    """
    situation = situation.strip()
    if not situation:
        raise ValueError("A scene needs a one-line English situation.")
    if _NON_LATIN_SCRIPT_RE.search(situation):
        raise ValueError("Write the situation in English; it is shown before anything is revealed.")
    if not isinstance(turns, list) or not MIN_SCENE_TURNS <= len(turns) <= MAX_SCENE_TURNS:
        raise ValueError(f"A scene needs {MIN_SCENE_TURNS}-{MAX_SCENE_TURNS} turns.")
    waiting = waiting_scene(deck)
    if waiting is not None and not replace:
        raise ValueError(f"Scene {waiting['id']} is still waiting. Let the learner play it, or pass --replace.")

    lines = []
    for n, turn in enumerate(turns, 1):
        if not isinstance(turn, dict):
            raise ValueError(f"Turn {n} must be an object with them and reply.")
        lines.append(
            {
                side: _clean_line(turn.get(side), where=f"Turn {n} {side}", deck=deck)
                for side in ("them", "reply")
            }
        )

    lang = resolve_course_lang(None, deck)
    kept = [s for s in deck.scenes if s is not waiting or s["results"]]
    heard = {_line_key(spoken_text(c.audio)) for c in deck.cards}
    heard |= {_line_key(str((c.audio or {}).get("hanzi_b") or (c.audio or {}).get("text_b") or "")) for c in deck.cards}
    heard |= {_line_key(turn[side]["text"]) for turn in _played_turns(deck) for side in ("them", "reply")}
    for n, turn in enumerate(lines, 1):
        key = _line_key(turn["them"]["text"])
        if key in heard:
            raise ValueError(f"Turn {n}: the learner has already heard \"{turn['them']['text']}\". Ask it another way.")
        heard.add(key)

    new = _unmet_words(deck, [turn[side] for turn in lines for side in ("them", "reply")], lang, taught)
    if len(new) > MAX_NEW_TOKENS:
        raise ValueError(
            f"Too much unmet language ({len(new)}, limit {MAX_NEW_TOKENS}): {' '.join(new)}. "
            "Reword with KNOWN CHUNKS, or list words you already taught in chat with --taught."
        )

    numbers = [int(s["id"].split("-")[1]) for s in deck.scenes]
    scene = {
        "id": f"s-{max(numbers, default=0) + 1:03d}",
        "created_at": (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat(),
        "lang": lang,
        "situation": situation,
        "turns": lines,
        "new_words": new,
        "results": [],
        "finished_at": None,
    }
    if waiting is not None and waiting["results"]:  # keep what the learner already answered
        waiting["turns"] = waiting["turns"][: len(waiting["results"])]
        waiting["finished_at"] = scene["created_at"]
    deck.scenes = [*kept, scene]
    return scene


def get_scene_turn(deck: CardDeck, scene_id: str, turn: int) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the scene and its open turn; a stale or skipped-ahead turn is a conflict."""
    scene = next((s for s in deck.scenes if s["id"] == scene_id), None)
    if scene is None:
        raise KeyError(f"Unknown scene '{scene_id}'.")
    if is_finished(scene) or turn != len(scene["results"]):
        raise RuntimeError(f"Scene '{scene_id}' has moved on from turn {turn}.")
    return scene, scene["turns"][turn]


def answer_scene_turn(
    deck: CardDeck, scene_id: str, turn: int, result: str, *, now: Optional[datetime] = None
) -> dict[str, Any]:
    if result not in SCENE_RESULTS:
        raise ValueError(f"Result must be one of {', '.join(SCENE_RESULTS)}.")
    scene, _ = get_scene_turn(deck, scene_id, turn)
    scene["results"].append(result)
    if is_finished(scene):
        scene["finished_at"] = (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat()
    return scene


def undo_scene_turn(deck: CardDeck, scene_id: str) -> None:
    """Reopen the last answered turn, unless a newer conversation has been queued since."""
    scene = deck.scenes[-1] if deck.scenes else None
    if scene is None or scene["id"] != scene_id or not scene["results"]:
        raise ValueError("Nothing to undo.")
    scene["results"].pop()
    scene["finished_at"] = None


def scene_signals(deck: CardDeck, *, known_count: int, now: datetime) -> dict[str, Any]:
    """What the tutor should know: the last conversation's misses, and whether to write a new one.

    A conversation the learner stopped partway still counts; its misses are the ones most worth seeing.
    """
    played = [s for s in deck.scenes if set(s["results"]) - {"no_sound"}]
    last = played[-1] if played else None
    last_day = parse_utc_iso(last["finished_at"]) if last and last["finished_at"] else None
    played_today = last_day is not None and study_day_key(last_day) == study_day_key(now)
    summary = None
    if last:
        summary = {
            "situation": last["situation"],
            "ok": last["results"].count("ok"),
            "total": len(last["results"]) - last["results"].count("no_sound"),
            "stopped_early": not is_finished(last),
            "not_caught": [t["them"]["text"] for t, r in zip(last["turns"], last["results"]) if r == "not_caught"],
            "no_answer": [t["them"]["text"] for t, r in zip(last["turns"], last["results"]) if r == "no_answer"],
        }
    return {
        "last": summary,
        "due": waiting_scene(deck) is None and not played_today and known_count >= MIN_KNOWN_FOR_SCENE,
    }

