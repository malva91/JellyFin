from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple


def _load_env_file_early(path: Path | str = ".env") -> None:
    env_path = Path(path)
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and not os.environ.get(key):
                os.environ[key] = value
    except Exception:
        pass


def _env_int(name: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except Exception:
        value = default
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


_load_env_file_early()

# ================= Base config =================
API_TIMEOUT = _env_int("API_TIMEOUT", 6, minimum=1, maximum=_env_int("API_TIMEOUT_MAX", 6, minimum=1))
TMDB_RETRIES = _env_int("TMDB_RETRIES", 1, minimum=1, maximum=3)
AI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
AI_TEMPERATURE = float(os.getenv("OPENAI_TEMPERATURE", "0.1"))
AI_BATCH = _env_int(
    "OPENAI_BATCH_SIZE",
    15,
    minimum=1,
    maximum=_env_int("OPENAI_BATCH_MAX", 15, minimum=1),
)
AI_MAX_OUTPUT_TOKENS = int(os.getenv("OPENAI_MAX_OUTPUT_TOKENS", "1800"))
AI_EVIDENCE_MODE = os.getenv("OPENAI_EVIDENCE_MODE", "compact").lower()
AI_MIN_CONF_TITLE = 0.75
AI_MIN_CONF_SE = 0.75

VIDEO_EXTS = {
    ".mkv",
    ".mp4",
    ".avi",
    ".mov",
    ".m4v",
    ".wmv",
    ".flv",
    ".webm",
    ".ts",
    ".m2ts",
    ".mpg",
    ".mpeg",
    ".mp2",
    ".mpe",
}

SUB_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
NFO_EXTS = {".nfo", ".xml"}
IGNORED_DIRS = {"@eaDir", ".DS_Store", "__MACOSX", "System Volume Information"}

LANG_TAGS = {
    "ita",
    "it",
    "italian",
    "eng",
    "en",
    "english",
    "spa",
    "es",
    "spanish",
    "ger",
    "deu",
    "de",
    "german",
    "fre",
    "fra",
    "fr",
    "french",
    "jpn",
    "jap",
    "jp",
    "por",
    "pt",
    "rus",
    "ru",
    "kor",
    "ko",
    "chi",
    "zh",
    "dut",
    "nl",
    "swe",
    "nor",
    "fin",
    "pol",
    "multi",
    "sub",
    "subs",
}

NOISE_SUFFIXES = {
    "realdmdj",
    "realmdj",
    "mirc",
    "mircrew",
    "mircrow",
    "licdom",
    "me7alh",
    "kontrast",
    "upscaled",
    "mux",
    "webrip",
    "webdl",
    "web-dl",
    "bdrip",
    "bluray",
    "hdtv",
    "hdrip",
    "dvdrip",
    "rip",
    "by",
    "rel",
}

SCENE_TAGS = (
    r"(?:\b(?:ITA|ENG|GER|DEU|SPA|FRA|FRE|MULTI|SUB|SUBS|DLMux|DL-Mux|Mux|"
    r"WEBDL|WEB[- ]?DL|WEBRip|BluRay|BDRip|BRRip|HDTV|CAM|TS|TC|"
    r"XviD|DivX|x264|x265|H\.?264|H\.?265|HEVC|AV1|AC3|EAC3|DDP?|AAC|DTS|"
    r"10bit|8bit|HDR10|HDR|Dolby|Vision|DV|"
    r"2160p|1080p|720p|540p|480p|4K|UHD)\b)"
)

STOPWORDS_IT = {
    "il",
    "lo",
    "la",
    "i",
    "gli",
    "le",
    "un",
    "una",
    "uno",
    "e",
    "di",
    "del",
    "della",
    "delle",
    "dei",
    "da",
    "a",
    "al",
    "allo",
    "alla",
    "agli",
    "alle",
    "con",
    "per",
    "su",
    "tra",
    "fra",
    "nel",
    "nella",
    "stagione",
    "season",
    "episodio",
    "episode",
    "ep",
    "parte",
    "part",
    "series",
}

RE_SXXEYY = re.compile(r"\b[Ss](\d{1,2})[ ._-]*[Ee]p?\.?[ ._-]?(\d{1,3})\b")
RE_XXxYY = re.compile(r"\b(\d{1,2})x(\d{1,3})\b")
RE_SEASON_WORD = re.compile(r"\b(?:season|stagione)\s*(\d{1,2})\b", re.IGNORECASE)
RE_DATE_EP = re.compile(
    r"\b(20\d{2})[ ._-]?(0?[1-9]|1[0-2])[ ._-]?(0?[1-9]|[12]\d|3[01])\b"
)
YEAR_PAT = re.compile(r"(19|20)\d{2}")
TOKEN_SPLIT = re.compile(r"[\s._\-\[\](){}]+")


def nowts() -> str:
    return datetime.now().strftime("%H:%M:%S")


def log(msg: str, level="INFO", end: str = "\n"):
    print(f"[{nowts()}] [{level}] {msg}", flush=True, end=end)


def load_env_file(path: Path | str = ".env", override: bool = False) -> None:
    """Load simple KEY=VALUE lines without requiring python-dotenv."""
    env_path = Path(path)
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and (override or not os.environ.get(key)):
                os.environ[key] = value
    except Exception as e:
        log(f"Impossibile leggere .env: {e}", "WARN")


def sanitize(name: str) -> str:
    """Normalize a string so it is safe as a file or folder name."""
    name = unicodedata.normalize("NFKD", name)
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"[\\/:*?\"<>|]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name


def is_video(p: Path) -> bool:
    return p.is_file() and p.suffix.lower() in VIDEO_EXTS


def safe_mkdir(p: Path):
    p.mkdir(parents=True, exist_ok=True)


def _episode_marker_match(text: str):
    matches = [m for pat in (RE_SXXEYY, RE_XXxYY) if (m := pat.search(text))]
    if not matches:
        return None
    return min(matches, key=lambda m: m.start())


def title_before_episode_marker(name: str) -> str:
    """For TV episodes, keep only the title before SxxEyy/1xYY."""
    stem = Path(name).stem
    m = _episode_marker_match(stem)
    if not m:
        return ""
    left = stem[: m.start()]
    left = re.sub(r"[\s._\-\[\](){}]+$", "", left)
    return scene_clean(left)


def filename_show_guess(fname: str) -> str:
    """Fast local title guess from a filename."""
    stem = Path(fname).stem
    tv_title = title_before_episode_marker(stem)
    if tv_title:
        return tv_title
    left = stem.split(" - ", 1)[0]
    return scene_clean(left)


def local_clean_title(stem: str) -> str:
    """Remove release tags, S/E markers and common scene noise."""
    t = stem
    m = _episode_marker_match(t)
    if m:
        t = t[: m.start()]
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"\([^)]*\)", " ", t)
    t = re.sub(r"\b(\d{1,2})x(\d{1,3})\b", " ", t)
    if " - " in t:
        t = t.split(" - ", 1)[0]
    t = re.sub(SCENE_TAGS, " ", t, flags=re.I)
    t = re.sub(
        r"\b(2160p|1080p|720p|x264|x265|h\.?26[45]|hevc|aac|dts|bdrip|webrip|web[-\s]?dl|bluray|hdr)\b",
        " ",
        t,
        flags=re.I,
    )
    t = re.sub(r"[_\.\-]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -._ ")
    return t


