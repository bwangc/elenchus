"""Read-only importer turning mature Anki vocabulary into known seeds (never flashcards).

Callers must hold explicit user permission before touching an Anki collection.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import CardDeck

SAMPLE_SIZE = 5
_TEXT_FIELDS = (
    "hanzi", "simplified", "characters", "kanji", "汉字", "word", "vocab", "vocabulary",
    "expression", "phrase", "sentence", "target", "text",
)
_READING_FIELDS = ("pinyin", "拼音", "reading", "kana", "furigana", "pronunciation", "ipa", "transcription")
_MEANING_FIELDS = ("meaning", "english", "definition", "translation", "gloss", "back")

_CLOZE_RE = re.compile(r"\{\{c\d+::(.*?)(?:::.*?)?\}\}", re.DOTALL)
_MEDIA_RE = re.compile(r"\[(?:sound|anki):[^\]]*\]")
_HIDDEN_RE = re.compile(r"<!--.*?-->|<(script|style)\b.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
_BLOCK_TAG_RE = re.compile(r"</?(?:br|div|p|li|ul|ol|tr|td|th|table|hr|h[1-6])\b[^>]*>", re.IGNORECASE)
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")


def default_anki_db_candidates() -> list[Path]:
    """Locate existing Anki profile collections. Only call after the user approves reading Anki."""
    home = Path.home()
    if sys.platform == "darwin":
        bases = [home / "Library" / "Application Support" / "Anki2"]
    elif sys.platform == "win32":
        bases = [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Anki2"]
    else:
        bases = [
            Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "Anki2",
            home / ".var" / "app" / "net.ankiweb.Anki" / "data" / "Anki2",
        ]
    if os.environ.get("ANKI_BASE"):
        bases.insert(0, Path(os.environ["ANKI_BASE"]))
    found = [path for base in bases for path in sorted(base.glob("*/collection.anki2"))]
    return list(dict.fromkeys(found))


def _clean_field(raw: str) -> str:
    text = _HIDDEN_RE.sub("", _MEDIA_RE.sub("", raw))
    text = _TAG_RE.sub("", _BLOCK_TAG_RE.sub(" ", text))
    return " ".join(html.unescape(_CLOZE_RE.sub(r"\1", text)).split())


def _pick_field(names: list[str], hints: tuple[str, ...], values: list[str]) -> Optional[int]:
    """Index of the best non-empty field: exact name match first, then a whole-word match."""
    for matches in (lambda hint, name: hint == name, lambda hint, name: hint in re.split(r"[\W_]+", name)):
        for hint in hints:
            for idx, name in enumerate(names[: len(values)]):
                if values[idx] and matches(hint, name):
                    return idx
    return None


def _extract_note(names: list[str], raw_fields: str) -> tuple[str, str, str]:
    """Map one note's fields onto (text, reading, meaning)."""
    values = [_clean_field(v) for v in raw_fields.split("\x1f")]
    reading_idx = _pick_field(names, _READING_FIELDS, values)
    meaning_idx = _pick_field(names, _MEANING_FIELDS, values)
    text_idx = _pick_field(names, _TEXT_FIELDS, values)
    named_text = text_idx is not None
    rest = [i for i, v in enumerate(values) if v and i not in (reading_idx, meaning_idx, text_idx)]
    if text_idx is None and rest:
        text_idx = rest.pop(0)
    if meaning_idx is None and rest:
        meaning_idx = rest[0]
    text, reading, meaning = (values[i] if i is not None else "" for i in (text_idx, reading_idx, meaning_idx))
    # Generic Front/Back production notes often prompt in English with the CJK target on the back
    if not named_text and _CJK_RE.search(meaning) and not _CJK_RE.search(text):
        text, meaning = meaning, text
    return text, reading, meaning


def _unicase(a: str, b: str) -> int:
    return (a.lower() > b.lower()) - (a.lower() < b.lower())


