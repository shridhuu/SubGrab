#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 Shridhuu
"""SubGrab — single-file subtitle downloader, converter and font manager."""

from __future__ import annotations

import argparse
import asyncio
import codecs
import contextlib
import hashlib
import html
import io
import json
import logging
import math
import os
import queue
import random
import re
import shutil
import sqlite3
import string
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import zipfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

try:
    import httpx
    import requests
    from bs4 import BeautifulSoup
    from rich import box
    from rich.console import Console, Group
    from rich.live import Live
    from rich.panel import Panel
    from rich.prompt import Confirm, Prompt
    from rich.rule import Rule
    from rich.table import Table
    from rich.text import Text
except ImportError as exc:
    sys.exit(
        f"{exc}. Install dependencies with: python -m pip install -r requirements.txt"
    )

try:
    from fontTools.ttLib import TTCollection, TTFont
except ImportError:
    TTCollection = TTFont = None

VERSION = "1.0.1"
AUTHOR = "Shridhuu"
AUTHOR_URL = "https://github.com/shridhuu"
COMMUNITY = "Shridhuu’s Crib"
DISCORD_URL = "https://discord.gg/nZwpEP78SG"
STATE_DIR = Path(os.getenv("SUBGRAB_HOME", str(Path.home() / ".subgrab"))).expanduser()
LOGGER = logging.getLogger("subgrab")
LOGGER.addHandler(logging.NullHandler())
LANG_PATTERN = re.compile(r"[a-z0-9]{1,16}(?:-[a-z0-9]{1,16}){0,4}")
MAX_BYTES = 32 * 1024 * 1024


def safe_error(exc):
    text = re.sub(r"https?://\S+", "[URL]", str(exc), flags=re.I)
    return text[:350] or type(exc).__name__


def host_matches(host, *domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def checked_url(url):
    parsed = urlparse(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
    ):
        raise ValueError("Expected a valid HTTP(S) address without credentials")
    return url


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, suffix=".part"
    ) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(data)
        except OSError:
            fh.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- constants
REQUEST_TIMEOUT = 12
PAGE_TIMEOUT_SECONDS = 24
DEFAULT_WORKERS = 6
FONT_EXTENSIONS = {".ttf", ".otf", ".ttc"}
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# Terminal palette
C_RULE = "#1f6feb"
C_HEADER = "bold #26a69a"
C_FILE = "#3fb8a8"
C_TRACKS = "#4ec94e"
C_BAR_FILL = "#ff8700"
C_BAR_BACK = "#5c3a1e"
C_BAR_DONE = "#00d000"
C_BAR_FAIL = "#d03030"
C_TIME = "#b48ead"
C_HINT = "grey62"
BAR_WIDTH = 15
STATUS_STYLE = {
    "Waiting": "grey50",
    "Opening": "#ffd75f",
    "Downloading": "#ff8700",
    "Retrying": "#ffd75f",
    "Partial": "yellow",
    "Cancelled": "grey50",
    "Converting": "cyan",
    "Done": "#3cc43c",
    "Skipped": "#3fb8a8",
    "No subs": "grey62",
    "Failed": "#ff5f5f",
}
FINISHED_STATUSES = ("Done", "Skipped", "Partial", "No subs", "Failed", "Cancelled")

VIDEO_ID_IN_URL_RE = re.compile(
    r"/v_show/id_([A-Za-z0-9_+\-/=]+?)(?:\.html|$|[/?#])", re.IGNORECASE
)
ENCODED_VIDEO_ID_RE = re.compile(r"^X[A-Za-z0-9_+\-/=]{8,}$")
WETV_PLAY_RE = re.compile(
    r"/(?:(?P<locale>[a-z]{2}(?:-[a-z]{2})?)/)?play/(?P<cid>[a-z0-9]{10,20})(?:-[^/?#]*)?(?:/(?P<vid>[a-z0-9]{9,16})(?:-[^/?#]*)?)?",
    re.IGNORECASE,
)
BILIBILI_PLAY_RE = re.compile(
    r"/(?:(?P<locale>[a-z]{2}(?:-[a-z]{2})?)/)?play/(?P<season_id>\d+)(?:/(?P<ep_id>\d+))?",
    re.IGNORECASE,
)
NEXT_F_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)')
VIDEO_URL_RE = re.compile(
    r"""(?P<url>(?:https?:)?//(?:www\.|m\.|v\.)?youku\.(?:tv|com)/(?:v/)?v_show/id_[^"'<>\\\s]+?\.html(?:\?[^"'<>\\\s]*)?)""",
    re.IGNORECASE,
)
RELATIVE_VIDEO_URL_RE = re.compile(
    r"""(?P<url>/(?:v/)?v_show/id_[^"'<>\\\s]+?\.html(?:\?[^"'<>\\\s]*)?)""",
    re.IGNORECASE,
)

EXTRA_TITLE_RE = re.compile(
    r"(?:\b(?:trailer|preview|bts|highlight|highlights|clip|clips|teaser|promo|ost|mv|making)\b"
    r"|预告|花絮|看点|彩蛋|片花|特辑|纯享|专访|周边|盘点|混剪|宣传片)",
    re.IGNORECASE,
)
NON_EPISODE_SECTION_RE = re.compile(
    r"(?:\b(?:clips?|bts|trailers?|previews?|highlights?|extras?|recommend(?:ed)?)\b"
    r"|简介|花絮|预告|看点|彩蛋|片花|特辑|周边|推荐|猜你喜欢)",
    re.IGNORECASE,
)

EPISODE_EXPLICIT_PATTERNS = [
    re.compile(r"\b(?:episode|ep|e)\s*0*(\d{1,4})\b", re.IGNORECASE),
    re.compile(r"\u7b2c\s*0*(\d{1,4})\s*[\u96c6\u8bdd\u8a71\u671f]", re.IGNORECASE),
]
BARE_TRAILING_EP_RE = re.compile(r"(?:^|[\s\-_#:])0*(\d{1,4})\s*$")
YEAR_TOKEN_RE = re.compile(r"\b(?:19|20)\d{2}\b")

TITLE_CLEANERS = [
    re.compile(r"\s*[-_|]\s*Watch\s+online.*$", re.IGNORECASE),
    re.compile(r"\s*[-_|]\s*YOUKU.*$", re.IGNORECASE),
    re.compile(r"\s*\|\s*(?:WeTV|iflix).*$", re.IGNORECASE),
    re.compile(r"\s*EP\s*\d+\s*Watch\s+.*$", re.IGNORECASE),
    re.compile(r"\s*\u7b2c\s*\d+\s*[\u96c6\u8bdd\u8a71\u671f].*$"),
    re.compile(r"\s*(?:Episode|EP)\s*\d+.*$", re.IGNORECASE),
    re.compile(r"\s+0*\d{1,3}\s*$"),
]

DISCOVERY_RESPONSE_KEYWORDS = (
    "episode",
    "episodelist",
    "episodeTotal",
    "episodeLast",
    "anthology",
    "JUMP_TO_VIDEO",
    "v_show",
)

FONT_DIRECT_URLS = {
    "harmonyos sans": [
        "https://developer.huawei.com/images/download/general/HarmonyOS-Sans.zip",
        "https://cdn.jsdelivr.net/npm/harmonyos-sans@1.0.0/HarmonyOS%20Sans.zip",
    ],
}

# Normalized font key -> canonical Google Fonts family name
GOOGLE_FONT_ALIASES = {
    "montserrat": "Montserrat",
    "noto sans": "Noto Sans",
    "noto sans sc": "Noto Sans SC",
    "noto sans s chinese": "Noto Sans SC",
    "noto sans sc regular": "Noto Sans SC",
    "noto sans cjk sc": "Noto Sans SC",
    "source han sans sc": "Noto Sans SC",
    " source han sans cn": "Noto Sans SC",
    "思源黑体": "Noto Sans SC",
    "思源黑体 cn": "Noto Sans SC",
    "noto sans tc": "Noto Sans TC",
    "noto sans t chinese": "Noto Sans TC",
    "noto sans cjk tc": "Noto Sans TC",
    "noto sans thai": "Noto Sans Thai",
    "noto sans viet": "Noto Sans",
    "noto sans jp": "Noto Sans JP",
    "noto sans kr": "Noto Sans KR",
    "roboto": "Roboto",
    "open sans": "Open Sans",
    "poppins": "Poppins",
}

LANG_ALIASES = {
    "eng": "en",
    "english": "en",
    "zh": "chs",
    "zh-cn": "chs",
    "zh-hans": "chs",
    "sc": "chs",
    "cn": "chs",
    "zh-tw": "cht",
    "zh-hk": "cht",
    "zh-hant": "cht",
    "tc": "cht",
    "jpn": "ja",
    "jp": "ja",
    "kor": "kr",
    "ko": "kr",
    "spa": "es",
    "por": "po",
    "pt": "po",
    "tha": "th",
    "ind": "id",
    "vie": "vi",
    "msa": "ms",
    "may": "ms",
    "ara": "ar",
    "arabic": "ar",
}

console = Console(highlight=False)


def log(msg: str) -> None:
    console.print(msg)


# ---------------------------------------------------------------- models
@dataclass(frozen=True)
class Episode:
    number: int
    video_id: str
    url: str
    label: str
    vip: bool = False
    platform: str = "youku"

    def filename(
        self, pad: int = 2, lang_suffix: str | None = None, ext: str = "ass"
    ) -> str:
        stem = f"EP{self.number:0{pad}d}"
        if lang_suffix:
            return f"{stem}.{lang_suffix}.{ext}"
        return f"{stem}.{ext}"


@dataclass
class SubtitleTrack:
    code: str
    name: str
    url: str
    auto_translation: bool = False
    is_default: bool = False
    ext: str = "ass"
    is_m3u8: bool = False
    body_bytes: bytes | None = None


@dataclass
class EpisodeJob:
    episode: Episode
    status: str = "Waiting"
    progress: float = 0.0
    tracks_display: str = "..."
    saved_files: list[Path] = field(default_factory=list)
    error: str = ""
    started: float | None = None
    ended: float | None = None
    checks: dict = field(default_factory=dict)


@dataclass
class DiscoveryResult:
    series_title: str
    episodes: list[Episode]
    platform: str = "youku"
    show_id: str | None = None
    expected_count: int | None = None
    available_count: int | None = None
    sources: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- utilities
def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def sanitize_filename(value: str, fallback: str = "Series", max_len: int = 80) -> str:
    value = normalize_space(value)
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value)
    value = value.strip(" ._")
    if len(value) > max_len:
        value = value[:max_len].rstrip(" ._")
    stem_upper = Path(value).stem.upper() if value else ""
    if stem_upper in WINDOWS_RESERVED_NAMES:
        value = f"_{value}"
    return value or fallback


def extract_video_id(url: str) -> str | None:
    match = VIDEO_ID_IN_URL_RE.search(url or "")
    return match.group(1) if match else None


def clean_input_url(raw_url: str) -> str:
    return (raw_url or "").strip().strip("\"'").rstrip("|").strip()


def extract_wetv_ids(url: str) -> tuple[str, str | None, str] | None:
    """Return (cid, vid_or_None, locale) for a WeTV / iflix play URL."""
    parsed = urlparse(clean_input_url(url))
    host = (parsed.hostname or "").lower()
    if not host_matches(host, "wetv.vip", "iflix.com"):
        return None
    m = WETV_PLAY_RE.search(parsed.path)
    if not m:
        return None
    locale = (m.group("locale") or "en").lower()
    return m.group("cid"), m.group("vid"), locale


def extract_bilibili_ids(url: str) -> tuple[str, str | None, str] | None:
    """Return (season_id, ep_id_or_None, locale) for a Bilibili.tv play URL."""
    parsed = urlparse(clean_input_url(url))
    host = (parsed.hostname or "").lower()
    if not host_matches(host, "bilibili.tv", "biliintl.com"):
        return None
    m = BILIBILI_PLAY_RE.search(parsed.path)
    if not m:
        return None
    locale = (m.group("locale") or "en").lower()
    return m.group("season_id"), m.group("ep_id"), locale


def detect_platform(url: str) -> str | None:
    url = clean_input_url(url)
    if is_youku_episode_url(url):
        return "youku"
    if extract_wetv_ids(url) is not None:
        return "wetv"
    if extract_bilibili_ids(url) is not None:
        return "bilibili"
    return None


def normalize_youku_episode_url(url: str) -> str:
    vid = extract_video_id(url)
    if not vid:
        return url
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    suffix = f"?s={quote(query['s'][0])}" if query.get("s") else ""
    return f"https://www.youku.tv/v/v_show/id_{vid}.html{suffix}"


def normalize_episode_url(url: str) -> str:
    url = clean_input_url(url)
    plat = detect_platform(url)
    if plat == "youku":
        return normalize_youku_episode_url(url)
    if plat == "wetv":
        ids = extract_wetv_ids(url)
        if ids:
            cid, vid, locale = ids
            return f"https://wetv.vip/{locale}/play/{cid}" + (f"/{vid}" if vid else "")
    if plat == "bilibili":
        ids = extract_bilibili_ids(url)
        if ids:
            season_id, ep_id, locale = ids
            return f"https://www.bilibili.tv/{locale}/play/{season_id}" + (
                f"/{ep_id}" if ep_id else ""
            )
    return url


def is_youku_episode_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return (
        host_matches(host, "youku.tv", "youku.com")
        and extract_video_id(url) is not None
    )


def is_ass_subtitle_url(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    return host_matches(
        host, "ykimg.com", "alicdn.com"
    ) and parsed.path.lower().endswith(".ass")


def ensure_https(url: str) -> str:
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://"):
        return "https://" + url[7:]
    return url


def decode_subtitle(data: bytes) -> str:
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "gb18030", "cp1252", "latin-1"):
        with contextlib.suppress(UnicodeError):
            return data.decode(encoding)
    raise ValueError("Unsupported subtitle encoding")


def is_valid_ass_bytes(data):
    return is_valid_subtitle_bytes(data, "ass")


def is_valid_subtitle_bytes(data, ext):
    try:
        return bool(read_cues(data, ext.lower().lstrip("."))[0])
    except (ValueError, TypeError, IndexError, OverflowError, KeyError):
        return False


def is_valid_subtitle_file(path):
    try:
        return (
            path.is_file()
            and path.stat().st_size <= MAX_BYTES
            and is_valid_subtitle_bytes(path.read_bytes(), path.suffix)
        )
    except OSError:
        return False


def is_valid_ass_file(path):
    return is_valid_subtitle_file(path)


def create_http_session(user_agent: str) -> requests.Session:
    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=16, pool_maxsize=24)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
        }
    )
    return session


def session_get(
    session: requests.Session,
    url: str,
    *,
    timeout: float | None = None,
    referer: str | None = None,
    stream: bool = False,
    extra_headers: dict[str, str] | None = None,
) -> requests.Response:
    headers = {}
    if referer:
        headers["Referer"] = referer
    if extra_headers:
        headers.update(extra_headers)
    resp = session.get(
        checked_url(url),
        headers=headers or None,
        timeout=timeout or REQUEST_TIMEOUT,
        stream=stream,
    )
    resp.raise_for_status()
    return resp


# ---------------------------------------------------------------- discovery
def try_json_loads(value: str) -> object | None:
    value = html.unescape(value.strip())
    if not value or value[0] not in "[{":
        return None
    with contextlib.suppress(json.JSONDecodeError, TypeError):
        return json.loads(value)
    return None


def extract_jsonp_or_json(text: str) -> object | None:
    parsed = try_json_loads(text)
    if parsed is not None:
        return parsed
    start = text.find("{")
    end = text.rfind("}")
    if 0 <= start < end:
        return try_json_loads(text[start : end + 1])
    return None


def extract_balanced_json_after_marker(text: str, marker: str) -> object | None:
    pos = text.find(marker)
    if pos < 0:
        return None
    start = text.find("{", pos + len(marker))
    if start < 0:
        return None

    depth = 0
    in_string = False
    esc = False
    for index in range(start, len(text)):
        ch = text[index]
        if in_string:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return try_json_loads(text[start : index + 1])
    return None


def extract_embedded_json_objects(page_html: str) -> list[object]:
    objects: list[object] = []
    for marker in (
        "window.__INITIAL_DATA__",
        "window.__PAGE_CONF__",
        "window.PageConfig",
        "playerConfig",
    ):
        parsed = extract_balanced_json_after_marker(page_html, marker)
        if parsed is not None:
            objects.append(parsed)

    soup = BeautifulSoup(page_html, "html.parser")
    for script in soup.find_all("script"):
        script_type = (script.get("type") or "").lower()
        text = script.string or script.get_text("", strip=False)
        if "json" in script_type:
            parsed = try_json_loads(text)
            if parsed is not None:
                objects.append(parsed)
    return objects


def walk_json_values(value: object, seen: set[int] | None = None) -> Iterable[object]:
    if seen is None:
        seen = set()
    if isinstance(value, (dict, list)):
        oid = id(value)
        if oid in seen:
            return
        seen.add(oid)

    yield value

    if isinstance(value, dict):
        for child in value.values():
            yield from walk_json_values(child, seen)
    elif isinstance(value, list):
        for child in value:
            yield from walk_json_values(child, seen)
    elif isinstance(value, str) and len(value) > 2 and value[0] in "[{":
        parsed = try_json_loads(value)
        if parsed is not None:
            yield from walk_json_values(parsed, seen)


def extract_series_title(
    soup: BeautifulSoup, json_objects: Iterable[object], fallback_url: str
) -> str:
    # 1. Exact showName from Youku INITIAL_DATA JSON (cleanest, avoids duplicated <title>)
    for root in json_objects:
        for obj in walk_json_values(root):
            if isinstance(obj, dict):
                show_name = obj.get("showName")
                if isinstance(show_name, str) and normalize_space(show_name):
                    return sanitize_filename(show_name)

    # 2. Fallback to HTML meta / title tags
    selectors = [
        ('meta[property="og:title"]', "content"),
        ('meta[name="twitter:title"]', "content"),
        ('meta[name="title"]', "content"),
        ("h1", None),
        ("title", None),
    ]
    for selector, attr in selectors:
        tag = soup.select_one(selector)
        if not tag:
            continue
        raw = tag.get(attr, "") if attr else tag.get_text(" ", strip=True)
        cleaned = html.unescape(normalize_space(raw))
        for cleaner in TITLE_CLEANERS:
            cleaned = cleaner.sub("", cleaned)
        cleaned = normalize_space(cleaned)
        # Collapse accidental "TitleTitle" duplication in Youku <title>
        half = len(cleaned) // 2
        if half >= 3 and len(cleaned) % 2 == 0 and cleaned[:half] == cleaned[half:]:
            cleaned = cleaned[:half]
        if cleaned:
            return sanitize_filename(cleaned)

    vid = extract_video_id(fallback_url)
    return sanitize_filename(vid or "Youku Series")


