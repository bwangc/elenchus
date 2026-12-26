"""Lightweight Wikimedia Commons image search helper for high-leverage visual aids."""

from __future__ import annotations

import html
import http.client
import json
import re
import urllib.parse
import urllib.request
from typing import Any

USER_AGENT = "Elenchus/1.0 (local educational CLI)"
WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
MAX_BYTES = 2_000_000
UNREADABLE = "Wikimedia's answer could not be read. A Wi-Fi sign-in page or a proxy may be in the way."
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
    parts = urllib.parse.urlsplit(url)
    return parts._replace(query="&".join(p for p in parts.query.split("&") if not p.lower().startswith("utm_"))).geturl()


def search_wikimedia(
    query: str,
    limit: int = 5,
    width: int = 1200,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Query Wikimedia Commons for clean embeddable image URLs and descriptions."""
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
    req = urllib.request.Request(f"{WIKIMEDIA_API}?{params}", headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if not resp.geturl().startswith("https://"):  # a redirect can leave https
                raise OSError(UNREADABLE)
            body = resp.read(MAX_BYTES + 1)
    except http.client.HTTPException as exc:
        raise OSError("The connection to Wikimedia dropped before the answer was complete. Try once more.") from exc
    if len(body) > MAX_BYTES:
        raise OSError("Wikimedia's answer was too large. Try a smaller --limit.")
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not an API answer")
    except ValueError as exc:
        raise OSError(UNREADABLE) from exc
    if data.get("error"):
        # Comes as HTTP 200. Unchecked, "search is too busy" would read as "no such picture".
        error = data["error"]
        if isinstance(error, dict):
            error = error.get("info") or error.get("code")
        raise OSError(f"Wikimedia: {_clean_html(str(error))}")

    query_obj = data.get("query", {})
    if not isinstance(query_obj, dict) or not isinstance(query_obj.get("pages", {}), dict):
        raise OSError(UNREADABLE)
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
        if not url.startswith("https://"):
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