def _load_names(conn: sqlite3.Connection) -> tuple[dict[int, str], dict[int, list[str]]]:
    """Return deck names and lowercase notetype field names for modern or legacy schemas."""
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    legacy = conn.execute("SELECT * FROM col LIMIT 1") if "col" in tables else None
    row = legacy.fetchone() if legacy else None
    col = dict(zip((d[0] for d in legacy.description), row)) if row else {}

    if "decks" in tables:
        decks = {int(did): str(name) for did, name in conn.execute("SELECT id, name FROM decks")}
    else:
        decks = {int(did): str(d["name"]) for did, d in json.loads(col.get("decks") or "{}").items()}

    fields: dict[int, list[str]] = {}
    if "fields" in tables:
        for ntid, _ord, name in sorted(conn.execute("SELECT ntid, ord, name FROM fields"), key=lambda r: r[:2]):
            fields.setdefault(int(ntid), []).append(str(name).strip().lower())
    else:
        for mid, model in json.loads(col.get("models") or "{}").items():
            ordered = sorted(model.get("flds", []), key=lambda f: f.get("ord", 0))
            fields[int(mid)] = [str(f["name"]).strip().lower() for f in ordered]
    return {did: name.replace("\x1f", "::") for did, name in decks.items()}, fields


def _iter_mature(db_path: Path, min_ivl_days: int) -> Iterator[tuple[str, int, list[str], str]]:
    """Yield (deck name, interval, field names, raw fields), longest interval first."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.create_collation("unicase", _unicase)
        decks, fields = _load_names(conn)
        # Cards sitting in a filtered deck keep their home deck in `odid`
        has_odid = any(row[1] == "odid" for row in conn.execute("PRAGMA table_info(cards)"))
        home_deck = "CASE WHEN c.odid != 0 THEN c.odid ELSE c.did END" if has_odid else "c.did"
        rows = conn.execute(
            f"SELECT {home_deck}, c.ivl, n.mid, n.flds FROM cards c JOIN notes n ON n.id = c.nid "
            "WHERE c.queue = 2 AND c.ivl >= ? ORDER BY c.ivl DESC, c.id",
            (min_ivl_days,),
        )
        for did, ivl, mid, flds in rows:
            yield decks.get(did, ""), int(ivl), fields.get(mid, []), str(flds)


def _extract_package(package: Path, target_dir: Path) -> Path:
    with zipfile.ZipFile(package) as archive:
        members = set(archive.namelist())
        if "collection.anki21" in members:
            member = "collection.anki21"
        elif "collection.anki21b" in members:
            # Zstd-compressed; the accompanying collection.anki2 is only an "update Anki" stub
            raise ValueError("Unsupported .apkg format; re-export with 'Support older Anki versions' enabled.")
        elif "collection.anki2" in members:
            member = "collection.anki2"
        else:
            raise ValueError(f"No Anki collection inside '{package}'.")
        target = target_dir / "collection.db"
        with archive.open(member) as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
    return target


def seed_from_anki(
    deck: CardDeck,
    anki_path: Path | str,
    *,
    deck_filter: Optional[str] = None,
    min_ivl_days: int = 90,
    limit: int = 500,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Append mature Anki vocabulary to `deck.known_seeds` without writing to Anki or minting cards."""
    path = Path(anki_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Anki collection not found: {path}")

    wanted = (deck_filter or "").replace("\x1f", "::").strip().lower()
    seen = {str(s.get("text") or "").casefold() for s in deck.known_seeds}
    matched: Counter[str] = Counter()
    added: list[dict[str, Any]] = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = _extract_package(path, Path(tmp)) if zipfile.is_zipfile(path) else path
            for deck_name, ivl, names, raw_fields in _iter_mature(db_path, min_ivl_days):
                if wanted not in deck_name.lower():
                    continue
                matched[deck_name] += 1
                if len(added) >= limit:
                    continue
                text, reading, meaning = _extract_note(names, raw_fields)
                if not text or text.casefold() in seen:
                    continue
                seen.add(text.casefold())
                added.append(
                    {"text": text, "reading": reading, "meaning": meaning, "source_deck": deck_name, "ivl_days": ivl}
                )
    except (sqlite3.Error, zipfile.BadZipFile) as exc:
        raise ValueError(f"Could not read Anki collection '{path}': {exc}") from exc

    if not dry_run:
        deck.known_seeds.extend(added)
    return {
        "anki_path": str(path),
        "matched_decks": sorted(matched),
        "scanned_mature": sum(matched.values()),
        "added_count": len(added),
        "total_seeds": len(deck.known_seeds),
        "dry_run": dry_run,
        "sample": added[:SAMPLE_SIZE],
    }