def extract_show_id(json_objects: Iterable[object], episode_url: str) -> str | None:
    parsed = urlparse(episode_url)
    qs = parse_qs(parsed.query)
    if qs.get("s"):
        return str(qs["s"][0])
    for root in json_objects:
        if (
            isinstance(root, dict)
            and isinstance(root.get("showId"), str)
            and root["showId"]
        ):
            return root["showId"]
    for root in json_objects:
        for obj in walk_json_values(root):
            if (
                isinstance(obj, dict)
                and isinstance(obj.get("showId"), str)
                and obj.get("showName")
            ):
                return obj["showId"]
    return None


def find_episode_counts(
    json_objects: Iterable[object],
    page_html: str = "",
    *,
    target_show_id: str | None = None,
    target_vid: str | None = None,
) -> tuple[int | None, int | None]:
    # Never match generic "total" or sidebar recommendation cards from other shows.
    scoped_exp: list[int] = []
    scoped_avail: list[int] = []
    fallback_exp: list[int] = []
    fallback_avail: list[int] = []

    for root in json_objects:
        for obj in walk_json_values(root):
            if not isinstance(obj, dict):
                continue
            obj_show = str(obj.get("showId") or "")
            obj_vid = str(obj.get("videoId") or "")
            if target_show_id and obj_show and obj_show != target_show_id:
                continue
            is_scoped = bool(
                (target_show_id and obj_show == target_show_id)
                or (target_vid and obj_vid == target_vid)
                or obj.get("showName")
            )
            exp_bucket = scoped_exp if is_scoped else fallback_exp
            avail_bucket = scoped_avail if is_scoped else fallback_avail

            for key in ("episodeTotal", "totalEpisode", "episodeCount"):
                raw = obj.get(key)
                if isinstance(raw, int) and 0 < raw < 5000:
                    exp_bucket.append(raw)
                elif isinstance(raw, str) and raw.isdigit() and 0 < int(raw) < 5000:
                    exp_bucket.append(int(raw))
            for key in ("episodeLast", "lastEpisode", "latestEpisode"):
                raw = obj.get(key)
                if isinstance(raw, int) and 0 < raw < 5000:
                    avail_bucket.append(raw)
                elif isinstance(raw, str) and raw.isdigit() and 0 < int(raw) < 5000:
                    avail_bucket.append(int(raw))

    if not scoped_exp and page_html:
        for match in re.finditer(
            r"\b(?:episodeTotal|totalEpisode)\b['\"]?\s*[:=]\s*['\"]?(\d{1,4})",
            page_html,
        ):
            val = int(match.group(1))
            if 0 < val < 5000:
                fallback_exp.append(val)
    if not scoped_avail and page_html:
        for match in re.finditer(
            r"\b(?:episodeLast|lastEpisode|latestEpisode)\b['\"]?\s*[:=]\s*['\"]?(\d{1,4})",
            page_html,
        ):
            val = int(match.group(1))
            if 0 < val < 5000:
                fallback_avail.append(val)

    exp_pool = scoped_exp or fallback_exp
    avail_pool = scoped_avail or fallback_avail
    expected = max(exp_pool) if exp_pool else None
    available = max(avail_pool) if avail_pool else None
    return expected, available


def extract_episode_number_from_label(label: str) -> int | None:
    cleaned = html.unescape(normalize_space(label))
    if not cleaned or EXTRA_TITLE_RE.search(cleaned):
        return None
    # Strip "VIP" badge text on Youku tiles ("VIP 4" -> "4")
    cleaned = re.sub(r"\bVIP\b", " ", cleaned, flags=re.IGNORECASE)
    cleaned = normalize_space(cleaned)
    if cleaned.isdigit():
        num = int(cleaned)
        return num if 0 < num < 5000 else None

    for pattern in EPISODE_EXPLICIT_PATTERNS:
        match = pattern.search(cleaned)
        if match:
            num = int(match.group(1))
            if 0 < num < 5000:
                return num

    # Remove 4-digit years ("Love 2024 05" -> "Love 05") before trailing-number check
    without_years = normalize_space(YEAR_TOKEN_RE.sub("", cleaned))
    match = BARE_TRAILING_EP_RE.search(without_years)
    if match:
        num = int(match.group(1))
        if 0 < num < 5000:
            return num
    return None


@dataclass
class _RawCandidate:
    video_id: str
    url: str
    label: str
    number: int | None
    vip: bool = False
    priority: int = (
        0  # higher = more authoritative (JSON stage > rendered tile > anchor)
    )


def collect_json_candidates(
    node: object,
    in_non_ep_section: bool = False,
    target_show_id: str | None = None,
) -> list[_RawCandidate]:
    found: list[_RawCandidate] = []
    seen: set[int] = set()

    def visit(obj: object, skip_section: bool) -> None:
        if isinstance(obj, (dict, list)):
            oid = id(obj)
            if oid in seen:
                return
            seen.add(oid)

        if isinstance(obj, dict):
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
            sec_title = str(data.get("title") or obj.get("title") or "")
            has_children = isinstance(obj.get("nodes"), list)
            if has_children and sec_title and NON_EPISODE_SECTION_RE.search(sec_title):
                skip_section = True

            if not skip_section:
                cand = _candidate_from_dict(obj, target_show_id=target_show_id)
                if cand is not None:
                    found.append(cand)

            for key, val in obj.items():
                if key in ("i18n", "pageConf"):
                    continue
                visit(val, skip_section)
        elif isinstance(obj, list):
            for item in obj:
                visit(item, skip_section)
        elif isinstance(obj, str) and len(obj) > 2 and obj[0] in "[{":
            parsed = try_json_loads(obj)
            if parsed is not None:
                visit(parsed, skip_section)

    visit(node, in_non_ep_section)
    return found


def _candidate_from_dict(
    item: dict, *, target_show_id: str | None = None
) -> _RawCandidate | None:
    if item.get("type") in (10023, 10026):
        return None
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    video_type = str(data.get("videoType") or item.get("videoType") or "").strip()
    if video_type and video_type not in {"正片", "feature", "main"}:
        return None

    action = (
        data.get("action")
        if isinstance(data.get("action"), dict)
        else item.get("action")
    )
    action = action if isinstance(action, dict) else {}
    action_type = str(action.get("type") or "")
    if action_type and action_type != "JUMP_TO_VIDEO":
        return None

    raw_vid = ""
    if isinstance(action.get("value"), str) and ENCODED_VIDEO_ID_RE.match(
        action["value"]
    ):
        raw_vid = action["value"]
    if not raw_vid:
        for key in ("videoId", "encodeVid", "encodedVideoId", "vid"):
            val = data.get(key, item.get(key))
            if isinstance(val, str) and ENCODED_VIDEO_ID_RE.match(val):
                raw_vid = val
                break

    raw_url = ""
    for key in ("url", "href", "link", "playUrl"):
        val = data.get(key, item.get(key))
        if isinstance(val, str) and extract_video_id(val):
            raw_url = val
            break

    if not raw_vid and raw_url:
        raw_vid = extract_video_id(raw_url) or ""
    if not raw_vid:
        return None

    title_text = normalize_space(
        str(
            data.get("title")
            or data.get("videoTitle")
            or data.get("displayName")
            or item.get("title")
            or ""
        )
    )
    subtitle_text = normalize_space(str(data.get("subtitle") or ""))
    if EXTRA_TITLE_RE.search(title_text) or EXTRA_TITLE_RE.search(subtitle_text):
        return None

    # Explicit numeric stage/episode field from Youku JSON is authoritative!
    explicit_num: int | None = None
    for key in ("stage", "episodeNumber", "seq"):
        val = data.get(key, item.get(key))
        if isinstance(val, int) and 0 < val < 5000:
            explicit_num = val
            break
        if isinstance(val, str) and val.isdigit() and 0 < int(val) < 5000:
            explicit_num = int(val)
            break

    inferred_num = explicit_num or extract_episode_number_from_label(title_text)
    if inferred_num is None:
        return None

    extra = (
        action.get("extra")
        if isinstance(action.get("extra"), dict)
        else data.get("extra")
    )
    extra = extra if isinstance(extra, dict) else {}
    show_id = extra.get("showId") or data.get("showId") or item.get("showId")
    if target_show_id and show_id and str(show_id) != target_show_id:
        return None
    url = normalize_youku_episode_url(
        urljoin("https://www.youku.tv/", html.unescape(raw_url))
        if raw_url
        else f"https://www.youku.tv/v/v_show/id_{raw_vid}.html"
        + (f"?s={quote(str(show_id))}" if show_id else "")
    )
    vip = bool(
        data.get("paid")
        or item.get("paid")
        or "vip" in str(data.get("mark") or "").lower()
    )
    prio = 3 if explicit_num is not None else 2
    return _RawCandidate(
        video_id=raw_vid,
        url=url,
        label=title_text or f"Episode {inferred_num}",
        number=inferred_num,
        vip=vip,
        priority=prio,
    )


def collect_anchor_candidates(
    soup: BeautifulSoup, base_url: str
) -> list[_RawCandidate]:
    out: list[_RawCandidate] = []
    for anchor in soup.find_all("a", href=True):
        href = html.unescape(anchor.get("href", "")).strip()
        full = urljoin(base_url, href)
        vid = extract_video_id(full)
        if not vid or not is_youku_episode_url(full):
            continue
        text = normalize_space(
            anchor.get_text(" ", strip=True) or anchor.get("title", "")
        )
        if EXTRA_TITLE_RE.search(text):
            continue
        num = extract_episode_number_from_label(text)
        if num is None:
            continue
        vip = bool(re.search(r"\bVIP\b", text, re.IGNORECASE))
        out.append(
            _RawCandidate(
                video_id=vid,
                url=normalize_youku_episode_url(full),
                label=text,
                number=num,
                vip=vip,
                priority=1,
            )
        )
    return out


def merge_candidates(
    candidates: Iterable[_RawCandidate], seed_url: str
) -> list[Episode]:
    by_vid: dict[str, _RawCandidate] = {}
    for cand in candidates:
        existing = by_vid.get(cand.video_id)
        if existing is None or (cand.priority, cand.number is not None) > (
            existing.priority,
            existing.number is not None,
        ):
            by_vid[cand.video_id] = cand
        elif existing is not None:
            if cand.vip and not existing.vip:
                existing.vip = True
            if cand.label and not existing.label:
                existing.label = cand.label

    # Deduplicate by episode number without domino-shifting subsequent episodes!
    by_number: dict[int, _RawCandidate] = {}
    unnumbered: list[_RawCandidate] = []
    for cand in by_vid.values():
        if cand.number is None:
            unnumbered.append(cand)
            continue
        prev = by_number.get(cand.number)
        if prev is None or cand.priority > prev.priority:
            by_number[cand.number] = cand

    next_free = 1
    for cand in unnumbered:
        while next_free in by_number:
            next_free += 1
        cand.number = next_free
        by_number[next_free] = cand

    episodes = [
        Episode(
            number=num,
            video_id=cand.video_id,
            url=cand.url,
            label=cand.label or f"Episode {num}",
            vip=cand.vip,
        )
        for num, cand in sorted(by_number.items())
    ]
    return episodes


def discover_series_from_html(page_html: str, episode_url: str) -> DiscoveryResult:
    soup = BeautifulSoup(page_html, "html.parser")
    embedded_json = extract_embedded_json_objects(page_html)
    show_id = extract_show_id(embedded_json, episode_url)
    target_vid = extract_video_id(episode_url)
    series_title = extract_series_title(soup, embedded_json, episode_url)
    expected_count, available_count = find_episode_counts(
        embedded_json, page_html, target_show_id=show_id, target_vid=target_vid
    )

    raw_candidates: list[_RawCandidate] = []
    for root in embedded_json:
        raw_candidates.extend(collect_json_candidates(root, target_show_id=show_id))
    raw_candidates.extend(collect_anchor_candidates(soup, episode_url))

    episodes = merge_candidates(raw_candidates, episode_url)
    return DiscoveryResult(
        series_title=series_title,
        episodes=episodes,
        platform="youku",
        show_id=show_id,
        expected_count=expected_count,
        available_count=available_count,
        sources=["html", "embedded-json"],
    )


def discover_wetv_series(
    session: requests.Session, page_html: str, episode_url: str
) -> DiscoveryResult:
    ids = extract_wetv_ids(episode_url)
    cid = ids[0] if ids else ""
    locale = ids[2] if ids else "en"

    rsc_props: dict | None = None
    for match in NEXT_F_PUSH_RE.finditer(page_html):
        with contextlib.suppress(Exception):
            chunk = json.loads(match.group(1))
            if '"episodes":[' in chunk and '"album":{' in chunk:
                payload = json.loads(chunk.split(":", 1)[1])
                if (
                    isinstance(payload, list)
                    and len(payload) >= 4
                    and isinstance(payload[3], dict)
                ):
                    rsc_props = payload[3]
                    break

    soup = BeautifulSoup(page_html, "html.parser")
    album = (rsc_props or {}).get("album")
    album = album if isinstance(album, dict) else {}
    cid = str((rsc_props or {}).get("cid") or album.get("cid") or cid)
    locale = str((rsc_props or {}).get("locale") or locale or "en")

    raw_title = str(album.get("title") or "").strip()
    series_title = (
        sanitize_filename(raw_title)
        if raw_title
        else extract_series_title(soup, [], episode_url)
    )

    def _to_int(v: object) -> int | None:
        if isinstance(v, int) and 0 < v < 5000:
            return v
        if isinstance(v, str) and v.strip().isdigit() and 0 < int(v.strip()) < 5000:
            return int(v.strip())
        return None

    expected_count = _to_int(album.get("episode_all"))
    available_count = _to_int(album.get("episode_updated"))

    raw_items: list[dict] = []
    if rsc_props and isinstance(rsc_props.get("episodes"), list):
        raw_items.extend(it for it in rsc_props["episodes"] if isinstance(it, dict))
    sources = ["wetv-rsc"]

    pending = bool((rsc_props or {}).get("episodesPending")) or (
        expected_count is not None and len(raw_items) < expected_count
    )
    if cid and (pending or not raw_items):
        seen_ids = {str(it.get("id") or "") for it in raw_items}
        for page_num in range(1 if len(raw_items) < 50 else 2, 101):
            api_url = f"https://wetv.vip/api/getVideoInfoListByCid?cid={quote(cid)}&type=episode&size=50&page={page_num}"
            try:
                api_resp = session_get(
                    session, api_url, timeout=REQUEST_TIMEOUT, referer=episode_url
                )
                page_items = ((api_resp.json().get("data") or {}).get("data")) or []
            except (requests.RequestException, ValueError, AttributeError) as exc:
                raise RuntimeError(
                    f"Episode list page {page_num} failed: {safe_error(exc)}"
                ) from exc
            if not isinstance(page_items, list) or not page_items:
                break
            added = 0
            for it in page_items:
                if isinstance(it, dict):
                    vid = str(it.get("id") or "")
                    if vid and vid not in seen_ids:
                        seen_ids.add(vid)
                        raw_items.append(it)
                        added += 1
            if added:
                if "wetv-api" not in sources:
                    sources.append("wetv-api")
            if (
                added == 0
                or len(page_items) < 50
                or (expected_count and len(raw_items) >= expected_count)
            ):
                break

    by_number: dict[int, Episode] = {}
    for item in raw_items:
        if item.get("is_trailer"):
            continue
        vid = str(item.get("id") or "").strip()
        if not vid:
            continue
        title = normalize_space(str(item.get("title") or ""))
        # Remove series title before checking trailer keywords so show names don't false-trigger
        short_title = title.replace(series_title, "").strip(" :-_")
        if EXTRA_TITLE_RE.search(short_title):
            continue
        ep_str = str(item.get("episode") or item.get("man_episode") or "").strip()
        num = (
            int(ep_str)
            if ep_str.isdigit() and int(ep_str) > 0
            else extract_episode_number_from_label(short_title or title)
        )
        if not num:
            continue
        pay = item.get("default_pay_status", item.get("pay_status", 0))
        vip = isinstance(pay, int) and pay not in (0, 8)
        ep_url = f"https://wetv.vip/{locale}/play/{cid}/{vid}"
        by_number.setdefault(
            num,
            Episode(
                number=num,
                video_id=vid,
                url=ep_url,
                label=title or f"Episode {num}",
                vip=vip,
                platform="wetv",
            ),
        )

    episodes = [by_number[n] for n in sorted(by_number)]
    return DiscoveryResult(
        series_title=series_title,
        episodes=episodes,
        platform="wetv",
        show_id=cid or None,
        expected_count=expected_count,
        available_count=available_count or (len(episodes) if episodes else None),
        sources=sources,
    )


BILI_GATEWAY_HEADERS = {
    "Origin": "https://www.bilibili.tv",
    "Referer": "https://www.bilibili.tv/",
}


def discover_bilibili_series(
    session: requests.Session, episode_url: str
) -> DiscoveryResult:
    ids = extract_bilibili_ids(episode_url)
    if not ids:
        raise RuntimeError("Invalid Bilibili.tv play URL.")
    season_id, _, locale = ids

    info_url = f"https://api.bilibili.tv/intl/gateway/web/v2/ogv/play/season_info?s_locale=en_US&platform=web&season_id={season_id}"
    eps_url = f"https://api.bilibili.tv/intl/gateway/web/v2/ogv/play/episodes?s_locale=en_US&platform=web&season_id={season_id}"

    series_title = f"Bilibili_{season_id}"
    with contextlib.suppress(Exception):
        info_data = session_get(
            session,
            info_url,
            timeout=REQUEST_TIMEOUT,
            extra_headers=BILI_GATEWAY_HEADERS,
        ).json()
        season = (info_data.get("data") or {}).get("season") or {}
        raw_title = str(season.get("title") or season.get("origin_name") or "").strip()
        if raw_title:
            series_title = sanitize_filename(raw_title)

    eps_resp = session_get(
        session, eps_url, timeout=REQUEST_TIMEOUT, extra_headers=BILI_GATEWAY_HEADERS
    ).json()
    if not isinstance(eps_resp, dict) or eps_resp.get("code") != 0:
        raise RuntimeError("Bilibili episode discovery failed")
    sections = ((eps_resp.get("data") or {}).get("sections")) or []

    by_number: dict[int, Episode] = {}
    fallback_seq = 1
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        sec_title = normalize_space(str(sec.get("title") or ""))
        if sec_title and (
            NON_EPISODE_SECTION_RE.search(sec_title)
            or sec_title.lower() in {"pv", "op", "ed"}
        ):
            continue
        for item in sec.get("episodes") or []:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("episode_id") or "").strip()
            if not eid:
                continue
            short_t = normalize_space(
                str(item.get("short_title_display") or item.get("title_display") or "")
            )
            long_t = normalize_space(str(item.get("long_title_display") or ""))
            if (
                short_t.upper().startswith("PV")
                or EXTRA_TITLE_RE.search(short_t)
                or EXTRA_TITLE_RE.search(long_t)
            ):
                continue
            num = extract_episode_number_from_label(short_t)
            if num is None:
                num = fallback_seq
            fallback_seq = max(fallback_seq, num + 1)
            vip = bool(item.get("limit")) or bool(item.get("corner_mark"))
            label = (
                f"{short_t} - {long_t}"
                if (short_t and long_t)
                else (short_t or long_t or f"E{num}")
            )
            by_number.setdefault(
                num,
                Episode(
                    number=num,
                    video_id=eid,
                    url=f"https://www.bilibili.tv/{locale}/play/{season_id}/{eid}",
                    label=label,
                    vip=vip,
                    platform="bilibili",
                ),
            )

    episodes = [by_number[n] for n in sorted(by_number)]
    count = len(episodes) if episodes else None
    return DiscoveryResult(
        series_title=series_title,
        episodes=episodes,
        platform="bilibili",
        show_id=season_id,
        expected_count=count,
        available_count=count,
        sources=["bilibili-gateway-api"],
    )


