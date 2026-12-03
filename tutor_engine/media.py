"""Lightweight Wikimedia Commons image search helper for high-leverage visual aids."""

from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

USER_AGENT = "JaneStreetSocraticTutor/1.0 (local educational CLI)"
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    pages = list((data.get("query") or {}).get("pages", {}).values())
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


def download_image(url: str, dest: str | Path, timeout: int = 20) -> Path:
    """Download a verified Wikimedia image locally (only needed for visual inspection via read_file)."""
    out = Path(dest).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out.write_bytes(resp.read())
    return out
