"""Lightweight Wikimedia Commons image search helper for high-leverage visual aids."""

from __future__ import annotations

import gzip
import html
import http.client
import json
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Any

USER_AGENT = "Elenchus/1.0 (local educational CLI)"
WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
ALLOWED_MIMES = {
    "image/png",
    "image/jpeg",
    "image/svg+xml",
    "image/webp",
    "image/gif",
}


def _clean_html(raw: str, max_len: int = 200) -> str:
    txt = html.unescape(re.sub(r"<[^>]+>", " ", raw or ""))
    txt = re.sub(r"\s+([.,;:!?])", r"\1", " ".join(txt.split()))
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def _strip_utm(url: str) -> str:
    if not url:
        return ""
    parsed = urllib.parse.urlsplit(url)
    if not parsed.query:
        return url
    kept = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
    ]
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(kept), parsed.fragment)
    )


def _fetch(url: str, seconds: float, **headers: str) -> bytes:
    """Return one complete answer, or raise OSError within `seconds`.

    A socket timeout limits each step on its own and name lookup not at all, so the request
    runs in a side thread that is left behind when the time is up.
    """
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
    done: list[Any] = []

    def work() -> None:
        try:
            with urllib.request.urlopen(req, timeout=min(20, seconds)) as resp:
                done.append(resp.read())
        except Exception as exc:
            done.append(exc)

    start = time.monotonic()
    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(seconds)
    got = done[0] if done else TimeoutError()
    if isinstance(got, bytes):
        return got
    cause = getattr(got, "reason", got)  # URLError wraps what went wrong while connecting.
    if isinstance(cause, (socket.timeout, TimeoutError)):  # Two separate types before Python 3.10.
        waited = time.monotonic() - start
        raise OSError(
            f"No complete answer from Wikimedia after {waited:.0f} s. "
            "Carry on without a picture, or try again later."
        ) from got
    if isinstance(cause, (http.client.HTTPException, ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        raise OSError("The connection to Wikimedia dropped before the answer was complete. Try once more.") from got
    raise got


def search_wikimedia(
    query: str,
    limit: int = 5,
    width: int = 1200,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Query Wikimedia Commons for clean embeddable image URLs and descriptions.

    `timeout` limits the whole request.
    """
    params = urllib.parse.urlencode(
        {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrnamespace": 6,
            "gsrsearch": query,
            "gsrlimit": max(1, min(20, limit * 2)),
            "prop": "imageinfo",
            "iiprop": "url|extmetadata|mime|size",
            "iiurlwidth": max(320, min(2400, width)),
        }
    )
    body = _fetch(f"{WIKIMEDIA_API}?{params}", timeout, **{"Accept-Encoding": "gzip"})
    try:
        if body.startswith(b"\x1f\x8b"):
            body = gzip.decompress(body)
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an API answer")
    except (OSError, EOFError, zlib.error, ValueError) as exc:
        raise OSError(
            "Wikimedia's answer could not be read. A Wi-Fi sign-in page or a proxy may be in the way."
        ) from exc
    if data.get("error"):
        # Comes as HTTP 200. Unchecked, "search is too busy" would read as "no such picture".
        error = data["error"]
        if isinstance(error, dict):
            error = error.get("info") or error.get("code")
        raise OSError(f"Wikimedia: {_clean_html(str(error))}")

    query_obj = data.get("query", {})
    if not isinstance(query_obj, dict) or not isinstance(query_obj.get("pages", {}), dict):
        raise OSError(
            "Wikimedia's answer could not be read. A Wi-Fi sign-in page or a proxy may be in the way."
        )
    pages = list(query_obj.get("pages", {}).values())
    pages.sort(key=lambda p: p.get("index", 999))

    results: list[dict[str, Any]] = []
    for p in pages:
        ii_list = p.get("imageinfo") or []
        if not ii_list:
            continue
        ii = ii_list[0]
        mime = (ii.get("mime") or "").lower()
        if mime not in ALLOWED_MIMES:
            continue
        url = _strip_utm(ii.get("thumburl") or ii.get("url") or "")
        if not url:
            continue
        meta = ii.get("extmetadata") or {}
        desc = _clean_html((meta.get("ImageDescription") or {}).get("value", ""))
        lic = _clean_html((meta.get("LicenseShortName") or {}).get("value", ""), max_len=60)
        title = (p.get("title") or "").removeprefix("File:")
        results.append(
            {
                "title": title,
                "url": url,
                "page_url": _strip_utm(ii.get("descriptionurl") or ""),
                "mime": mime,
                "width": ii.get("thumbwidth") or ii.get("width") or 0,
                "height": ii.get("thumbheight") or ii.get("height") or 0,
                "license": lic,
                "description": desc,
            }
        )
        if len(results) >= limit:
            break
    return results


def download_image(url: str, dest: str | Path, timeout: int = 60) -> Path:
    """Download a verified Wikimedia image locally (only needed for visual inspection via read_file).

    `timeout` limits the whole request.
    """
    out = Path(dest).expanduser().resolve()
    data = _fetch(url, timeout)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out