def discovery_is_complete(discovery: DiscoveryResult) -> bool:
    target = discovery.available_count or discovery.expected_count
    if not target:
        return len(discovery.episodes) > 1
    return len(discovery.episodes) >= target


async def discover_series_with_playwright(
    context,
    episode_url: str,
    existing: DiscoveryResult,
    *,
    timeout_seconds: int = 25,
) -> DiscoveryResult:
    page = await context.new_page()
    captured_json: list[object] = []
    rendered_candidates: list[_RawCandidate] = []
    pending_tasks: set[asyncio.Task] = set()

    async def route_handler(route) -> None:
        if route.request.resource_type in {"image", "font", "media"}:
            await route.abort()
            return
        await route.fallback()

    from playwright.async_api import Error as PlaywrightError

    with contextlib.suppress(PlaywrightError):
        await page.route("**/*", route_handler)

    async def inspect_response(response) -> None:
        url_low = response.url.lower()
        if response.request.resource_type not in {
            "xhr",
            "fetch",
            "document",
            "script",
        } and not any(kw.lower() in url_low for kw in DISCOVERY_RESPONSE_KEYWORDS):
            return
        try:
            ctype = response.headers.get("content-type", "").lower()
            if (
                "json" not in ctype
                and "javascript" not in ctype
                and not any(kw.lower() in url_low for kw in DISCOVERY_RESPONSE_KEYWORDS)
            ):
                return
            text = await response.text()
            if not text or not any(kw in text for kw in DISCOVERY_RESPONSE_KEYWORDS):
                return
            parsed = extract_jsonp_or_json(text)
            if parsed is None and "__INITIAL_DATA__" in text:
                parsed = extract_balanced_json_after_marker(
                    text, "window.__INITIAL_DATA__"
                )
            if parsed is not None:
                captured_json.append(parsed)
        except Exception as exc:
            LOGGER.debug("Discovery parse: %s", safe_error(exc))

    def track_response(response) -> None:
        task = asyncio.create_task(inspect_response(response))
        pending_tasks.add(task)
        task.add_done_callback(pending_tasks.discard)

    page.on("response", track_response)

    async def harvest_dom_links() -> None:
        with contextlib.suppress(Exception):
            links = await page.locator(
                "a.box-anthology-item, .new-box-anthology-items a[href*='v_show/id_']"
            ).evaluate_all(
                """els => els.map(e => ({
                    href: e.href || e.getAttribute('href') || '',
                    text: (e.innerText || e.textContent || '').trim()
                }))"""
            )
            for link in links:
                href = html.unescape(str(link.get("href") or ""))
                txt = normalize_space(str(link.get("text") or ""))
                vid = extract_video_id(href)
                if not vid or EXTRA_TITLE_RE.search(txt):
                    continue
                num = extract_episode_number_from_label(txt)
                if num is None:
                    continue
                vip = bool(re.search(r"\bVIP\b", txt, re.IGNORECASE))
                rendered_candidates.append(
                    _RawCandidate(
                        video_id=vid,
                        url=normalize_youku_episode_url(href),
                        label=txt,
                        number=num,
                        vip=vip,
                        priority=2,
                    )
                )

    try:
        await page.goto(
            episode_url, wait_until="domcontentloaded", timeout=timeout_seconds * 1000
        )
        with contextlib.suppress(Exception):
            await page.wait_for_selector(
                "a.box-anthology-item, .new-box-anthology-tags", timeout=5000
            )
        await harvest_dom_links()

        # Click paginated range tabs ("1-35", "36-70", ..., "141-168") used on 35+ ep shows
        range_tabs = page.locator(
            ".new-box-anthology-tags > *, [class*='anthology-tags'] > *"
        )
        tab_count = 0
        with contextlib.suppress(Exception):
            tab_count = await range_tabs.count()

        for idx in range(tab_count):
            with contextlib.suppress(Exception):
                tab_txt = normalize_space(await range_tabs.nth(idx).inner_text())
                if tab_txt and not re.search(r"\d+\s*-\s*\d+", tab_txt):
                    continue
                await range_tabs.nth(idx).click(timeout=2500)
                await page.wait_for_timeout(650)
                await harvest_dom_links()

        # Also scroll anthology container in case layout uses virtual scroll instead of tabs
        target = existing.available_count or existing.expected_count
        for _ in range(4):
            if pending_tasks:
                await asyncio.gather(*list(pending_tasks), return_exceptions=True)
            current = _build_merged_from_parts(
                existing, rendered_candidates, captured_json, episode_url
            )
            if target and len(current) >= target:
                break
            with contextlib.suppress(Exception):
                await page.locator(
                    ".anthology-contents-scroll, .new-box-anthology-items"
                ).evaluate_all(
                    """els => els.forEach(el => {
                        el.scrollTop = el.scrollHeight;
                        el.dispatchEvent(new Event('scroll', { bubbles: true }));
                    })"""
                )
            await page.wait_for_timeout(550)
            await harvest_dom_links()
    finally:
        if pending_tasks:
            await asyncio.gather(*list(pending_tasks), return_exceptions=True)
        with contextlib.suppress(Exception):
            await page.close(run_before_unload=False)

    exp, avail = find_episode_counts(
        captured_json,
        target_show_id=existing.show_id,
        target_vid=extract_video_id(episode_url),
    )
    episodes = _build_merged_from_parts(
        existing, rendered_candidates, captured_json, episode_url
    )
    sources = list(
        dict.fromkeys(existing.sources + ["playwright-ups/columbus", "rendered-dom"])
    )
    return DiscoveryResult(
        series_title=existing.series_title,
        episodes=episodes,
        show_id=existing.show_id,
        expected_count=existing.expected_count or exp,
        available_count=existing.available_count or avail,
        sources=sources,
    )


def _build_merged_from_parts(
    existing: DiscoveryResult,
    rendered: list[_RawCandidate],
    captured_json: list[object],
    seed_url: str,
) -> list[Episode]:
    seed = [
        _RawCandidate(
            video_id=ep.video_id,
            url=ep.url,
            label=ep.label,
            number=ep.number,
            vip=ep.vip,
            priority=3,
        )
        for ep in existing.episodes
    ]
    for root in captured_json:
        seed.extend(collect_json_candidates(root, target_show_id=existing.show_id))
    seed.extend(rendered)
    return merge_candidates(seed, seed_url)


# ---------------------------------------------------------------- subtitle capture & download
def normalize_lang_code(code: str) -> str:
    c = code.strip().lower().replace("_", "-")
    return LANG_ALIASES.get(c, c)


def parse_ups_subtitles(payload: object) -> tuple[bool, list[SubtitleTrack]]:
    """Return (recognized manifest, subtitle tracks)."""
    if not isinstance(payload, dict):
        return False, []
    inner = payload.get("data")
    if isinstance(inner, dict) and isinstance(inner.get("data"), dict):
        inner = inner["data"]
    if not isinstance(inner, dict):
        return False, []
    saw_ups = any(k in inner for k in ("subtitle", "ups", "video", "error", "show"))
    if not saw_ups:
        return False, []

    raw_subs = inner.get("subtitle")
    if not isinstance(raw_subs, list) or (not raw_subs and inner.get("error")):
        return False, []

    tracks: list[SubtitleTrack] = []
    seen_urls: set[str] = set()
    for entry in raw_subs:
        if not isinstance(entry, dict):
            continue
        raw_url = str(entry.get("url") or "").strip()
        if not raw_url:
            continue
        url = ensure_https(raw_url)
        if url in seen_urls:
            continue
        seen_urls.add(url)

        codes = entry.get("subtitle_info_code")
        code = ""
        if isinstance(codes, list) and codes:
            code = str(codes[0] or "")
        if not code:
            code = str(entry.get("subtitle_lang") or "sub")
        norm_code = normalize_lang_code(code)

        infos = entry.get("subtitle_info")
        info_name = str(infos[0]) if isinstance(infos, list) and infos else norm_code
        is_default = str(entry.get("subtitle_lang") or "").lower() == "default"
        auto_tr = bool(entry.get("auto_translation"))
        tracks.append(
            SubtitleTrack(
                code=norm_code,
                name=info_name,
                url=url,
                auto_translation=auto_tr,
                is_default=is_default,
                ext="ass",
            )
        )
    return bool(tracks) or not raw_subs, tracks


def parse_wetv_getvinfo(payload: object) -> tuple[bool, list[SubtitleTrack]]:
    """Parse WeTV play.wetv.vip/getvinfo JSONP subtitle manifest (`sfl.fi`).
    Distinguish a missing manifest from an explicit empty track list."""
    if not isinstance(payload, dict):
        return False, []
    saw_vinfo = any(k in payload for k in ("sfl", "vl", "fl"))
    if not saw_vinfo:
        return False, []
    sfl = payload.get("sfl")
    raw_fi = sfl.get("fi") if isinstance(sfl, dict) else None
    if not isinstance(raw_fi, list):
        return False, []

    tracks: list[SubtitleTrack] = []
    seen_urls: set[str] = set()
    for entry in raw_fi:
        if not isinstance(entry, dict):
            continue
        raw_url = str(entry.get("url") or "").strip()
        if not raw_url:
            ui = (entry.get("urlList") or {}).get("ui")
            if isinstance(ui, list) and ui and isinstance(ui[0], dict):
                raw_url = str(ui[0].get("url") or "").strip()
        if not raw_url:
            continue
        url = ensure_https(raw_url)
        if url in seen_urls:
            continue
        seen_urls.add(url)

        raw_code = str(entry.get("lang") or entry.get("name") or "sub")
        norm_code = normalize_lang_code(raw_code)
        name = str(entry.get("name") or norm_code)
        path_low = urlparse(url).path.lower()
        fname_low = str(entry.get("filename") or "").lower()
        is_m3u8 = path_low.endswith(".m3u8")
        if ".srt" in path_low or fname_low.endswith(".srt"):
            ext = "srt"
        elif ".ass" in path_low or fname_low.endswith(".ass"):
            ext = "ass"
        else:
            ext = "vtt"

        auto_tr = "machine" in name.lower() or "auto" in name.lower()
        is_def = bool(entry.get("selected")) or norm_code == "en"
        tracks.append(
            SubtitleTrack(
                code=norm_code,
                name=name,
                url=url,
                auto_translation=auto_tr,
                is_default=is_def,
                ext=ext,
                is_m3u8=is_m3u8,
            )
        )
    return bool(tracks) or not raw_fi, tracks


def fetch_bilibili_tracks(
    session: requests.Session,
    episode: Episode,
    prefer_srt: bool = False,
) -> tuple[bool, list[SubtitleTrack]]:
    """Query Bilibili.tv gateway subtitle API directly over HTTP (no browser needed)."""
    api_url = (
        f"https://api.bilibili.tv/intl/gateway/web/v2/subtitle"
        f"?s_locale=en_US&platform=web&episode_id={quote(episode.video_id)}"
    )
    resp = session_get(
        session, api_url, timeout=REQUEST_TIMEOUT, extra_headers=BILI_GATEWAY_HEADERS
    )
    payload = resp.json()
    if not isinstance(payload, dict):
        raise RuntimeError("Invalid Bilibili response")
    if payload.get("code") != 0:
        raise RuntimeError(
            f"Bilibili subtitle API returned code={payload.get('code')} ({payload.get('message')})"
        )

    data = payload.get("data") or {}
    if not any(isinstance(data.get(k), list) for k in ("video_subtitle", "subtitles")):
        raise RuntimeError("Unrecognized Bilibili manifest")
    by_code: dict[str, SubtitleTrack] = {}

    # 1. Inspect video_subtitle (carries paired .ass and JSON .srt URLs)
    for entry in data.get("video_subtitle") or []:
        if not isinstance(entry, dict):
            continue
        code = normalize_lang_code(
            str(entry.get("lang_key") or entry.get("lang") or "sub")
        )
        name = str(entry.get("lang") or code)
        ass_url = str(((entry.get("ass") or {}).get("url")) or "").strip()
        srt_json_url = str(((entry.get("srt") or {}).get("url")) or "").strip()

        if prefer_srt and srt_json_url:
            chosen_url, ext = ensure_https(srt_json_url), "bili_json"
        elif ass_url:
            chosen_url, ext = ensure_https(ass_url), "ass"
        elif srt_json_url:
            chosen_url, ext = ensure_https(srt_json_url), "bili_json"
        else:
            continue

        if (
            code in by_code
            and not by_code[code].auto_translation
            and entry.get("is_machine")
        ):
            continue
        by_code[code] = SubtitleTrack(
            code=code,
            name=name,
            url=chosen_url,
            auto_translation=bool(entry.get("is_machine")),
            is_default=(code == "en"),
            ext=ext,
        )

    # 2. Merge any extra tracks only listed under `subtitles` (e.g. Arabic .json)
    for entry in data.get("subtitles") or []:
        if not isinstance(entry, dict):
            continue
        code = normalize_lang_code(
            str(entry.get("lang_key") or entry.get("lang") or "sub")
        )
        raw_url = str(entry.get("url") or "").strip()
        if not raw_url:
            continue
        url = ensure_https(raw_url)
        path_low = urlparse(url).path.lower()
        ext = (
            "ass"
            if path_low.endswith(".ass")
            else ("bili_json" if path_low.endswith(".json") else "srt")
        )
        if code in by_code and (
            not by_code[code].auto_translation or entry.get("is_machine")
        ):
            continue
        by_code[code] = SubtitleTrack(
            code=code,
            name=str(entry.get("lang") or code),
            url=url,
            auto_translation=bool(entry.get("is_machine")),
            is_default=(code == "en"),
            ext=ext,
        )

    tracks = list(by_code.values())
    return (len(tracks) == 0), tracks


async def capture_episode_tracks(
    context,
    episode: Episode,
    *,
    timeout_seconds: int = PAGE_TIMEOUT_SECONDS,
) -> tuple[bool, list[SubtitleTrack]]:
    """Open episode tab, intercept player subtitle manifest (Youku UPS or WeTV
    getvinfo) AND direct subtitle responses. Returns (confirmed_empty, tracks)."""
    page = await context.new_page()
    manifest_tracks: list[SubtitleTrack] = []
    direct_tracks: list[SubtitleTrack] = []
    body_by_url: dict[str, bytes] = {}
    saw_manifest = False
    ready = asyncio.Event()
    tasks: set[asyncio.Task] = set()

    async def route_handler(route) -> None:
        req = route.request
        if req.resource_type in {"image", "font", "media"}:
            await route.abort()
            return
        # Abort HLS video .ts segments on WeTV so tabs never waste bandwidth on video bytes
        if ".ts?" in req.url.lower() and "svp_" in req.url.lower():
            await route.abort()
            return
        await route.fallback()

    from playwright.async_api import Error as PlaywrightError

    with contextlib.suppress(PlaywrightError):
        await page.route("**/*", route_handler)

    async def handle_response(response) -> None:
        nonlocal saw_manifest
        url = response.url
        url_low = url.lower()
        try:
            if episode.platform == "youku" and "ups.appinfo.get" in url_low:
                text = await response.text()
                parsed = extract_jsonp_or_json(text)
                is_ups, tracks = parse_ups_subtitles(parsed)
                if is_ups:
                    saw_manifest = True
                    if tracks:
                        manifest_tracks.extend(tracks)
                        ready.set()
                    else:
                        await asyncio.sleep(0.8)
                        ready.set()
            elif episode.platform == "wetv" and "getvinfo" in url_low:
                text = await response.text()
                parsed = extract_jsonp_or_json(text)
                is_vinfo, tracks = parse_wetv_getvinfo(parsed)
                if is_vinfo:
                    saw_manifest = True
                    if tracks:
                        manifest_tracks.extend(tracks)
                        ready.set()
                    else:
                        await asyncio.sleep(0.8)
                        ready.set()
            elif episode.platform == "youku" and is_ass_subtitle_url(url):
                https_url = ensure_https(url)
                with contextlib.suppress(Exception):
                    raw = await response.body()
                    if is_valid_ass_bytes(raw):
                        body_by_url[https_url] = raw
                direct_tracks.append(
                    SubtitleTrack(
                        code="default",
                        name="default",
                        url=https_url,
                        is_default=True,
                        ext="ass",
                        body_bytes=body_by_url.get(https_url),
                    )
                )
                if saw_manifest:
                    ready.set()
                else:
                    await asyncio.sleep(0.6)
                    ready.set()
            elif (
                episode.platform == "wetv"
                and "wetvinfo.com" in url_low
                and (".vtt" in url_low or ".srt" in url_low)
                and ".m3u8" not in url_low
            ):
                https_url = ensure_https(url)
                ext = "srt" if ".srt" in url_low else "vtt"
                with contextlib.suppress(Exception):
                    raw = await response.body()
                    if is_valid_subtitle_bytes(raw, ext):
                        body_by_url[https_url] = raw
                direct_tracks.append(
                    SubtitleTrack(
                        code="default",
                        name="default",
                        url=https_url,
                        is_default=True,
                        ext=ext,
                        body_bytes=body_by_url.get(https_url),
                    )
                )
                if not saw_manifest:
                    await asyncio.sleep(0.8)
                ready.set()
        except Exception as exc:
            LOGGER.debug("Manifest parse: %s", safe_error(exc))

    def on_response(response) -> None:
        t = asyncio.create_task(handle_response(response))
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    page.on("response", on_response)

    goto_task = asyncio.create_task(
        page.goto(
            episode.url, wait_until="domcontentloaded", timeout=timeout_seconds * 1000
        )
    )
    goto_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())

    try:
        await asyncio.wait_for(ready.wait(), timeout=timeout_seconds)
    finally:
        if not goto_task.done():
            goto_task.cancel()
        await asyncio.gather(goto_task, return_exceptions=True)
        page.remove_listener("response", on_response)
        if tasks:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*list(tasks), return_exceptions=True), timeout=2.0
                )
        with contextlib.suppress(Exception):
            await asyncio.wait_for(page.close(run_before_unload=False), timeout=3.0)

    final_tracks = manifest_tracks or direct_tracks
    for tr in final_tracks:
        if tr.body_bytes is None and tr.url in body_by_url:
            tr.body_bytes = body_by_url[tr.url]
    confirmed_empty = saw_manifest and not final_tracks
    return confirmed_empty, final_tracks