def strip_trailing_noise(title: str) -> str:
    tokens = title.split()
    if not tokens:
        return title

    for i, t in enumerate(tokens):
        if YEAR_PAT.fullmatch(t):
            tokens = tokens[: i + 1]
            break

    removed_any = True
    while tokens and removed_any:
        removed_any = False
        last = tokens[-1]
        low = last.lower()

        if low.isdigit() and len(low) <= 2:
            tokens.pop()
            removed_any = True
            continue
        if last.isupper() and len(last) >= 4:
            tokens.pop()
            removed_any = True
            continue
        if low in LANG_TAGS or low in NOISE_SUFFIXES:
            tokens.pop()
            removed_any = True
            continue

    return " ".join(tokens)


def scene_clean(s: str) -> str:
    if not s:
        return ""
    s = re.sub(SCENE_TAGS, " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    cleaned = local_clean_title(s)
    cleaned = strip_trailing_noise(cleaned)
    return cleaned


def parse_se_from_name(name: str) -> Tuple[Optional[int], Optional[int]]:
    """Extract (season, episode) from common filename patterns."""
    for pat in (RE_SXXEYY, RE_XXxYY):
        m = pat.search(name)
        if m:
            try:
                return int(m.group(1)), int(m.group(2))
            except Exception:
                pass

    m = RE_SEASON_WORD.search(name)
    if m:
        try:
            s = int(m.group(1))
        except Exception:
            s = None
        nums = re.findall(r"\b(\d{1,3})\b", Path(name).stem)
        if s is not None and nums:
            try:
                return s, int(nums[-1])
            except Exception:
                return s, None
    return None, None


def looks_like_tv_soft(name: str) -> bool:
    lname = name.lower()
    if RE_SXXEYY.search(name) or RE_XXxYY.search(name) or RE_SEASON_WORD.search(name):
        return True
    for kw in ("episodio", "episode", "stagione", "season", " ep ", " ep."):
        if kw in lname:
            return True
    return False


def extract_year_from_stem(stem: str) -> Optional[int]:
    m = YEAR_PAT.search(stem)
    if not m:
        return None
    y = int(m.group(0))
    return y if 1900 <= y <= 2100 else None
