from __future__ import annotations

import json
import shutil
import subprocess
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import Dict
from collections import OrderedDict

from .utils import SUB_EXTS, NFO_EXTS


# ============== FFPROBE & SIDECARS WITH THREAD SAFETY ==============

# cache LRU-like con limite di 500 entry (previene memory leak)
class LRUCache:
    def __init__(self, maxsize=500):
        self.maxsize = maxsize
        self.cache = OrderedDict()
        self.lock = threading.Lock()
    
    def get(self, key):
        with self.lock:
            if key not in self.cache:
                return None
            self.cache.move_to_end(key)
            return self.cache[key]
    
    def set(self, key, value):
        with self.lock:
            if key in self.cache:
                self.cache.move_to_end(key)
            self.cache[key] = value
            if len(self.cache) > self.maxsize:
                self.cache.popitem(last=False)

_META_CACHE = LRUCache(maxsize=500)
_SIDECAR_CACHE = LRUCache(maxsize=300)


def ffprobe_executable() -> str:
    """Return bundled ffprobe when available, otherwise the PATH executable."""
    root = Path(__file__).resolve().parent.parent
    bundled = root / "ffmpeg" / "bin" / "ffprobe.exe"
    if bundled.exists():
        return str(bundled)
    return shutil.which("ffprobe") or "ffprobe"


@lru_cache(maxsize=1)
def ffprobe_available() -> bool:
    try:
        subprocess.run([ffprobe_executable(), "-version"], capture_output=True, timeout=3)
        return True
    except Exception:
        return False


def _ffprobe_meta_raw(p: Path) -> dict:
    base = {
        "title": "",
        "show": "",
        "series": "",
        "album": "",
        "season": None,
        "episode": None,
        "date": "",
        "tags": {"tmdb_id": "", "tvdb_id": "", "imdb_id": ""},
    }
    if not ffprobe_available():
        return base
    try:
        cmd = [
            ffprobe_executable(),
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_entries",
            "format_tags=title,show,series,album,date,season_number,episode_sort,episode_id,IMDB,TMDB,TVDB",
            str(p),
        ]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=10
        )
        if proc.returncode != 0:
            return base
        data = json.loads(proc.stdout or "{}")
        tags = (data.get("format", {}) or {}).get("tags", {}) or {}

        def g(*keys):
            for k in keys:
                if k in tags and tags[k] is not None:
                    return str(tags[k])
            return ""

        base["title"] = g("title", "TITLE")
        base["show"] = g("show", "SHOW", "show_name")
        base["series"] = g("series", "SERIES")
        base["album"] = g("album", "ALBUM")
        base["date"] = g("date", "DATE", "year", "YEAR")
        s = g("season_number", "SEASON_NUMBER")
        e = g("episode_sort", "EPISODE_SORT", "episode_id", "EPISODE_ID")
        base["season"] = int(s) if s.isdigit() else None
        base["episode"] = int(e) if e.isdigit() else None
        base["tags"]["imdb_id"] = g("IMDB", "imdb", "IMDB_ID")
        base["tags"]["tmdb_id"] = g("TMDB", "tmdb", "TMDB_ID")
        base["tags"]["tvdb_id"] = g("TVDB", "tvdb", "TVDB_ID")
    except Exception:
        pass
    return base


def ffprobe_meta(p: Path) -> dict:
    """Versione cache-ata di ffprobe_meta (thread-safe, LRU limitato)."""
    cached = _META_CACHE.get(p)
    if cached is not None:
        return cached
    meta = _ffprobe_meta_raw(p)
    _META_CACHE.set(p, meta)
    return meta


def _read_sidecar_raw(p: Path) -> dict:
    info = {
        "nfo": {
            "title": "",
            "season": None,
            "episode": None,
            "tmdb_id": "",
            "tvdb_id": "",
            "imdb_id": "",
        },
        "subtitles": [],
    }
    try:
        parent = p.parent
        entries = list(parent.iterdir())  # leggiamo UNA volta la cartella

        # cerca NFO / XML
        for f in entries:
            if f.is_file() and f.suffix.lower() in NFO_EXTS:
                try:
                    txt = f.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    txt = ""
                if txt:

                    def _first(pattern, flags=0):
                        m = re.search(pattern, txt, flags)
                        return m.group(1).strip() if m else ""

                    title = _first(
                        r"<title>(.*?)</title>", flags=re.S | re.I
                    ) or _first(r"<showtitle>(.*?)</showtitle>", flags=re.S | re.I)
                    tmdb_id = _first(r"<tmdbid>(.*?)</tmdbid>", re.I) or _first(
                        r"<tmdb_id>(.*?)</tmdb_id>", re.I
                    )
                    tvdb_id = _first(r"<tvdbid>(.*?)</tvdbid>", re.I) or _first(
                        r"<tvdb_id>(.*?)</tvdb_id>", re.I
                    )
                    imdb_id = _first(r"<imdbid>(.*?)</imdbid>", re.I) or _first(
                        r"<imdb_id>(.*?)</imdb_id>", re.I
                    )
                    season = _first(r"<season>(\d+)</season>", re.I)
                    episode = _first(r"<episode>(\d+)</episode>", re.I)
                    info["nfo"] = {
                        "title": title or "",
                        "season": int(season) if season.isdigit() else None,
                        "episode": int(episode) if episode.isdigit() else None,
                        "tmdb_id": tmdb_id or "",
                        "tvdb_id": tvdb_id or "",
                        "imdb_id": imdb_id or "",
                    }
                    break

        # sottotitoli
        subs = [x.name for x in entries if x.is_file() and x.suffix.lower() in SUB_EXTS]
        info["subtitles"] = subs
    except Exception:
        pass
    return info


def read_sidecar(p: Path) -> dict:
    """Versione cache-ata di read_sidecar (thread-safe, LRU limitato)."""
    cached = _SIDECAR_CACHE.get(p)
    if cached is not None:
        return cached
    data = _read_sidecar_raw(p)
    _SIDECAR_CACHE.set(p, data)
    return data


from .tmdb_client import tmdb_ping, tmdb_search, tmdb_resolve_with_ids