def select_tracks(
    tracks: list[SubtitleTrack],
    wanted_langs: list[str],
    skip_mt: bool = False,
) -> list[SubtitleTrack]:
    if not tracks:
        return []
    pool = [t for t in tracks if not (skip_mt and t.auto_translation)]

    if "all" in wanted_langs:
        dedup: dict[str, SubtitleTrack] = {}
        for t in pool:
            if t.code not in dedup or (
                not t.auto_translation and dedup[t.code].auto_translation
            ):
                dedup[t.code] = t
        return list(dedup.values())

    chosen: list[SubtitleTrack] = []
    seen_codes: set[str] = set()
    for lang in wanted_langs:
        norm = normalize_lang_code(lang)
        if norm == "default":
            matches = [t for t in pool if t.is_default] or pool[:1]
        else:
            matches = [t for t in pool if t.code == norm]
        # Prefer human-translated track over auto_translation if duplicate code exists
        matches.sort(key=lambda t: t.auto_translation)
        if matches and matches[0].code not in seen_codes:
            seen_codes.add(matches[0].code)
            chosen.append(matches[0])
    return chosen


# ---------------------------------------------------------------- subtitle processing
@dataclass(frozen=True)
class Cue:
    start: int
    end: int
    body: str
    source: str = ""
    settings: str = ""


TIMING = re.compile(
    r"^((?:\d+:)?\d\d:\d\d[.,]\d{3})\s*-->\s*((?:\d+:)?\d\d:\d\d[.,]\d{3})(.*)$"
)
ASS_TAG = re.compile(r"\{([^}]*)\}")


def millis(value):
    parts = value.strip().replace(",", ".").split(":")
    if len(parts) not in (2, 3):
        raise ValueError("Invalid timestamp")
    h, m, s = int(parts[0]) if len(parts) == 3 else 0, int(parts[-2]), float(parts[-1])
    if h < 0 or not 0 <= m < 60 or not 0 <= s < 60:
        raise ValueError("Invalid timestamp")
    return (3600 * h + 60 * m) * 1000 + round(s * 1000)


def timestamp(ms, ext="srt"):
    if ext == "ass":
        ms = (ms + 5) // 10 * 10
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, frac = divmod(rem, 1000)
    if ext == "ass":
        return f"{h}:{m:02}:{s:02}.{frac // 10:02}"
    return f"{h:02}:{m:02}:{s:02}{',' if ext == 'srt' else '.'}{frac:03}"


def ass_text(raw):
    out = []
    drawing = False
    active = []
    for i, part in enumerate(ASS_TAG.split(raw)):
        if i % 2:
            for tag, value in re.findall(r"\\([pibu])(\d+)", part):
                if tag == "p":
                    drawing = int(value) > 0
                elif value == "1" and tag not in active:
                    active.append(tag)
                    out.append(f"<{tag}>")
                elif value == "0" and tag in active:
                    active.remove(tag)
                    out.append(f"</{tag}>")
        elif not drawing:
            out.append(part)
    out.extend(f"</{t}>" for t in reversed(active))
    return (
        "".join(out)
        .replace(r"\N", "\n")
        .replace(r"\n", "\n")
        .replace(r"\h", " ")
        .strip()
    )


def read_cues(data, ext):
    text = decode_subtitle(data).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text or re.match(r"(?i)^(?:<!doctype|<html)", text):
        raise ValueError("Empty or HTML subtitle response")
    cues, header = [], []
    if ext == "bili_json":
        payload = json.loads(text)
        if not isinstance(payload, dict) or not isinstance(payload.get("body"), list):
            raise ValueError("Missing Bilibili subtitle body")
        for item in payload["body"]:
            if not isinstance(item, dict):
                raise ValueError("Malformed JSON cue")
            cues.append(
                Cue(
                    round(float(item["from"]) * 1000),
                    round(float(item["to"]) * 1000),
                    str(item.get("content") or "").strip(),
                )
            )
    elif ext == "ass":
        if not re.search(r"(?im)^\[script info\]\s*$", text):
            raise ValueError("Missing ASS script header")
        section, fields = "", []
        for line in text.splitlines():
            lower = line.strip().lower()
            if lower.startswith("[") and lower.endswith("]"):
                section = lower
            if section == "[events]" and lower.startswith("format:"):
                fields = [x.strip().lower() for x in lower.partition(":")[2].split(",")]
            if section == "[events]" and lower.startswith("dialogue:"):
                if not {"start", "end", "text"}.issubset(fields):
                    raise ValueError("Missing ASS event fields")
                row = split_ass_values(line.partition(":")[2], len(fields))
                val = dict(zip(fields, row))
                cues.append(
                    Cue(
                        millis(val["start"]),
                        millis(val["end"]),
                        ass_text(val["text"]),
                        val["text"],
                        json.dumps([fields, row]),
                    )
                )
            else:
                header.append(line)
    elif ext in ("srt", "vtt"):
        if ext == "vtt" and not text.startswith("WEBVTT"):
            raise ValueError("Missing WEBVTT header")
        for block in re.split(r"\n[ \t]*\n+", text):
            lines = block.strip().splitlines()
            if not lines:
                continue
            if ext == "vtt" and re.match(
                r"^(WEBVTT|STYLE|NOTE|REGION)(?:\s|$)", lines[0]
            ):
                if lines[0].startswith(("STYLE", "REGION")):
                    header.append(block)
                continue
            idx = 0 if "-->" in lines[0] else 1
            match = TIMING.fullmatch(lines[idx].strip()) if idx < len(lines) else None
            if not match:
                raise ValueError("Malformed subtitle timing line")
            raw = "\n".join(lines[idx + 1 :]).strip()
            body = raw
            if ext == "vtt":
                body = html.unescape(
                    re.sub(
                        r"</?(?:c(?:\.[^>]*)?|v(?: [^>]*)?|lang(?: [^>]*)?|\d[\d:.]+)>",
                        "",
                        raw,
                    )
                )
            cues.append(Cue(millis(match[1]), millis(match[2]), body, raw, match[3]))
    else:
        raise ValueError(f"Unsupported format {ext}")
    if any(c.start < 0 or c.end <= c.start for c in cues):
        raise ValueError("Non-positive cue duration or negative timestamp")
    return [c for c in cues if (c.source or c.body).strip()], header


def render(cues, header, ext, delay=0, clean=False, dedup=False):
    rows, seen = [], set()
    if ext != "ass":
        cues = sorted(cues, key=lambda c: (c.start, c.end))
    for c in cues:
        start, end = max(0, c.start + delay), c.end + delay
        if end <= start:
            continue
        body = c.body if ext == "srt" else c.source or c.body
        if clean:
            body = "\n".join(
                re.sub(r"[ \t]+", " ", ln).strip()
                for ln in body.splitlines()
                if ln.strip()
            )
        if not body.strip():
            continue
        key = (start, end, body, c.settings)
        if dedup and key in seen:
            continue
        seen.add(key)
        if ext == "ass":
            fields, vals = json.loads(c.settings)
            vals[fields.index("start")] = timestamp(start, ext)
            vals[fields.index("end")] = timestamp(end, ext)
            vals[fields.index("text")] = body
            rows.append("Dialogue: " + ",".join(vals))
        else:
            timing = f"{timestamp(start, ext)} --> {timestamp(end, ext)}"
            prefix = f"{len(rows) + 1}\n" if ext == "srt" else ""
            rows.append(f"{prefix}{timing}{c.settings if ext == 'vtt' else ''}\n{body}")
    if not rows:
        raise ValueError("No displayable cues remain")
    if ext == "ass":
        # Keep dialogue in the Events section even when fonts or metadata follow it.
        i = next(i for i, l in enumerate(header) if l.lower().strip() == "[events]")
        j = next(
            (n for n in range(i + 1, len(header)) if header[n].strip().startswith("[")),
            len(header),
        )
        return "\n".join(header[:j] + rows + header[j:]) + "\n"
    return "\n\n".join((["WEBVTT"] + header if ext == "vtt" else []) + rows) + "\n"


def convert_to_srt(data, ext):
    return render(*read_cues(data, ext), "srt").encode()


def convert_vtt_to_srt(data):
    return convert_to_srt(data, "vtt")


def convert_bili_json_to_srt(data):
    return convert_to_srt(data, "bili_json")


def convert_ass_to_srt(data):
    return convert_to_srt(data, "ass")


def merge_segments(parts, ext):
    if ext not in ("vtt", "srt"):
        raise ValueError("Unsupported segmented subtitle format")
    merged, header, seen = [], [], set()
    anchor = None
    for data, elapsed, discontinuity in parts:
        text = decode_subtitle(data)
        cues, blocks = read_cues(data, ext)
        for block in blocks:
            if block not in header:
                header.append(block)
        tag = re.search(r"(?im)^X-TIMESTAMP-MAP\s*=(.+)", text)
        offset = 0
        if discontinuity:
            anchor = None
        if tag:
            pairs = dict(p.strip().split(":", 1) for p in tag[1].split(","))
            ticks = int(pairs["MPEGTS"]) - 90 * millis(pairs["LOCAL"])
            if anchor is None:
                anchor = ticks - elapsed * 90
            diff = ticks - anchor
            diff += round((elapsed * 90 - diff) / (1 << 33)) * (1 << 33)
            offset = round(diff / 90)
        for c in cues:
            adjusted = replace(c, start=max(0, c.start + offset), end=c.end + offset)
            if adjusted not in seen and adjusted.end > adjusted.start:
                seen.add(adjusted)
                merged.append(adjusted)
    return render(merged, header, ext).encode()


class Downloader:
    def __init__(self, args, client):
        self.args, self.client = args, client
        self.http = asyncio.Semaphore(args.http_workers)
        self.segments = asyncio.Semaphore(args.segment_workers)
        self.total = 0

    async def get(self, url, referer="", limit=MAX_BYTES):
        checked_url(url)
        for attempt in range(self.args.retries):
            wait = 0
            try:
                async with (
                    self.http,
                    self.client.stream(
                        "GET", url, headers={"Referer": referer} if referer else {}
                    ) as response,
                ):
                    if response.status_code == 429:
                        val = response.headers.get("Retry-After", "")
                        wait = min(60, int(val)) if val.isdigit() else 0
                    response.raise_for_status()
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        self.total += len(chunk)
                        if len(data) > limit:
                            raise ValueError("Subtitle exceeds size limit")
                    return bytes(data)
            except httpx.HTTPStatusError as exc:
                if (
                    exc.response.status_code not in {408, 429, 500, 502, 503, 504}
                    or attempt + 1 == self.args.retries
                ):
                    raise
            except httpx.TransportError:
                if attempt + 1 == self.args.retries:
                    raise
            await asyncio.sleep(max(wait, 0.5 * 2**attempt + random.random() / 4))

    async def download(self, track, referer):
        if track.body_bytes is not None:
            return track.body_bytes
        data = await self.get(track.url, referer)
        if not track.is_m3u8:
            return data
        lines = decode_subtitle(data).splitlines()
        if not lines or lines[0].strip() != "#EXTM3U":
            raise ValueError("Invalid subtitle playlist")
        entries = []
        duration = elapsed = 0
        discontinuity = False
        for line in map(str.strip, lines):
            if line.startswith("#EXTINF:"):
                duration = round(float(line.split(":")[1].split(",")[0]) * 1000)
            elif line == "#EXT-X-DISCONTINUITY":
                discontinuity = True
            elif line.startswith(
                ("#EXT-X-STREAM-INF", "#EXT-X-BYTERANGE", "#EXT-X-MAP")
            ) or (line.startswith("#EXT-X-KEY") and "METHOD=NONE" not in line):
                raise ValueError(
                    "Expected a plain, unencrypted subtitle media playlist"
                )
            elif line and not line.startswith("#"):
                entries.append((urljoin(track.url, line), elapsed, discontinuity))
                elapsed += duration
                duration = 0
                discontinuity = False
        if not 1 <= len(entries) <= 10000:
            raise ValueError("Empty or excessive subtitle playlist")
        size = 0

        async def fetch(entry):
            nonlocal size
            url, t, reset = entry
            async with self.segments:
                part = await self.get(url, referer, 4 * 1024 * 1024)
                size += len(part)
                if size > MAX_BYTES:
                    raise ValueError("Playlist exceeds size limit")
                return part, t, reset

        parts = []
        for i in range(0, len(entries), self.args.segment_workers):
            parts.extend(
                await asyncio.gather(
                    *(fetch(e) for e in entries[i : i + self.args.segment_workers])
                )
            )
        return merge_segments(parts, track.ext)


# ---------------------------------------------------------------- ASS font parsing & gathering
def read_text_with_fallback(path):
    return decode_subtitle(path.read_bytes())


def split_ass_values(line: str, expected_fields: int) -> list[str]:
    values = line.split(",", max(0, expected_fields - 1))
    if len(values) < expected_fields:
        values.extend([""] * (expected_fields - len(values)))
    return [value.strip() for value in values]


def clean_ass_font_name(name: str) -> str:
    # Strip vertical CJK layout prefix '@FontName' -> 'FontName'
    return normalize_space(name.lstrip("@"))


def extract_ass_fonts(path: Path) -> set[str]:
    text = read_text_with_fallback(path)
    section = ""
    style_format: list[str] = []
    event_format: list[str] = []
    style_fonts: dict[str, str] = {}
    used_styles: set[str] = set()
    override_fonts: set[str] = set()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line.lower()
            continue

        if section in ("[v4+ styles]", "[v4 styles]"):
            if line.lower().startswith("format:"):
                style_format = [
                    item.strip().lower() for item in line.split(":", 1)[1].split(",")
                ]
                continue
            if line.lower().startswith("style:") and style_format:
                values = split_ass_values(
                    line.split(":", 1)[1].strip(), len(style_format)
                )
                fields = dict(zip(style_format, values))
                sname = fields.get("name", "").lstrip("*").strip()
                fname = clean_ass_font_name(fields.get("fontname", ""))
                if sname and fname:
                    for key, suffix in (("bold", "Bold"), ("italic", "Italic")):
                        if (
                            fields.get(key) in ("-1", "1")
                            and suffix.lower() not in fname.lower()
                        ):
                            fname += " " + suffix
                    style_fonts[sname] = fname
                continue

        if section == "[events]":
            if line.lower().startswith("format:"):
                event_format = [
                    item.strip().lower() for item in line.split(":", 1)[1].split(",")
                ]
                continue
            # Ignore unrendered Comment: lines so template garbage doesn't trigger font hunts
            if line.lower().startswith("dialogue:") and event_format:
                values = split_ass_values(
                    line.split(":", 1)[1].strip(), len(event_format)
                )
                fields = dict(zip(event_format, values))
                style = fields.get("style", "").lstrip("*").strip()
                text_field = fields.get("text", "")
                if style:
                    used_styles.add(style)
                for rmatch in re.finditer(r"\\r([^\\}]+)", text_field):
                    rstyle = rmatch.group(1).lstrip("*").strip()
                    if rstyle:
                        used_styles.add(rstyle)
                for fnmatch in re.finditer(r"\\fn([^\\}]+)", text_field):
                    fn = clean_ass_font_name(fnmatch.group(1))
                    if fn:
                        override_fonts.add(fn)

    active_style_fonts = {style_fonts[s] for s in used_styles if s in style_fonts}
    if not active_style_fonts and not override_fonts:
        active_style_fonts = set(style_fonts.values())
    return {f for f in (active_style_fonts | override_fonts) if f}


def collect_required_fonts(series_dir: Path) -> set[str]:
    required: set[str] = set()
    for subtitle_path in sorted(series_dir.glob("*.ass")):
        if is_valid_ass_file(subtitle_path):
            required.update(extract_ass_fonts(subtitle_path))
    return required


def normalize_font_key(value: str, strip_weights: bool = False) -> str:
    """Unicode-safe font key: keeps CJK characters instead of collapsing them to ''!"""
    value = clean_ass_font_name(value).lower()
    value = re.sub(r"[_\-]+", " ", value)
    if strip_weights:
        value = re.sub(
            r"\b(regular|normal|book|medium|semibold|demibold|bold|italic|oblique|light|thin|black|heavy)\b",
            " ",
            value,
        )
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    return normalize_space(value)


def equivalent_font_keys(required_font: str) -> set[str]:
    exact = normalize_font_key(required_font, strip_weights=False)
    family = normalize_font_key(required_font, strip_weights=True)
    keys = {k for k in (exact, family) if k}
    for k in list(keys):
        alias_target = GOOGLE_FONT_ALIASES.get(k)
        if alias_target:
            keys.add(normalize_font_key(alias_target, strip_weights=False))
            keys.add(normalize_font_key(alias_target, strip_weights=True))
    return {k for k in keys if k}


def font_info(path, coverage=False):
    meta = {
        "names": [],
        "italic": False,
        "weight": 400,
        "license": "",
        "variable": False,
    }
    if TTFont is None:
        return meta
    try:
        with path.open("rb") as file:
            collection = file.read(4) == b"ttcf"
        with contextlib.ExitStack() as stack:
            if collection:
                obj = TTCollection(str(path), lazy=True)
                stack.callback(obj.close)
                fonts = obj.fonts
            else:
                obj = TTFont(str(path), lazy=True)
                stack.callback(obj.close)
                fonts = [obj]
            names = set()
            for f in fonts:
                if "name" not in f:
                    continue
                for rec in f["name"].names:
                    if rec.nameID in (1, 4, 6, 16):
                        with contextlib.suppress(UnicodeError):
                            names.add(normalize_space(rec.toUnicode()))
                if "OS/2" in f:
                    meta["italic"] = bool(f["OS/2"].fsSelection & 1)
                    meta["weight"] = f["OS/2"].usWeightClass
                if "fvar" in f:
                    meta["variable"] = any(
                        ax.axisTag == "wght" for ax in f["fvar"].axes
                    )
                meta["license"] = (
                    f["name"].getDebugName(14) or f["name"].getDebugName(13) or ""
                )[:180]
                if coverage:
                    meta.setdefault("glyphs", set()).update(
                        (f.getBestCmap() or {}).keys()
                    )
            if names:
                names.add(path.stem)
                meta["names"] = sorted(names)
    except Exception as exc:
        LOGGER.debug("Font parse: %s", safe_error(exc))
    return meta


def font_score(meta, required):
    names = meta["names"]
    family = equivalent_font_keys(required)
    if not any(
        normalize_font_key(name, True) in family or normalize_font_key(name) in family
        for name in names
    ):
        return None
    lower = required.lower()
    italic = any(w in lower for w in ("italic", "oblique"))
    weights = {
        "extrabold": 800,
        "semibold": 600,
        "demibold": 600,
        "bold": 700,
        "medium": 500,
        "black": 900,
        "heavy": 900,
        "light": 300,
        "thin": 100,
    }
    weight = next(
        (v for k, v in weights.items() if re.search(r"\b" + k + r"\b", lower)), 400
    )
    delta = 0 if meta["variable"] else abs(weight - meta["weight"])
    return (
        int(italic != meta["italic"]),
        delta,
        int(
            not any(
                normalize_font_key(n) == normalize_font_key(required) for n in names
            )
        ),
    )


def font_file_matches(font_path, required_font):
    rank = font_score(font_info(font_path), required_font)
    return rank is not None and rank[:2] == (0, 0)


def font_already_available(fonts_dir: Path, required_font: str) -> bool:
    if not fonts_dir.exists():
        return False
    for path in fonts_dir.iterdir():
        if (
            path.is_file()
            and path.suffix.lower() in FONT_EXTENSIONS
            and font_file_matches(path, required_font)
        ):
            return True
    return False


def system_font_dirs() -> list[Path]:
    candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
        Path.home() / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
        Path.home() / "Library" / "Fonts",
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
        Path.home() / ".fonts",
        Path.home() / ".local" / "share" / "fonts",
    ]
    return [p for p in candidates if p.exists()]


class SystemFontIndex:
    def __init__(self):
        self.entries = None

    def build(self):
        if self.entries is not None:
            return
        self.entries = {}
        cache = STATE_DIR / "font-index.json"
        prior = {}
        with contextlib.suppress(ValueError, OSError):
            prior = json.loads(cache.read_text(encoding="utf-8"))
        for directory in system_font_dirs() + [STATE_DIR / "Fonts"]:
            for path in directory.rglob("*"):
                if path.suffix.lower() not in FONT_EXTENSIONS or not path.is_file():
                    continue
                stat = path.stat()
                stamp = [stat.st_size, stat.st_mtime_ns]
                item = prior.get(str(path), {})
                if item.get("stamp") != stamp:
                    item = {"stamp": stamp, "meta": font_info(path)}
                self.entries[str(path)] = item
        with contextlib.suppress(OSError):
            atomic_write(cache, json.dumps(self.entries).encode())

    def find(self, required_font):
        self.build()
        choices = []
        for name, item in self.entries.items():
            score = font_score(item["meta"], required_font)
            if score is not None and score[:2] == (0, 0):
                choices.append((score, name))
        return Path(min(choices)[1]) if choices else None


def download_binary(
    session: requests.Session,
    url: str,
    destination: Path,
    max_bytes: int = 80 * 1024 * 1024,
) -> None:
    resp = session_get(session, url, timeout=30, stream=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(destination.suffix + ".part")
    total = 0
    try:
        with temp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=256 * 1024):
                if chunk:
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError("font file exceeds safety size limit")
                    fh.write(chunk)
        if (
            destination.suffix.lower() in FONT_EXTENSIONS
            and not font_info(temp)["names"]
        ):
            raise ValueError("Invalid downloaded font")
        temp.replace(destination)
    except Exception:
        with contextlib.suppress(OSError):
            temp.unlink()
        raise
    finally:
        resp.close()


def extract_fonts_from_zip(zip_path: Path, fonts_dir: Path, required_font: str) -> bool:
    wanted = equivalent_font_keys(required_font)
    extracted = False
    with zipfile.ZipFile(zip_path) as archive:
        members = [
            m
            for m in archive.infolist()
            if not m.is_dir()
            and Path(m.filename).suffix.lower() in FONT_EXTENSIONS
            and m.file_size <= 80 * 1024 * 1024
        ]
        matching = [
            m
            for m in members
            if any(
                k in normalize_font_key(Path(m.filename).stem, strip_weights=True)
                for k in wanted
            )
        ]
        if sum(m.file_size for m in members) > 256 * 1024 * 1024 or len(members) > 256:
            raise ValueError("Excessive font archive")
        for member in matching or members:
            fname = sanitize_filename(Path(member.filename).name, fallback="font.ttf")
            dest = fonts_dir / fname
            if not dest.exists():
                content = archive.read(member)
                with tempfile.TemporaryDirectory() as tmp:
                    candidate = Path(tmp) / fname
                    candidate.write_bytes(content)
                    if not font_file_matches(candidate, required_font):
                        continue
                atomic_write(dest, content)
            extracted = True
    return extracted and font_already_available(fonts_dir, required_font)


def download_known_direct_font(
    session: requests.Session, required_font: str, fonts_dir: Path
) -> bool:
    for key in equivalent_font_keys(required_font):
        for url in FONT_DIRECT_URLS.get(key, []):
            try:
                suffix = Path(urlparse(url).path).suffix.lower()
                with tempfile.TemporaryDirectory() as tmpdir:
                    tmp = Path(tmpdir) / sanitize_filename(
                        Path(urlparse(url).path).name or f"font{suffix}"
                    )
                    download_binary(session, url, tmp)
                    if suffix == ".zip":
                        if extract_fonts_from_zip(tmp, fonts_dir, required_font):
                            return True
                    elif suffix in FONT_EXTENSIONS:
                        dest = fonts_dir / tmp.name
                        shutil.move(str(tmp), dest)
                        if font_already_available(fonts_dir, required_font):
                            return True
            except (
                OSError,
                RuntimeError,
                requests.RequestException,
                zipfile.BadZipFile,
            ) as exc:
                LOGGER.debug("Font package: %s", safe_error(exc))
                continue
    return False


def google_family_for_font(required_font: str) -> str | None:
    for strip_w in (False, True):
        key = normalize_font_key(required_font, strip_weights=strip_w)
        if key in GOOGLE_FONT_ALIASES:
            return GOOGLE_FONT_ALIASES[key]
        compact = key.replace(" ", "")
        for alias, family in GOOGLE_FONT_ALIASES.items():
            if compact and compact == alias.replace(" ", ""):
                return family
    family_clean = normalize_font_key(required_font, strip_weights=True)
    return family_clean if re.fullmatch(r"[a-z0-9 ]{2,60}", family_clean) else None


def download_from_google_fonts_repo(
    session: requests.Session, required_font: str, fonts_dir: Path
) -> bool:
    family = google_family_for_font(required_font)
    if not family:
        return False
    slug = re.sub(r"[^a-z0-9]", "", family.lower())
    api_base = "https://api.github.com/repos/google/fonts/contents"
    gh_headers: dict[str, str] = {}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        gh_headers["Authorization"] = f"Bearer {token}"

    want_italic = "italic" in required_font.lower()
    want_bold = "bold" in required_font.lower()

    def rank_font_entry(entry: dict) -> tuple[int, int, int, str]:
        name = entry.get("name", "")
        low = name.lower()
        is_italic = "italic" in low
        italic_mismatch = int(is_italic != want_italic)
        if want_bold:
            weight_rank = (
                0
                if ("bold" in low and "semibold" not in low and "extrabold" not in low)
                else (1 if "[wght]" in low else 2)
            )
        else:
            weight_rank = (
                0
                if "regular" in low
                else (1 if "[wght]" in low and not is_italic else 2)
            )
        is_var = int("[wght]" in low)
        return (italic_mismatch, weight_rank, is_var, name)

    for bucket in ("ofl", "apache", "ufl"):
        try:
            resp = session_get(
                session,
                f"{api_base}/{bucket}/{slug}",
                timeout=12,
                extra_headers=gh_headers,
            )
            entries = resp.json()
        except (ValueError, requests.RequestException) as exc:
            LOGGER.debug("Font metadata: %s", safe_error(exc))
            continue
        if not isinstance(entries, list):
            continue

        # Also inspect static/ subdirectory when present so upright static weights beat variable Italic
        has_static = any(
            isinstance(e, dict) and e.get("type") == "dir" and e.get("name") == "static"
            for e in entries
        )
        if has_static:
            with contextlib.suppress(Exception):
                sresp = session_get(
                    session,
                    f"{api_base}/{bucket}/{slug}/static",
                    timeout=12,
                    extra_headers=gh_headers,
                )
                sentries = sresp.json()
                if isinstance(sentries, list):
                    entries = sentries + entries

        candidates = [
            e
            for e in entries
            if isinstance(e, dict)
            and e.get("type") == "file"
            and Path(e.get("name", "")).suffix.lower() in FONT_EXTENSIONS
            and e.get("download_url")
        ]
        if not candidates:
            continue

        for entry in sorted(candidates, key=rank_font_entry):
            dest = fonts_dir / sanitize_filename(entry["name"], fallback="font.ttf")
            try:
                if not dest.exists():
                    download_binary(session, entry["download_url"], dest)
                if font_already_available(fonts_dir, required_font):
                    return True
            except (OSError, RuntimeError, requests.RequestException) as exc:
                LOGGER.debug("Font download: %s", safe_error(exc))
                continue
    return False


def gather_fonts(
    session: requests.Session, series_dir: Path, workers: int = 4
) -> tuple[list[tuple[str, str, str]], set[str]]:
    """Returns (rows=[(font_name, status, detail), ...], missing_set)."""
    required = collect_required_fonts(series_dir)
    if not required:
        return [], set()

    fonts_dir = series_dir / "Fonts"
    fonts_dir.mkdir(parents=True, exist_ok=True)
    sys_index = SystemFontIndex()
    rows: list[tuple[str, str, str]] = []
    missing: set[str] = set()

    pending = []
    for font in sorted(required, key=str.lower):
        if font_already_available(fonts_dir, font):
            rows.append((font, "Found", "already in Fonts/"))
            continue
        sys_match = sys_index.find(font)
        if sys_match is not None:
            dest = fonts_dir / sys_match.name
            if not dest.exists():
                shutil.copy2(sys_match, dest)
            if not font_file_matches(dest, font):
                missing.add(font)
                rows.append((font, "Conflict", dest.name))
                continue
            rows.append(
                (
                    font,
                    "Cached" if sys_match.parent == STATE_DIR / "Fonts" else "Copied",
                    sys_match.name,
                )
            )
            continue
        pending.append(font)

    def fetch_font(font):
        with (
            tempfile.TemporaryDirectory() as tmp,
            create_http_session(session.headers["User-Agent"]) as own,
        ):
            target = Path(tmp)
            try:
                if download_known_direct_font(own, font, target):
                    source = "direct package"
                elif download_from_google_fonts_repo(own, font, target):
                    source = "Google Fonts"
                else:
                    return font, None, None, "No matching font"
                for candidate in target.iterdir():
                    if font_file_matches(candidate, font):
                        return font, candidate.name, candidate.read_bytes(), source
            except (
                OSError,
                ValueError,
                RuntimeError,
                requests.RequestException,
            ) as exc:
                return font, None, None, safe_error(exc)
        return font, None, None, "Font validation failed"

    if pending:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for font, name, content, source in pool.map(fetch_font, pending):
                if name:
                    dest = fonts_dir / name
                    if not dest.exists():
                        atomic_write(dest, content)
                    if font_file_matches(dest, font):
                        rows.append((font, "Downloaded", source))
                        cache = STATE_DIR / "Fonts" / name
                        if not cache.exists():
                            atomic_write(cache, content)
                        continue
                    source = "Filename conflict: " + name
                missing.add(font)
                rows.append((font, "Missing", source))

    coverage = set()
    for file in series_dir.glob("*.ass"):
        if is_valid_ass_file(file):
            cues, _ = read_cues(file.read_bytes(), "ass")
            coverage.update(
                ord(ch)
                for cue in cues
                for ch in re.sub(r"<[^>]+>", "", cue.body)
                if not ch.isspace()
            )
    for path in fonts_dir.iterdir():
        if path.suffix.lower() not in FONT_EXTENSIONS or not path.is_file():
            continue
        meta = font_info(path, coverage=True)
        coverage.difference_update(meta.get("glyphs", set()))
        if meta["license"]:
            rows.append((path.name, "License", meta["license"]))

    if coverage:
        rows.append(
            (
                "Glyphs",
                "Check",
                f"{len(coverage)} characters absent from collected fonts: "
                + ", ".join(f"U+{cp:04X}" for cp in sorted(coverage)[:8]),
            )
        )
    return rows, missing


# ---------------------------------------------------------------- Rich UI views
def new_table() -> Table:
    return Table(
        box=box.SIMPLE_HEAD,
        show_edge=False,
        expand=True,
        pad_edge=False,
        header_style=C_HEADER,
        border_style="grey50",
    )


def make_bar(job: EpisodeJob) -> Text:
    if job.status in ("Done", "Skipped"):
        return Text("\u2588" * BAR_WIDTH, style=C_BAR_DONE)
    filled = int(round(job.progress * BAR_WIDTH))
    fill_style = C_BAR_FAIL if job.status == "Failed" else C_BAR_FILL
    bar = Text("\u2588" * filled, style=fill_style)
    bar.append("\u2588" * (BAR_WIDTH - filled), style=C_BAR_BACK)
    return bar


def make_live_view(jobs: list[EpisodeJob], pad_width: int) -> Group:
    finished = sum(1 for j in jobs if j.status in FINISHED_STATUSES)
    table = new_table()
    table.add_column("", ratio=4, no_wrap=True, overflow="ellipsis")
    table.add_column("Lang", width=10, no_wrap=True, overflow="ellipsis")
    table.add_column("Progress", width=BAR_WIDTH, no_wrap=True)
    table.add_column("", width=5, justify="right", no_wrap=True)
    table.add_column("Status", width=12, no_wrap=True)
    table.add_column("Time", width=7, justify="right", no_wrap=True)

    started = [j for j in jobs if j.started is not None]
    max_rows = max(5, console.size.height - 8)
    now = time.monotonic()
    for job in started[-max_rows:]:
        end = job.ended if job.ended is not None else now
        ep = job.episode
        ep_tag = f"EP{ep.number:0{pad_width}d} - {ep.label}"
        table.add_row(
            Text(f"- {ep_tag}", style=C_FILE),
            Text(job.tracks_display, style=C_TRACKS),
            make_bar(job),
            Text(f"{int(job.progress * 100)}%", style="white"),
            Text(job.status, style=STATUS_STYLE.get(job.status, "white")),
            Text(f"{end - job.started:.1f}s", style=C_TIME),
        )

    return Group(
        Rule(f"[{C_RULE}]Subtitle Download ({finished}/{len(jobs)})[/]", style=C_RULE),
        table,
        Rule(style=C_RULE),
    )


# ---------------------------------------------------------------- CLI / prompt helpers
def parse_episode_selection(spec: str, available_numbers: set[int]) -> list[int] | None:
    s = spec.strip().lower()
    if s in ("all", "a", "*"):
        return sorted(available_numbers)
    picked: set[int] = set()
    tokens = [t for t in re.split(r"[,\s]+", s) if t]
    if not tokens:
        return None
    for tok in tokens:
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", tok)
        if not m:
            return None
        lo = int(m.group(1))
        hi = int(m.group(2) or lo)
        if lo > hi:
            lo, hi = hi, lo
        if lo < 1 or hi > 9999:
            return None
        picked.update(n for n in available_numbers if lo <= n <= hi)
    return sorted(picked) if picked else []


def parse_langs_input(spec: str) -> list[str] | None:
    tokens = [
        normalize_lang_code(t) for t in re.split(r"[,\s]+", spec.strip()) if t.strip()
    ]
    if not tokens:
        return None
    if "all" in tokens:
        return ["all"]
    return list(dict.fromkeys(tokens))


# ---------------------------------------------------------------- history and providers
class History:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS outputs(path TEXT PRIMARY KEY, identity TEXT, digest TEXT, machine INTEGER);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, created TEXT DEFAULT CURRENT_TIMESTAMP, url TEXT, args TEXT, result TEXT);
        CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, stamp REAL, value TEXT);
        """)

    def get(self, key, ttl):
        if ttl <= 0:
            return None
        row = self.db.execute(
            "SELECT value FROM cache WHERE key=? AND stamp>?", (key, time.time() - ttl)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key, value):
        with self.db:
            self.db.execute(
                "REPLACE INTO cache VALUES(?,?,?)",
                (key, time.time(), json.dumps(value)),
            )

    def record(self, path, identity, raw, machine):
        with self.db:
            self.db.execute(
                "REPLACE INTO outputs VALUES(?,?,?,?)",
                (str(path), identity, hashlib.sha256(raw).hexdigest(), int(machine)),
            )

    def matches(self, path, identity, no_mt):
        row = self.db.execute(
            "SELECT identity,digest,machine FROM outputs WHERE path=?", (str(path),)
        ).fetchone()
        if not row or row[0] != identity or (no_mt and row[2]):
            return False
        return (
            path.is_file()
            and path.stat().st_size <= MAX_BYTES
            and hashlib.sha256(path.read_bytes()).hexdigest() == row[1]
        )

    def start(self, url, args):
        if (
            not url
            or urlparse(url).query
            and detect_platform(url) is None
            and not youtube_url(url)
        ):
            url = ""
        if youtube_url(url):
            video = (parse_qs(urlparse(url).query).get("v") or [""])[0]
            url = url.split("?")[0].split("#")[0] + (
                "?v=" + quote(video) if video else ""
            )
        opts = {
            k: str(v) if isinstance(v, Path) else v
            for k, v in vars(args).items()
            if k in REPLAY
        }
        opts["out"] = str(args.out.resolve())
        with self.db:
            return self.db.execute(
                "INSERT INTO runs(url,args) VALUES(?,?)", (url, json.dumps(opts))
            ).lastrowid

    def finish(self, run_id, report):
        with self.db:
            self.db.execute(
                "UPDATE runs SET result=? WHERE id=?", (json.dumps(report), run_id)
            )

    def show(self):
        table = new_table()
        for col in ("Run", "UTC", "Series", "Status"):
            table.add_column(col)
        for number, created, result in self.db.execute(
            "SELECT id,created,result FROM runs ORDER BY id DESC LIMIT 50"
        ):
            item = json.loads(result or "{}")
            table.add_row(
                str(number),
                created,
                Text(item.get("series", "—")),
                item.get("status", "Interrupted"),
            )
        console.print(table)

    def retry(self, number):
        row = self.db.execute(
            "SELECT url,args,result FROM runs WHERE id=?"
            if number
            else "SELECT url,args,result FROM runs WHERE url!='' AND (result IS NULL OR json_extract(result,'$.status')!='Done') ORDER BY id DESC LIMIT 1",
            (number,) if number else (),
        ).fetchone()
        if not row or not row[0]:
            raise ValueError(
                "No replayable run. Supply the original URL or file again."
            )
        url, opts, result = row[0], json.loads(row[1]), json.loads(row[2] or "{}")
        pending = [
            str(j["episode"])
            for j in result.get("jobs", [])
            if j["status"] not in ("Done", "Skipped")
        ]
        pending.extend(str(i) for i in result.get("missing_episodes", []))
        if pending:
            opts["episodes"] = ",".join(pending)
        elif result.get("status") == "Done":
            raise ValueError("No failed episodes in that run")
        opts["out"] = Path(opts["out"])
        return url, opts


def youtube_url(url):
    return host_matches(urlparse(url).hostname or "", "youtube.com", "youtu.be")


def external_info(url):
    try:
        import yt_dlp
    except ImportError as exc:
        raise ValueError(
            "Install the optional yt-dlp package for external providers"
        ) from exc
    with yt_dlp.YoutubeDL(
        {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            "socket_timeout": REQUEST_TIMEOUT,
            "retries": 1,
        }
    ) as ydl:
        info = ydl.extract_info(checked_url(url), download=False)
    if not info or info.get("entries") is not None:
        raise ValueError("Enter one supported video link per line")
    tracks = []
    for machine, key in enumerate(("subtitles", "automatic_captions")):
        for code, choices in (info.get(key) or {}).items():
            code = normalize_lang_code(code)
            if not LANG_PATTERN.fullmatch(code):
                continue
            for ext in ("vtt", "srt", "ass"):
                choice = next(
                    (f for f in choices if f.get("ext") == ext and f.get("url")), None
                )
                if choice:
                    tracks.append(
                        SubtitleTrack(
                            code,
                            code,
                            choice["url"],
                            bool(machine),
                            code == "en",
                            ext,
                            "m3u8" in choice.get("protocol", ""),
                        )
                    )
                    break
    title = sanitize_filename(info.get("title") or "Video")
    ep = Episode(1, str(info["id"]), url, title, platform="external")
    return DiscoveryResult(
        title, [ep], "external", str(info["id"]), 1, 1, ["yt-dlp"]
    ), tracks


def configure_browser_cache():
    """Use the same persistent Playwright cache for installation and launch."""
    if not getattr(sys, "frozen", False):
        return
    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH") not in (None, "", "0"):
        return
    # Playwright otherwise forces a frozen app to use its temporary extraction folder.
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(base / "ms-playwright")


def install_browser():
    from playwright._impl._driver import compute_driver_executable

    configure_browser_cache()
    return subprocess.call(
        [*compute_driver_executable(), "install", "chromium", "--only-shell"],
        env={**os.environ, "PLAYWRIGHT_SKIP_BROWSER_GC": "1"},
    )


async def launch_browser(pw, interactive):
    from playwright.async_api import Error as PlaywrightError

    async def launch(**opts):
        return await pw.chromium.launch(
            headless=True, args=["--autoplay-policy=no-user-gesture-required"], **opts
        )

    try:
        return await launch()
    except PlaywrightError as exc:
        if "Executable doesn't exist" not in str(exc):
            raise
    # The matching full Playwright Chromium can run headless without a separate shell.
    if Path(pw.chromium.executable_path).is_file():
        return await launch(channel="chromium")
    command = "SubGrab.exe" if getattr(sys, "frozen", False) else "python SubGrab.py"
    hint = f"Chromium is missing. Run {command} --install-browser once, then retry."
    if not interactive or not Confirm.ask(
        "WeTV and Youku need Chromium. Download it now for this user?",
        default=True,
        console=console,
    ):
        raise RuntimeError(hint)
    if await asyncio.to_thread(install_browser):
        raise RuntimeError("Browser setup failed. " + hint)
    return await launch()


class Provider:
    def __init__(self, args, history, session, stack, interactive=False):
        self.interactive = interactive
        self.args, self.history, self.session, self.stack = (
            args,
            history,
            session,
            stack,
        )
        self.context = None
        self.samples = {}
        self.tabs = asyncio.Semaphore(args.browser_workers)

    async def browser(self):
        if self.context:
            return self.context
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise ValueError(
                "Install playwright and run python -m playwright install chromium"
            ) from exc
        configure_browser_cache()
        pw = await self.stack.enter_async_context(async_playwright())
        browser = await launch_browser(pw, self.interactive)
        self.stack.push_async_callback(browser.close)
        ua = f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{browser.version} Safari/537.36"
        self.session.headers["User-Agent"] = ua
        self.context = await browser.new_context(
            user_agent=ua, locale="en-US", viewport={"width": 1366, "height": 768}
        )
        self.stack.push_async_callback(self.context.close)
        return self.context

    async def discover(self, source):
        args = self.args
        url = clean_input_url(source)
        platform = detect_platform(url)
        if not platform:
            remote = urlparse(url).scheme in ("http", "https")
            if remote:
                checked_url(url)
                name = Path(unquote(urlparse(url).path)).name
            else:
                path = Path(url).expanduser().resolve()
                if not path.is_file():
                    raise ValueError(
                        "Supply an existing subtitle file or a supported play URL"
                    )
                name, url = path.name, str(path)
            ext = Path(name).suffix.lower().lstrip(".")
            if remote and (args.external or youtube_url(url)):
                result, tracks = await asyncio.to_thread(external_info, url)
                self.samples[result.episodes[0].video_id] = (not tracks, tracks)
                return result, url
            if ext not in {"ass", "vtt", "srt", "json", "m3u8"}:
                raise ValueError(
                    "Unsupported source. Try --external for a public video with captions."
                )
            if ext == "m3u8" and not remote:
                raise ValueError("Use an HTTP(S) media playlist URL")
            title = sanitize_filename(Path(name).stem)
            vid = hashlib.sha256(url.split("?")[0].encode()).hexdigest()[:16]
            ep = Episode(1, vid, url, title, platform="direct")
            code = (parse_langs_input(args.lang or "en") or ["en"])[0]
            if code in ("all", "default"):
                code = "und"
            track = SubtitleTrack(
                code,
                code,
                url,
                False,
                True,
                {"json": "bili_json", "m3u8": "vtt"}.get(ext, ext),
                ext == "m3u8",
            )
            if not remote:
                if path.stat().st_size > MAX_BYTES:
                    raise ValueError("File too large")
                track.body_bytes = path.read_bytes()
                vid += hashlib.sha256(track.body_bytes).hexdigest()
                ep = replace(ep, video_id=vid)
            self.samples[vid] = (False, [track])
            return DiscoveryResult(
                title, [ep], "direct", vid, 1, 1, ["url" if remote else "file"]
            ), url
        url = normalize_episode_url(url)
        key = "series:" + url
        cached = (
            self.history.get(key, args.cache_minutes * 60)
            if not (args.new_only or args.overwrite or args.retry_failed is not None)
            else None
        )
        if cached:
            cached["episodes"] = [Episode(**ep) for ep in cached["episodes"]]
            result = DiscoveryResult(**cached)
            result.sources.append("cache")
            return result, url
        if platform == "bilibili":
            result = await asyncio.to_thread(
                discover_bilibili_series, self.session, url
            )
        else:
            response = await asyncio.to_thread(
                session_get, self.session, url, timeout=args.timeout
            )
            if not response.encoding or response.encoding.lower() == "iso-8859-1":
                response.encoding = response.apparent_encoding or "utf-8"
            if platform == "wetv":
                result = await asyncio.to_thread(
                    discover_wetv_series, self.session, response.text, url
                )
            else:
                result = discover_series_from_html(response.text, url)
                if not discovery_is_complete(result):
                    result = await discover_series_with_playwright(
                        await self.browser(), url, result
                    )
        if not result.episodes:
            raise ValueError(
                "Episode list unavailable. Could not verify the episode number."
            )
        if discovery_is_complete(result) and args.cache_minutes:
            self.history.put(key, asdict(result))
        return result, url

    async def tracks(self, ep):
        if ep.video_id in self.samples:
            return self.samples[ep.video_id]
        async with self.tabs:
            for attempt in range(self.args.retries):
                try:
                    if ep.platform == "bilibili":

                        def bili():
                            with create_http_session(
                                self.session.headers["User-Agent"]
                            ) as own:
                                return fetch_bilibili_tracks(
                                    own, ep, self.args.format == "srt"
                                )

                        result = await asyncio.to_thread(bili)
                    else:
                        result = await capture_episode_tracks(
                            self.context, ep, timeout_seconds=self.args.page_timeout
                        )
                    if not result[0] and not result[1]:
                        raise RuntimeError("No valid subtitle manifest received")
                    self.samples[ep.video_id] = result
                    if self.args.cache_minutes:
                        self.history.put(
                            "languages:" + ep.url,
                            [
                                t.code + (" (MT)" if t.auto_translation else "")
                                for t in result[1]
                            ],
                        )
                    return result
                except (TimeoutError, RuntimeError, requests.RequestException) as exc:
                    if attempt + 1 == self.args.retries:
                        raise RuntimeError(safe_error(exc)) from exc
                    await asyncio.sleep(0.5 * 2**attempt + random.random() / 4)


def output_exts(ext, fmt):
    if ext == "bili_json":
        ext = "srt"
    if fmt == "auto":
        return ["srt" if ext == "vtt" else ext]
    if fmt == "both":
        return list(dict.fromkeys([ext, "srt"]))
    if fmt == "original" or fmt == ext:
        return [ext]
    if fmt == "srt":
        return ["srt"]
    raise ValueError(f"Requested {fmt.upper()} is unavailable for {ext.upper()} source")


def output_path(args, series, folder, ep, lang, ext, pad):
    if not LANG_PATTERN.fullmatch(lang):
        raise ValueError("Invalid track language identifier")
    for _, key, spec, conv in string.Formatter().parse(args.name):
        if key is not None and (
            key not in ("title", "season", "episode", "lang", "id", "platform")
            or conv
            or not re.fullmatch(r"0?\d{0,2}d?", spec)
        ):
            raise ValueError("Invalid filename template")
    stem = (
        args.name.format(
            title=series.series_title,
            season=args.season,
            episode=ep.number,
            lang=lang,
            id=ep.video_id,
            platform=ep.platform,
        )
        if args.name
        else f"EP{ep.number:0{pad}d}"
    )
    if args.name and "{episode" not in args.name and "{id}" not in args.name:
        raise ValueError("Template must include {episode} or {id}")
    if len(stem) > 160:
        raise ValueError("Filename exceeds 160 characters")
    if not args.legacy_names and "{lang}" not in args.name:
        stem += "." + lang
    return folder / (sanitize_filename(stem, max_len=180) + "." + ext)


def identity(args, ep, lang, ext):
    return json.dumps(
        [
            ep.platform,
            ep.video_id,
            lang,
            ext,
            args.delay,
            args.clean,
            args.remove_duplicates,
            args.encoding,
        ]
    )


def skipped(args, history, series, folder, ep, langs, pad):
    if (
        ep.platform in ("direct", "external")
        or args.overwrite
        or "all" in langs
        or "default" in langs
    ):
        return []
    paths = []
    for lang in langs:
        if args.format == "both":
            exts = ["srt", "ass" if ep.platform in ("bilibili", "youku") else "vtt"]
        elif args.format in ("auto", "original"):
            exts = [
                "ass"
                if ep.platform in ("youku", "bilibili")
                else "vtt"
                if args.format == "original"
                else "srt"
            ]
        else:
            exts = [args.format]
        for ext in exts:
            path = output_path(args, series, folder, ep, lang, ext, pad)
            if not history.matches(path, identity(args, ep, lang, ext), args.no_mt):
                return []
            paths.append(path)
    return paths


# ---------------------------------------------------------------- queue and reports
class Controls:
    def __init__(self):
        self.running = asyncio.Event()
        self.running.set()
        self.tasks = {}
        self.retry = False
        self.stop = False
        self.messages = []

    def command(self, key):
        if key == "p":
            if self.running.is_set():
                self.running.clear()
                log("Queue paused. Press P to resume.")
            else:
                self.running.set()
                log("Queue resumed.")
        elif key == "s":
            if self.tasks:
                next(iter(self.tasks.values())).cancel()
        elif key == "q":
            self.stop = True
            self.running.set()
            for task in list(self.tasks.values()):
                task.cancel()
        elif key == "r":
            self.retry = True
            log("Retry queued after the current pass.")
        elif key == "l":
            for line in self.messages[-8:]:
                console.print(Text(line))

    async def monitor(self, pipe):
        if pipe:
            loop = asyncio.get_running_loop()

            def listen():
                for line in iter(lambda: os.read(sys.stdin.fileno(), 1), b""):
                    if loop.is_closed():
                        break
                    loop.call_soon_threadsafe(
                        self.command, line.decode("ascii", "ignore").lower()
                    )

            threading.Thread(target=listen, daemon=True).start()
        elif os.name == "nt" and sys.stdin and sys.stdin.isatty():
            import msvcrt

            while True:
                if msvcrt.kbhit():
                    self.command(msvcrt.getwch().lower())
                await asyncio.sleep(0.15)


def validate_report(data, ext):
    cues, _ = read_cues(data, ext)
    if not cues:
        raise ValueError("No subtitle dialogue")
    ordered = sorted(cues, key=lambda c: c.start)
    duplicates = len(cues) - len(set(cues))
    overlaps = sum(a.end > b.start for a, b in zip(ordered, ordered[1:]))
    return {
        "cues": len(cues),
        "duplicates": duplicates,
        "overlaps": overlaps,
        "end": timestamp(max(c.end for c in cues)),
        "replacement_chars": sum(c.body.count("\ufffd") for c in cues),
    }


def finish(job, status, note):
    job.status = status
    job.ended = time.monotonic()
    job.error = note if status not in ("Done", "Skipped") else ""
    job.progress = 1.0
    msg = f"EP{job.episode.number:02}  {status}  {note}"
    console.print(Text(msg, style=STATUS_STYLE.get(status, "white")))
    LOGGER.info(msg)


async def process_job(
    job, args, provider, downloader, series, folder, langs, pad, controls, claims
):
    ep = job.episode
    history = provider.history
    job.started = time.monotonic()
    try:
        existing = skipped(args, history, series, folder, ep, langs, pad)
        if existing and not args.validate:
            job.saved_files = existing
            job.tracks_display = ",".join(langs)
            finish(job, "Skipped", "verified existing output")
            return
        job.status = "Opening"
        job.progress = 0.15
        _, tracks = await provider.tracks(ep)
        chosen = select_tracks(tracks, langs, args.no_mt)
        if not chosen:
            finish(
                job,
                "No subs",
                "No matching tracks after filtering. Available: "
                + (
                    ", ".join(
                        t.code + (" (MT)" if t.auto_translation else "") for t in tracks
                    )
                    or "none"
                ),
            )
            return
        job.tracks_display = ",".join(t.code for t in chosen)
        errors = []
        written = 0
        if "all" not in langs:
            missing = [
                c for c in langs if c != "default" and c not in {t.code for t in chosen}
            ]
            if missing:
                errors.append("unavailable: " + ", ".join(missing))
        for n, track in enumerate(chosen):
            try:
                await controls.running.wait()
                if controls.stop:
                    raise asyncio.CancelledError
                plan = []
                for ext in output_exts(track.ext, args.format):
                    path = output_path(args, series, folder, ep, track.code, ext, pad)
                    key = identity(args, ep, track.code, ext)
                    if claims.setdefault(path, key) != key:
                        raise ValueError(
                            "Filename collision. Include episode and language in --name"
                        )
                    if path.exists() and not args.overwrite:
                        if history.matches(path, key, args.no_mt):
                            if args.validate:
                                job.checks[path.name] = validate_report(
                                    path.read_bytes(), ext
                                )
                            job.saved_files.append(path)
                            continue
                        raise ValueError(
                            f"{path.name} exists with different or unknown settings. Use --overwrite or change --out"
                        )
                    plan.append((ext, path, key))
                if not plan:
                    continue
                job.status = "Downloading"
                job.progress = 0.25 + 0.7 * n / len(chosen)
                referer = (
                    "https://www.bilibili.tv/"
                    if ep.platform == "bilibili"
                    else ep.url
                    if ep.platform != "direct"
                    else ""
                )
                data = await downloader.download(track, referer)
                job.status = "Converting"
                cues, header = read_cues(data, track.ext)
                if not cues:
                    raise ValueError("Empty subtitle")
                for ext, path, key in plan:
                    if ext == track.ext and not (
                        args.delay or args.clean or args.remove_duplicates
                    ):
                        raw = (
                            decode_subtitle(data).encode(args.encoding)
                            if args.encoding
                            else data
                        )
                    else:
                        raw = render(
                            cues,
                            header,
                            ext,
                            round(args.delay * 1000),
                            args.clean,
                            args.remove_duplicates,
                        ).encode(args.encoding or "utf-8")
                    result = validate_report(raw, ext)
                    if args.validate:
                        job.checks[path.name] = result
                    if ep.platform == "direct" and path.resolve() == Path(ep.url):
                        raise ValueError("Refusing to overwrite the input file")
                    atomic_write(path, raw)
                    history.record(path, key, raw, track.auto_translation)
                    job.saved_files.append(path)
                    written += 1
            except (
                ValueError,
                KeyError,
                TypeError,
                OSError,
                RuntimeError,
                httpx.HTTPError,
                OverflowError,
            ) as exc:
                errors.append(f"{track.code}: {safe_error(exc)}")
        if errors:
            finish(job, "Partial" if job.saved_files else "Failed", " | ".join(errors))
        else:
            finish(
                job,
                "Done" if written else "Skipped",
                ", ".join(p.name for p in job.saved_files[:3]),
            )
    except asyncio.CancelledError:
        finish(job, "Cancelled", "Stopped by user")
    except Exception as exc:
        finish(job, "Failed", safe_error(exc))
    finally:
        controls.messages.append(f"EP{ep.number} {job.status} {job.error}")


async def run_jobs(
    args, provider, downloader, series, folder, langs, pad, jobs, controls
):
    limit = asyncio.Semaphore(args.workers)
    claims = {}

    async def worker(job):
        async with limit:
            await controls.running.wait()
            if controls.stop:
                finish(job, "Cancelled", "Stopped by user")
                return
            task = asyncio.create_task(
                process_job(
                    job,
                    args,
                    provider,
                    downloader,
                    series,
                    folder,
                    langs,
                    pad,
                    controls,
                    claims,
                )
            )
            controls.tasks[job.episode.number] = task
            try:
                await task
            except asyncio.CancelledError:
                finish(job, "Cancelled", "Stopped by user")
                if asyncio.current_task().cancelling():
                    raise
            finally:
                controls.tasks.pop(job.episode.number, None)

    start = time.monotonic()

    def view():
        complete = sum(j.status in FINISHED_STATUSES for j in jobs)
        elapsed = time.monotonic() - start
        eta = f"{elapsed * (len(jobs) - complete) / complete:.0f}s" if complete else "—"
        return Group(
            Text(
                f"{complete / len(jobs):.0%}   {elapsed:.1f}s elapsed   ETA {eta}   {downloader.total / 1048576:.2f} MiB   {len(controls.tasks)} active"
            ),
            make_live_view(jobs, pad),
        )

    with Live(
        get_renderable=view,
        console=console,
        refresh_per_second=5,
        transient=True,
        auto_refresh=console.is_terminal,
    ):
        await asyncio.gather(*(worker(j) for j in jobs))
        if controls.retry and not controls.stop:
            controls.retry = False
            failed = [j for j in jobs if j.status in ("Failed", "Partial")]
            for job in failed:
                job.saved_files.clear()
                if job.episode.platform in ("youku", "wetv", "bilibili"):
                    provider.samples.pop(job.episode.video_id, None)
            await asyncio.gather(*(worker(j) for j in failed))


def episode_numbers(spec, available):
    if spec.strip().lower() in ("all", "a", "*"):
        return sorted(available), []
    wanted = parse_episode_selection(spec, set(range(1, 10000)))
    if not wanted:
        raise ValueError("Use episode numbers 1–9999, ranges or all")
    return sorted(available.intersection(wanted)), sorted(set(wanted) - available)


def show_series_info(series):
    info = new_table()
    info.add_column("Series", ratio=3, style=f"bold {C_FILE}")
    info.add_column("Site", width=10, style=C_HINT)
    info.add_column("Discovered", ratio=2, style=C_TRACKS)
    info.add_column("Available / Total", ratio=2, style=C_HINT)
    info.add_column("Sources", ratio=3, style=C_HINT)
    vip = sum(ep.vip for ep in series.episodes)
    info.add_row(
        Text(series.series_title),
        series.platform.upper(),
        f"{len(series.episodes)} ep(s)" + (f" ({vip} VIP)" if vip else ""),
        f"{series.available_count or '?'} / {series.expected_count or '?'}",
        Text(", ".join(series.sources)),
    )
    console.print(Rule("Series Info", style=C_RULE))
    console.print(info)
    console.print(Rule(style=C_RULE))


def ask_languages(ep, tracks, skip_mt):
    if ep.platform == "direct":
        console.print(
            "Enter a language code to label this file. Press Enter for English."
        )
    else:
        if tracks:
            human = [code for code in tracks if not code.endswith(" (MT)")]
            mt = [code[:-5] for code in tracks if code.endswith(" (MT)")]
            console.print(
                Text(
                    f"Tracks on EP{ep.number}  "
                    + (", ".join(human) or "No human tracks"),
                    style=C_TRACKS,
                )
            )
            if mt:
                console.print(
                    Text(
                        (
                            "Machine translations (excluded)  "
                            if skip_mt
                            else "Machine translations  "
                        )
                        + ", ".join(mt),
                        style=C_HINT,
                    )
                )
        else:
            console.print("Common codes  en, chs, cht, ja, kr, th, id, vi, es, po, ar")
        console.print(
            "Choose one code (en), several (en,chs), or all. Press Enter for English."
        )
    while True:
        langs = parse_langs_input(
            Prompt.ask("Language(s)", default="en", console=console)
        )
        if langs and all(
            LANG_PATTERN.fullmatch(code) and code[0].isalpha() for code in langs
        ):
            if ep.platform != "direct" or len(langs) == 1:
                return langs
        console.print("Enter a valid language code, for example en.", style="yellow")


def ask_episodes(numbers):
    lo, hi = min(numbers), max(numbers)
    available = (
        f"{lo}-{hi}"
        if len(numbers) == hi - lo + 1 and lo != hi
        else ", ".join(map(str, sorted(numbers)))
    )
    console.print(f"\nEpisodes available  [bold]{available}[/] ({len(numbers)} total)")
    if len(numbers) >= 4:
        ordered = sorted(numbers)
        end = ordered[min(11, len(numbers) - 2)]
        if end - lo + 1 == min(12, len(numbers) - 1):
            console.print(
                f"Pick one ({lo}), a range ({lo}-{end}), or a list ({lo}-{end},{hi}). Press Enter for all."
            )
        else:
            console.print(
                f"Pick one ({lo}) or several ({lo},{hi}). Press Enter for all."
            )
    else:
        console.print(f"Pick an episode ({lo}) or press Enter for all.")
    while True:
        spec = Prompt.ask("Episodes", default="all", console=console)
        try:
            picked, missing = episode_numbers(spec, numbers)
        except ValueError:
            picked, missing = [], []
        if picked and not missing:
            return spec
        console.print(
            "Choose only available episode numbers, or press Enter for all.",
            style="yellow",
        )


async def workflow(source, args, history, controls, interactive):
    start = time.monotonic()
    jobs = []
    run_id = None
    with create_http_session(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ) as session:
        async with contextlib.AsyncExitStack() as stack:
            provider = Provider(args, history, session, stack, interactive)
            with console.status("Fetching series info...", spinner="dots"):
                series, url = await provider.discover(source)
            show_series_info(series)
            numbers = {ep.number for ep in series.episodes}

            async def row(ep):
                if (
                    series.platform in ("youku", "wetv", "bilibili")
                    and not args.new_only
                ):
                    cached = history.get("languages:" + ep.url, args.cache_minutes * 60)
                    if cached is not None:
                        return cached
                _, tracks = await provider.tracks(ep)
                return [
                    t.code + (" (MT)" if t.auto_translation else "") for t in tracks
                ]

            langs = parse_langs_input(args.lang or "en")
            if interactive and not args.lang and not args.list_tracks:
                probe = series.episodes[0]
                if args.episodes:
                    wanted, _ = episode_numbers(args.episodes, numbers)
                    if not wanted:
                        raise ValueError("No selected episodes were discovered")
                    probe = next(ep for ep in series.episodes if ep.number == wanted[0])
                sample = []
                if series.platform != "direct":
                    if series.platform in ("youku", "wetv") and (
                        args.new_only
                        or history.get(
                            "languages:" + probe.url, args.cache_minutes * 60
                        )
                        is None
                    ):
                        await provider.browser()
                    with console.status(
                        "Checking available subtitle languages...", spinner="dots"
                    ):
                        try:
                            sample = await row(probe)
                        except (
                            RuntimeError,
                            TimeoutError,
                            requests.RequestException,
                        ) as exc:
                            console.print(
                                Text(
                                    "Could not preview tracks. " + safe_error(exc),
                                    style="yellow",
                                )
                            )
                langs = ask_languages(probe, sample, args.no_mt)
            if not langs or not all(LANG_PATTERN.fullmatch(code) for code in langs):
                raise ValueError("Invalid language code")
            if args.legacy_names and (len(langs) != 1 or "all" in langs):
                raise ValueError("--legacy-names requires one language")
            spec = args.episodes or (
                ask_episodes(numbers)
                if interactive and series.platform != "direct"
                else "all"
            )
            picked, missing = episode_numbers(spec, numbers)
            if not picked:
                raise ValueError("No selected episodes were discovered")
            episodes = [ep for ep in series.episodes if ep.number in picked]
            target = series.available_count or series.expected_count
            incomplete = bool(
                target and target > len(numbers) and spec.lower() in ("all", "a", "*")
            )
            if incomplete:
                log(
                    f"Warning: only {len(numbers)} of {target} episodes were discovered."
                )
            if missing:
                console.print("Missing requested episodes", missing)
            if args.list_tracks:
                if series.platform in ("youku", "wetv") and (
                    args.new_only
                    or any(
                        history.get("languages:" + ep.url, args.cache_minutes * 60)
                        is None
                        for ep in episodes
                    )
                ):
                    await provider.browser()
                with console.status(
                    "Checking available subtitle languages...", spinner="dots"
                ):
                    rows = await asyncio.gather(
                        *(row(ep) for ep in episodes), return_exceptions=True
                    )
                    table = new_table()
                    table.add_column("Episode")
                    codes = sorted(
                        {
                            c.split()[0]
                            for r in rows
                            if isinstance(r, list)
                            for c in r
                            if c.strip()
                        }
                    )
                    for code in codes:
                        table.add_column(Text(code))
                    table.add_column("Status")
                    for ep, r in zip(episodes, rows):
                        vals = r if isinstance(r, list) else []
                        table.add_row(
                            str(ep.number),
                            *[
                                "✓"
                                if c in vals
                                else "MT"
                                if c + " (MT)" in vals
                                else "—"
                                for c in codes
                            ],
                            Text(
                                safe_error(r)
                                if isinstance(r, Exception)
                                else "OK"
                                if vals
                                else "Empty"
                            ),
                        )
                    console.print(table)
                    return {
                        "series": series.series_title,
                        "status": "Partial"
                        if missing
                        or incomplete
                        or any(isinstance(r, Exception) for r in rows)
                        else "Done",
                        "tracks": [
                            r if isinstance(r, list) else safe_error(r) for r in rows
                        ],
                    }
            if interactive and not Confirm.ask(
                f"\nDownload [bold]{len(episodes)}[/] {'episode' if len(episodes) == 1 else 'episodes'} in [bold]{', '.join(langs)}[/]?",
                default=True,
                console=console,
            ):
                console.print("[yellow]Cancelled.[/]")
                return {"series": series.series_title, "status": "Cancelled"}
            if (
                series.platform == "direct"
                and interactive
                and not args.lang
                and langs[0] not in ("all", "default")
            ):
                provider.samples[episodes[0].video_id][1][0].code = langs[0]
            args.lang = ",".join(langs)
            args.episodes = spec
            folder = args.out.expanduser().resolve() / sanitize_filename(
                series.series_title
            )
            folder.mkdir(parents=True, exist_ok=True)
            pad = max(2, len(str(max(max(numbers), target or 0))))
            run_id = history.start(url, args)
            jobs = [EpisodeJob(ep) for ep in episodes]
            try:
                if series.platform in ("youku", "wetv") and (
                    args.validate
                    or any(
                        not skipped(
                            args, history, series, folder, j.episode, langs, pad
                        )
                        for j in jobs
                    )
                ):
                    await provider.browser()
                if (
                    not args.pipe_controls
                    and os.name == "nt"
                    and sys.stdin
                    and sys.stdin.isatty()
                ):
                    console.print(
                        "P pause/resume   S skip   R retry failed   L log   Q stop",
                        style=C_HINT,
                    )
                    # Never let msvcrt consume input intended for Rich prompts.
                    monitor = asyncio.create_task(controls.monitor(False))

                    async def stop_monitor():
                        monitor.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await monitor

                    stack.push_async_callback(stop_monitor)
                async with httpx.AsyncClient(
                    follow_redirects=True,
                    timeout=args.timeout,
                    headers={"User-Agent": session.headers["User-Agent"]},
                    limits=httpx.Limits(max_connections=args.http_workers),
                ) as client:
                    downloader = Downloader(args, client)
                    await run_jobs(
                        args,
                        provider,
                        downloader,
                        series,
                        folder,
                        langs,
                        pad,
                        jobs,
                        controls,
                    )
            except Exception as exc:
                for job in jobs:
                    if job.status not in FINISHED_STATUSES:
                        finish(job, "Failed", safe_error(exc))
        font_rows, missing_fonts = [], set()
        if not controls.stop and not args.no_fonts and any(folder.glob("*.ass")):
            try:
                font_rows, missing_fonts = await asyncio.to_thread(
                    gather_fonts, session, folder, args.font_workers
                )
                show_fonts(font_rows)
            except Exception as exc:
                missing_fonts.add(safe_error(exc))
                console.print(Text("Font collection failed: " + safe_error(exc)))
    results = [
        {
            "episode": j.episode.number,
            "status": j.status,
            "files": [p.name for p in j.saved_files],
            "error": j.error,
            "validation": j.checks,
        }
        for j in jobs
    ]
    status = (
        "Partial"
        if incomplete
        or missing
        or missing_fonts
        or any(j.status not in ("Done", "Skipped") for j in jobs)
        else "Done"
    )
    report = {
        "series": series.series_title,
        "run": run_id,
        "status": status,
        "folder": str(folder),
        "missing_episodes": missing,
        "incomplete_discovery": incomplete,
        "jobs": results,
        "fonts": font_rows,
        "missing_fonts": sorted(missing_fonts),
        "seconds": round(time.monotonic() - start, 2),
    }
    history.finish(run_id, report)
    if args.validate:
        for job in jobs:
            for name, check in job.checks.items():
                console.print(Text(name + "  " + json.dumps(check)))
    summary = "   ".join(
        f"{state}: {sum(j.status == state for j in jobs)}"
        for state in FINISHED_STATUSES
        if any(j.status == state for j in jobs)
    )
    console.print(
        Panel(
            Text(f"{folder}\n{summary}\n{report['seconds']}s   Run #{run_id}"),
            title=status,
        )
    )
    return report


def show_fonts(rows):
    if rows:
        table = new_table()
        for col in ("Font", "Status", "Source"):
            table.add_column(col)
        for row in rows:
            table.add_row(*(Text(c) for c in row))
        console.print(table)


# ---------------------------------------------------------------- CLI
REPLAY = {
    "format",
    "delay",
    "encoding",
    "remove_duplicates",
    "clean",
    "no_mt",
    "no_fonts",
    "name",
    "season",
    "legacy_names",
    "out",
    "lang",
    "episodes",
    "external",
    "validate",
}
DEFAULTS = {
    "lang": None,
    "episodes": None,
    "format": "auto",
    "workers": DEFAULT_WORKERS,
    "http_workers": 16,
    "segment_workers": 6,
    "browser_workers": 4,
    "font_workers": 4,
    "timeout": 12,
    "page_timeout": 24,
    "retries": 3,
    "cache_minutes": 10,
    "season": 1,
    "name": "",
    "delay": 0.0,
    "encoding": None,
    "out": str(Path.cwd()),
    "legacy_names": False,
    "no_fonts": False,
    "no_mt": False,
    "clean": False,
    "remove_duplicates": False,
    "validate": False,
    "no_pause": False,
}
CONFIG = """# SubGrab preferences. Command-line options override these values.
# lang = "en,chs"
# out = 'D:\\Subtitles'
format = "auto"
workers = 6
browser_workers = 4
font_workers = 4
http_workers = 16
segment_workers = 6
timeout = 12
page_timeout = 24
retries = 3
cache_minutes = 10
no_mt = false
no_fonts = false
"""


def parser_for(argv):
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument(
        "--config", type=Path, help="TOML preferences (default ~/.subgrab/config.toml)"
    )
    config = pre.parse_known_args(argv)[0].config
    path = config or STATE_DIR / "config.toml"
    defaults = DEFAULTS.copy()
    if (config and "--init-config" not in argv) or path.is_file():
        prefs = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        for key, val in prefs.items():
            if key not in defaults:
                pre.error(f"Unknown preference {key}")
            sample = defaults[key]
            if type(val) is not type(sample if sample is not None else "") and not (
                key == "delay" and type(val) is int
            ):
                pre.error(f"Invalid type for {key}")
        defaults.update(prefs)
    if workers := os.getenv("SUBGRAB_WORKERS") or os.getenv("YOUKU_SUB_WORKERS"):
        defaults["workers"] = int(workers)
    p = argparse.ArgumentParser(
        prog="SubGrab",
        description="Download, verify and convert subtitles.",
        epilog=f"Created by {AUTHOR}  |  {COMMUNITY} on Discord  {DISCORD_URL}",
        parents=[pre],
    )
    p.add_argument("--version", action="version", version="SubGrab " + VERSION)
    p.add_argument(
        "url",
        nargs="?",
        help="Episode URL, direct subtitle link or local subtitle file",
    )
    p.add_argument(
        "-l", "--lang", help="en, chs, cht, en,ja, default or all (default en)"
    )
    p.add_argument("-e", "--episodes", help="1-12,15 or all")
    p.add_argument("-o", "--out", type=Path, help="Base output directory")
    p.add_argument(
        "--format",
        choices=["auto", "original", "both", "srt", "ass", "vtt"],
        help="ASS and VTT require a matching source",
    )
    p.add_argument("--srt", action="store_true", help="Alias for --format srt")
    p.add_argument(
        "--name",
        help="Filename template without extension, e.g. {title} S{season:02}E{episode:02}.{lang}",
    )
    p.add_argument("--season", type=int)
    p.add_argument(
        "--delay", type=float, help="Shift timestamps by seconds (negative allowed)"
    )
    p.add_argument("--encoding", choices=["utf-8", "utf-8-sig", "utf-16"])
    p.add_argument("--batch", type=Path, help="UTF-8 text file of sources")
    p.add_argument("--report", type=Path, help="Write JSON results")
    p.add_argument("--fonts-only", type=Path, help="Scan a directory of ASS files")
    p.add_argument(
        "--retry-failed",
        nargs="?",
        const=0,
        type=int,
        metavar="RUN",
        help="Retry a run, default latest incomplete",
    )
    p.add_argument("-w", "--workers", type=int, help="Concurrent episodes")
    for opt in (
        "http-workers",
        "segment-workers",
        "browser-workers",
        "font-workers",
        "retries",
        "timeout",
        "page-timeout",
        "cache-minutes",
    ):
        p.add_argument("--" + opt, type=int)
    for opt, desc in {
        "clean": "Normalize whitespace",
        "remove-duplicates": "Remove identical cues",
        "validate": "Print quality checks",
        "legacy-names": "Omit language in single-language filenames",
        "no-mt": "Exclude automatic captions",
        "no-fonts": "Skip ASS font collection",
        "no-pause": "Do not wait for Enter on exit",
    }.items():
        p.add_argument("--" + opt, action="store_true", help=desc)
    for opt, desc in {
        "overwrite": "Replace existing outputs",
        "new-only": "Refresh discovery and skip verified downloads",
        "list-tracks": "Show available languages by episode",
        "history": "Show previous runs",
        "init-config": "Create a starter preferences file",
        "install-browser": "Install Playwright Chromium for Youku and WeTV",
        "check-browser": "Check Chromium startup without contacting a website",
        "gui": "Open desktop queue",
        "external": "Use optional yt-dlp for public captions",
        "self-test": "Run offline regression tests",
        "log": "Save diagnostics in the state directory",
    }.items():
        p.add_argument("--" + opt, action="store_true", help=desc)
    for opt in ("mt", "fonts", "pause"):
        p.add_argument(
            "--" + opt,
            dest="no_" + opt,
            action="store_false",
            help="Override no_" + opt + " preference",
        )
    for opt in ("clean", "remove-duplicates", "validate", "legacy-names"):
        p.add_argument(
            "--no-" + opt,
            dest=opt.replace("-", "_"),
            action="store_false",
            help="Override preferences",
        )
    p.add_argument("--pipe-controls", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(**defaults)
    args = p.parse_args(argv)
    args.out = Path(args.out).expanduser()
    if args.srt:
        args.format = "srt"
    if args.format not in {
        "auto",
        "original",
        "both",
        "srt",
        "ass",
        "vtt",
    } or args.encoding not in {None, "utf-8", "utf-8-sig", "utf-16"}:
        p.error("Invalid format or encoding")
    if (
        not math.isfinite(args.delay)
        or abs(args.delay) > 86400
        or args.cache_minutes < 0
    ):
        p.error("Delay must be within one day and cache lifetime non-negative")
    for opt, high in (
        ("workers", 64),
        ("browser_workers", 16),
        ("font_workers", 8),
        ("http_workers", 64),
        ("segment_workers", 32),
        ("timeout", 600),
        ("page_timeout", 600),
        ("retries", 6),
        ("season", 999),
    ):
        if not 1 <= getattr(args, opt) <= high:
            p.error(f"{opt} must be 1–{high}")
    if args.new_only and args.overwrite:
        p.error("--new-only conflicts with --overwrite")
    if (
        sum(
            v is not None
            for v in (args.url, args.batch, args.retry_failed, args.fonts_only)
        )
        > 1
    ):
        p.error("Specify one source, --batch, --retry-failed or --fonts-only")
    if args.report and (args.report.suffix.lower() != ".json" or args.report.exists()):
        p.error("Choose a new .json report path")
    return args


async def run(args, history, interactive):
    if not args.pipe_controls:
        console.print(Rule(f"SubGrab {VERSION}", style=C_RULE))
        credits = Text("Created by ")
        credits.append(AUTHOR, style=f"bold cyan link {AUTHOR_URL}")
        credits.append(f"  ·  {COMMUNITY}  ")
        credits.append(DISCORD_URL, style=f"underline link {DISCORD_URL}")
        console.print(credits)
    if args.history:
        history.show()
        return 0
    if args.fonts_only:
        if not args.fonts_only.is_dir():
            raise ValueError("Expected an ASS folder")
        with create_http_session("SubGrab/" + VERSION) as session:
            rows, missing = await asyncio.to_thread(
                gather_fonts, session, args.fonts_only, args.font_workers
            )
        show_fonts(rows)
        if args.report:
            atomic_write(args.report, json.dumps(rows, indent=2).encode())
        return 2 if missing else 0
    if args.retry_failed is not None:
        args.url, opts = history.retry(args.retry_failed)
        vars(args).update(opts)
    if args.batch:
        sources = [
            l.strip()
            for l in args.batch.read_text(encoding="utf-8-sig").splitlines()
            if l.strip() and not l.lstrip().startswith("#")
        ]
    else:
        if not args.url:
            console.print(
                "Paste a Youku, WeTV or Bilibili.tv episode URL, or enter a subtitle file path."
            )
        sources = [
            args.url or Prompt.ask("Episode URL or subtitle file", console=console)
        ]
    if not sources or not sources[0].strip():
        raise ValueError("No sources supplied")
    reports = []
    controls = Controls()
    monitor = (
        asyncio.create_task(controls.monitor(True)) if args.pipe_controls else None
    )
    try:
        for source in sources:
            if controls.stop:
                break
            try:
                report = await workflow(
                    source,
                    argparse.Namespace(**vars(args)),
                    history,
                    controls,
                    interactive,
                )
            except Exception as exc:
                console.print(Text(safe_error(exc), style="red"))
                LOGGER.error(safe_error(exc))
                report = {"status": "Failed", "error": safe_error(exc)}
            reports.append(report)
            if args.report:
                atomic_write(
                    args.report,
                    json.dumps(reports, ensure_ascii=False, indent=2).encode(),
                )
    finally:
        if monitor:
            monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await monitor
    if controls.stop:
        return 130
    return 0 if all(r["status"] in ("Done", "Cancelled") for r in reports) else 2


def desktop(defaults):
    import tkinter as tk
    import webbrowser
    from tkinter import filedialog, ttk

    root = tk.Tk()
    root.title(f"SubGrab {VERSION}")
    root.geometry("840x650")
    main = ttk.Frame(root, padding=16)
    main.pack(fill="both", expand=True)
    main.columnconfigure(1, weight=1)
    main.rowconfigure(6, weight=1)
    ttk.Label(main, text="SubGrab", font=("Segoe UI", 20, "bold")).grid(
        row=0, column=0, sticky="w"
    )
    ttk.Label(main, text="One episode URL or subtitle file per line").grid(
        row=0, column=1, sticky="w"
    )
    urls = tk.Text(main, height=5, wrap="none")
    urls.grid(row=1, column=0, columnspan=4, sticky="ew", pady=8)
    out = tk.StringVar(value=str(defaults.out))
    lang = tk.StringVar(value=defaults.lang or "en")
    episodes = tk.StringVar(value=defaults.episodes or "all")
    fmt = tk.StringVar(value=defaults.format)
    for n, (title, var) in enumerate(
        (("Save to", out), ("Languages", lang), ("Episodes", episodes)), 2
    ):
        ttk.Label(main, text=title).grid(row=n, column=0, sticky="w")
        ttk.Entry(main, textvariable=var).grid(
            row=n, column=1, sticky="ew", padx=6, pady=4
        )
    ttk.Button(
        main,
        text="Browse",
        command=lambda: out.set(filedialog.askdirectory() or out.get()),
    ).grid(row=2, column=2)
    ttk.Button(
        main,
        text="Add files",
        command=lambda: [
            urls.insert("end", f + "\n") for f in filedialog.askopenfilenames()
        ],
    ).grid(row=2, column=3)
    ttk.Combobox(
        main,
        values=["auto", "both", "original", "srt", "ass", "vtt"],
        textvariable=fmt,
        state="readonly",
        width=10,
    ).grid(row=3, column=2)
    human = tk.BooleanVar(value=defaults.no_mt)
    fonts = tk.BooleanVar(value=not defaults.no_fonts)
    ttk.Checkbutton(main, text="Exclude MT", variable=human).grid(row=4, column=2)
    ttk.Checkbutton(main, text="Gather fonts", variable=fonts).grid(row=4, column=3)
    bar = ttk.Frame(main)
    bar.grid(row=5, column=0, columnspan=4, sticky="ew", pady=8)
    output = tk.Text(
        main,
        bg="#101922",
        fg="#e3eff5",
        font=("Consolas", 10),
        wrap="word",
        state="disabled",
    )
    output.grid(row=6, column=0, columnspan=4, sticky="nsew")
    footer = ttk.Frame(main)
    footer.grid(row=7, column=0, columnspan=4, sticky="ew", pady=(10, 0))
    ttk.Label(footer, text=f"Created by {AUTHOR}").pack(side="left")
    ttk.Button(
        footer,
        text=f"Join {COMMUNITY} on Discord",
        command=lambda: webbrowser.open_new_tab(DISCORD_URL),
    ).pack(side="right")
    events = queue.Queue()
    proc = None

    def send(key):
        if proc and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.stdin.write(key + "\n")
                proc.stdin.flush()

    def start(mode):
        nonlocal proc
        if proc and proc.poll() is None:
            return
        items = [x.strip() for x in urls.get("1.0", "end").splitlines() if x.strip()]
        if not items and mode not in ("--history", "--retry-failed"):
            events.put("Add a URL or file first.\n")
            return
        base = (
            [sys.executable]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-u", str(Path(__file__).resolve())]
        )
        cmd = base + ["--pipe-controls", "--no-pause"]
        if defaults.config:
            cmd.extend(["--config", str(defaults.config)])
        tmp = None
        if mode in ("--history", "--retry-failed"):
            cmd.append(mode)
        else:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", delete=False
            ) as fh:
                fh.write("\n".join(items))
                tmp = Path(fh.name)
            cmd += [
                "--batch",
                str(tmp),
                "-o",
                out.get(),
                "-l",
                lang.get(),
                "-e",
                episodes.get(),
                "--format",
                fmt.get(),
                "--no-mt" if human.get() else "--mt",
                "--fonts" if fonts.get() else "--no-fonts",
            ]
            if mode:
                cmd.append(mode)
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={
                **os.environ,
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
                "COLUMNS": "110",
            },
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

        def reader(child):
            try:
                for line in child.stdout:
                    events.put(line)
                events.put(f"Exit code {child.wait()}\n")
            finally:
                if tmp:
                    tmp.unlink(missing_ok=True)

        threading.Thread(target=reader, args=(proc,), daemon=True).start()

    def refresh():
        output.configure(state="normal")
        while not events.empty():
            output.insert("end", events.get())
            output.see("end")
        output.configure(state="disabled")
        root.after(100, refresh)

    for label, mode in (
        ("Download", ""),
        ("Languages", "--list-tracks"),
        ("New only", "--new-only"),
        ("History", "--history"),
        ("Retry failed", "--retry-failed"),
    ):
        ttk.Button(bar, text=label, command=lambda m=mode: start(m)).pack(
            side="left", padx=2
        )
    for label, key in (("Pause / Resume", "p"), ("Skip", "s"), ("Stop", "q")):
        ttk.Button(bar, text=label, command=lambda k=key: send(k)).pack(
            side="left", padx=2
        )

    def close():
        if proc and proc.poll() is None:
            send("q")
            root.after(300, close)
        else:
            root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    root.mainloop()


def self_test():
    """Run self-contained regression checks without contacting providers."""
    import unittest
    from unittest.mock import patch

    ass = (
        "[Script Info]\nTitle: Test\n[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Demo\n"
        "[Events]\nFormat: Start, End, Style, Text\n"
        "Dialogue: 0:00:01.00,0:00:02.00,Default,{\\i1}Hello, 世界{\\i0}\\NSecond line\n"
    )
    vtt = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000 align:start\n<c.yellow>Hello</c>\n"

    class Regression(unittest.TestCase):
        def test_frozen_browser_cache(self):
            with patch.object(sys, "frozen", True, create=True), patch.dict(os.environ):
                os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
                configure_browser_cache()
                cache = Path(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
                self.assertEqual(cache.name, "ms-playwright")
                if sys.platform == "win32":
                    self.assertEqual(
                        cache, Path(os.environ["LOCALAPPDATA"]) / "ms-playwright"
                    )
                os.environ["PLAYWRIGHT_BROWSERS_PATH"] = "custom-cache"
                configure_browser_cache()
                self.assertEqual(os.environ["PLAYWRIGHT_BROWSERS_PATH"], "custom-cache")

        def test_guided_prompts(self):
            ep = Episode(1, "vid", "https://example.org", "EP1", platform="wetv")
            output = io.StringIO()
            with (
                patch.object(
                    sys.modules[__name__], "console", Console(file=output, width=120)
                ),
                patch.object(
                    Prompt,
                    "ask",
                    side_effect=["1", "en,chs", "99", "invalid", "1-3,15"],
                ),
            ):
                self.assertEqual(
                    ask_languages(ep, ["en", "chs", "ja (MT)"], False), ["en", "chs"]
                )
                self.assertEqual(ask_episodes(set(range(1, 16))), "1-3,15")
            for hint in (
                "Tracks on EP1",
                "Machine translations",
                "1-12,15",
                "Enter for all",
                "Enter for English",
            ):
                self.assertIn(hint, output.getvalue())

        def test_language_filters(self):
            mt = SubtitleTrack("en", "English", "x", True)
            human = replace(mt, auto_translation=False)
            self.assertFalse(select_tracks([mt], ["en"], True))
            self.assertFalse(select_tracks([mt], ["all"], True))
            self.assertEqual(select_tracks([mt, human], ["all"]), [human])
            self.assertEqual(parse_langs_input("zh-hans,eng,EN"), ["chs", "en"])

        def test_validation(self):
            self.assertFalse(is_valid_ass_bytes(b"[Script Info]\nTitle: demo\n"))
            self.assertFalse(is_valid_subtitle_bytes(b"not time --> no time", "srt"))
            self.assertFalse(
                is_valid_subtitle_bytes(b"1\n00:00:02,000 --> 00:00:01,000\nHi", "srt")
            )
            self.assertTrue(is_valid_subtitle_bytes(vtt, "vtt"))

        def test_ass(self):
            output = convert_ass_to_srt(ass.encode("utf-16")).decode()
            self.assertIn("<i>Hello, 世界</i>\nSecond line", output)
            self.assertNotIn(r"\i", output)
            self.assertEqual(ass_text(r"{\p1}m 0 2 l 2 3{\p0}Sign"), "Sign")

        def test_timing(self):
            cues, head = read_cues(vtt, "vtt")
            result = render(cues * 2, head, "srt", 500, True, True)
            self.assertEqual(result, "1\n00:00:01,500 --> 00:00:02,500\nHello\n")
            self.assertEqual(timestamp(3599999, "ass"), "1:00:00.00")
            self.assertRaises(ValueError, render, cues, head, "srt", -5000)

        def test_bilibili_json(self):
            result = convert_bili_json_to_srt(
                b'{"body":[{"from":1.5,"to":2,"content":"Hello"}]}'
            )
            self.assertIn(b"00:00:01,500", result)

        def test_playlists(self):
            def segment(t):
                return vtt.replace(
                    b"WEBVTT",
                    f"WEBVTT\nX-TIMESTAMP-MAP=LOCAL:00:00:00.000,MPEGTS:{t}".encode(),
                )

            result = merge_segments(
                [
                    (segment(0), 0, False),
                    (segment(900000), 10000, False),
                    (segment(0), 20000, True),
                ],
                "vtt",
            )
            self.assertIn(b"00:00:11.000", result)
            self.assertIn(b"00:00:21.000", result)

        def test_discovery(self):
            url = "https://www.youku.tv/v/v_show/id_X123456789.html"
            self.assertFalse(
                discover_series_from_html("<title>Episode 17</title>", url).episodes
            )
            self.assertFalse(detect_platform("https://notwetv.vip/play/abcdefghijkl"))
            self.assertEqual(episode_numbers("1-3", {1, 3}), ([1, 3], [2]))
            self.assertIsNone(parse_episode_selection("1-999999999", {1}))

        def test_manifests(self):
            self.assertEqual(
                parse_ups_subtitles({"data": {"error": {"message": "failed"}}}),
                (False, []),
            )
            self.assertEqual(
                parse_ups_subtitles({"data": {"subtitle": []}}), (True, [])
            )
            self.assertEqual(parse_wetv_getvinfo({"vl": {}}), (False, []))
            _, tracks = parse_wetv_getvinfo(
                {"sfl": {"fi": [{"lang": "en", "url": "//example.com/en.vtt.m3u8"}]}}
            )
            self.assertTrue(tracks[0].is_m3u8)

        def test_fonts(self):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "file.ass"
                path.write_text(ass, encoding="utf-8")
                self.assertEqual(collect_required_fonts(path.parent), {"Demo"})

        def test_pipeline(self):
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                path = folder / "demo.ass"
                path.write_bytes(ass.encode("utf-16"))
                history = History(":memory:")
                self.addCleanup(history.db.close)

                def execute(*opts):
                    args = parser_for([str(path), "--no-fonts", "--out", tmp, *opts])
                    return asyncio.run(
                        workflow(str(path), args, history, Controls(), False)
                    )

                with patch.object(
                    sys.modules[__name__],
                    "console",
                    Console(file=io.StringIO(), width=120),
                ):
                    first = execute("--format", "both")
                    self.assertEqual(first["status"], "Done")
                    self.assertTrue((folder / "demo" / "EP01.en.srt").exists())
                    self.assertEqual(execute()["jobs"][0]["status"], "Skipped")
                    self.assertEqual(execute("-l", "ja")["jobs"][0]["status"], "Done")
                    self.assertEqual(
                        execute("-l", "en,ja")["jobs"][0]["status"], "Partial"
                    )
                    self.assertEqual(execute("-e", "1-2")["missing_episodes"], [2])
                    path2 = folder / "demo" / "EP01.en.ass"
                    path2.write_bytes(b"edited")
                    self.assertEqual(execute()["jobs"][0]["status"], "Failed")
                    self.assertEqual(path2.read_bytes(), b"edited")
                    self.assertEqual(execute("--overwrite")["status"], "Done")

        def test_font_weight_and_style(self):
            info = {"names": ["Demo"], "italic": True, "weight": 700, "variable": False}
            self.assertEqual(font_score(info, "Demo Bold Italic")[:2], (0, 0))
            self.assertNotEqual(font_score(info, "Demo")[:2], (0, 0))
            info["variable"] = True
            self.assertEqual(font_score(info, "Demo Light Italic")[:2], (0, 0))

        def test_config_and_defaults(self):
            args = parser_for(["example.srt"])
            self.assertFalse(
                args.no_mt or args.no_fonts or args.clean or args.remove_duplicates
            )
            with tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / "prefs.toml"
                file.write_text('lang="ja"\nno_mt=true\n', encoding="utf-8")
                args = parser_for(["--config", str(file), "--mt", "--lang", "en"])
                self.assertFalse(args.no_mt)
                self.assertEqual(args.lang, "en")

        def test_network(self):
            def handler(request):
                if request.url.path == "/list.m3u8":
                    return httpx.Response(
                        200, text="#EXTM3U\n#EXTINF:1,\na.vtt\n#EXTINF:1,\nb.vtt"
                    )
                return httpx.Response(200, content=vtt)

            async def exercise():
                args = parser_for([])
                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    downloader = Downloader(args, client)
                    tr = SubtitleTrack(
                        "en",
                        "en",
                        "https://example.org/list.m3u8",
                        ext="vtt",
                        is_m3u8=True,
                    )
                    data = await downloader.download(tr, "")
                    self.assertEqual(data.count(b"-->"), 1)

            asyncio.run(exercise())

    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.dict(os.environ, {"SUBGRAB_WORKERS": "2"}),
        patch.object(sys.modules[__name__], "STATE_DIR", Path(tmp)),
    ):
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(Regression)
        return int(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())


async def check_browser():
    from playwright.async_api import async_playwright

    configure_browser_cache()
    async with async_playwright() as pw:
        browser = await launch_browser(pw, False)
        try:
            page = await browser.new_page()
            await page.set_content("<title>SubGrab</title>")
            if await page.title() != "SubGrab":
                raise RuntimeError("Chromium did not load the local test page")
            console.print(f"Chromium {browser.version} is ready.")
        finally:
            await browser.close()
    return 0


def main():
    global REQUEST_TIMEOUT
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    args = parser_for(sys.argv[1:])
    REQUEST_TIMEOUT = args.timeout
    if args.self_test:
        return self_test()
    if args.install_browser:
        return install_browser()
    if args.check_browser:
        try:
            return asyncio.run(check_browser())
        except Exception as exc:
            console.print(Text(safe_error(exc), style="red"))
            return 1
    if args.gui:
        desktop(args)
        return 0
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    if args.init_config:
        with (args.config or STATE_DIR / "config.toml").open(
            "x", encoding="utf-8"
        ) as f:
            f.write(CONFIG)
        return 0
    if args.log:
        LOGGER.setLevel(logging.DEBUG)
        LOGGER.addHandler(
            logging.FileHandler(STATE_DIR / "subgrab.log", encoding="utf-8")
        )
    interactive = not (
        args.url
        or args.batch
        or args.history
        or args.fonts_only
        or args.retry_failed is not None
    )
    history = History(STATE_DIR / "history.sqlite3")
    try:
        return asyncio.run(run(args, history, interactive))
    finally:
        history.db.close()
        if interactive and not args.no_pause and sys.stdin.isatty():
            with contextlib.suppress(EOFError):
                input("Press Enter to exit...")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, sqlite3.Error, EOFError) as exc:
        console.print(Text(safe_error(exc), style="red"))
        sys.exit(1)
