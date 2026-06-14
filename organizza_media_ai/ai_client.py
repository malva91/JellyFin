from __future__ import annotations

import json
import os
import time
import re
from pathlib import Path
from typing import Optional, List, Dict

from .utils import (
    looks_like_tv_soft,
    strip_trailing_noise,
    local_clean_title,
    log,
    VIDEO_EXTS,
    filename_show_guess,
    extract_year_from_stem,
    AI_TEMPERATURE,
    AI_BATCH,
    AI_EVIDENCE_MODE,
    AI_MAX_OUTPUT_TOKENS,
    AI_MIN_CONF_TITLE,
    AI_MIN_CONF_SE,
    AI_MODEL,
)

from .media_meta import ffprobe_meta, read_sidecar

# --------------- AI (optional, stub if not installed) ---------------
try:
    from openai import OpenAI

    OPENAI_AVAILABLE = True
except Exception:
    OPENAI_AVAILABLE = False

SYS_MSG = (
    "Sei un assistente per rinominare file TV/Film per Jellyfin.\n"
    "OBIETTIVO: estrarre il titolo della SERIE o del FILM e i numeri Stagione/Episodio.\n"
    "Regole:\n"
    "- Se è una serie TV, 'series_title' deve essere la radice (es. 'The Bondsman'), NON il titolo episodio.\n"
    "- Riconosci S/E da SxxEyy, 1x03, 'Ep 01', ecc.\n"
    "- Non includere ragionamento, tag <think>, markdown o testo fuori dal JSON.\n"
    "- Il campo type deve essere esattamente \"tv\" oppure \"movie\".\n"
    "- Il campo confidence deve essere un singolo numero tra 0 e 1, non un oggetto.\n"
    "- Compila alternate_titles con 2-6 varianti utili per cercare su TMDb: titolo originale, "
    "titolo italiano/inglese se deducibile, titolo senza anno/tag release, titolo dalla cartella.\n"
    "- Se il filename contiene sia titolo episodio sia titolo serie, series_title deve restare "
    "la serie e episode_title il titolo dell'episodio.\n"
    "- Per i film appartenenti a una saga, movie_title deve essere il titolo completo del singolo film, "
    "NON solo il nome della saga/franchise. Esempio: usa 'Pirati dei Caraibi - La maledizione "
    "della prima luna', non solo 'Pirati dei Caraibi'.\n"
    "- Ritorna SOLO JSON oggetto: {\"items\": [...]}. Ogni item deve avere: "
    "original_filename, type, series_title, movie_title, episode_title, season, episode, "
    "year, alternate_titles, ids, confidence, looks_episode_title.\n"
)


def _env_bool(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).lower() not in {"0", "false", "no", "off", ""}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except Exception:
        return default


def _env_int(name: str, default: int, minimum: int = 1, maximum: int | None = None) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except Exception:
        value = default
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


def _normalize_openai_base_url(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    return value if value.endswith("/v1") else f"{value}/v1"


def _compact_dict(data: dict) -> dict:
    return {k: v for k, v in data.items() if v not in ("", None, [], {})}


def _extract_json_payload(content: str) -> object:
    text = (content or "").strip()
    if not text:
        return []

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    try:
        return json.loads(text)
    except Exception:
        pass

    m = re.search(r"```(?:json)?\s*(.+?)```", text, re.S | re.I)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except Exception:
            pass

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass

    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            pass

    return []


def _items_from_payload(payload: object) -> list:
    if isinstance(payload, dict):
        value = payload.get("items") or payload.get("results") or []
        return value if isinstance(value, list) else []
    return payload if isinstance(payload, list) else []


def _usage_value(usage: object, name: str) -> int:
    value = getattr(usage, name, 0)
    try:
        return int(value or 0)
    except Exception:
        return 0


class AINormalizer:
    def __init__(self, api_key: Optional[str], lang: str = "it-IT"):
        self.lang = lang
        self.provider = "none"
        self.is_local = False
        self.model = os.getenv("OPENAI_MODEL", AI_MODEL)
        self.temperature = AI_TEMPERATURE
        self.max_output_tokens = AI_MAX_OUTPUT_TOKENS
        self.usage = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cached_tokens": 0,
            "requests": 0,
        }
        self.client = None

        local_enabled = _env_bool("LOCAL_AI_ENABLED", "0")
        local_base_url = _normalize_openai_base_url(
            os.getenv("LOCAL_AI_BASE_URL") or os.getenv("OPENAI_BASE_URL") or ""
        )
        local_model = os.getenv("LOCAL_AI_MODEL", "").strip()

        if local_enabled and OPENAI_AVAILABLE and local_base_url:
            self.provider = "local"
            self.is_local = True
            self.model = local_model or self.model
            self.temperature = _env_float("LOCAL_AI_TEMPERATURE", 0.0)
            self.max_output_tokens = _env_int(
                "LOCAL_AI_MAX_OUTPUT_TOKENS",
                max(1200, min(AI_MAX_OUTPUT_TOKENS, 1800)),
                minimum=512,
                maximum=4096,
            )
            try:
                self.client = OpenAI(
                    api_key=os.getenv("LOCAL_AI_API_KEY", "lm-studio"),
                    base_url=local_base_url,
                )
            except Exception:
                self.client = None
            return

        ai_enabled = _env_bool("OPENAI_ENABLED", "1")
        if ai_enabled and OPENAI_AVAILABLE and api_key:
            self.provider = "openai"
            self.model = os.getenv("OPENAI_MODEL", AI_MODEL)
            self.temperature = AI_TEMPERATURE
            self.max_output_tokens = int(
                os.getenv("OPENAI_MAX_OUTPUT_TOKENS", str(AI_MAX_OUTPUT_TOKENS))
            )
            try:
                self.client = OpenAI(api_key=api_key)
            except Exception:
                self.client = None
                self.provider = "none"

    def available(self) -> bool:
        return self.client is not None

    def build_evidence(self, f: Path, forced_type: str) -> dict:
        parent_dir = f.parent.name if f.parent else ""
        grandparent_dir = f.parent.parent.name if f.parent and f.parent.parent else ""
        filename_guess = filename_show_guess(f.name)
        filename_year = extract_year_from_stem(Path(f.name).stem)
        stem_clean = strip_trailing_noise(local_clean_title(f.stem))
        siblings_limit = _env_int(
            "LOCAL_AI_SIBLINGS_LIMIT" if self.is_local else "OPENAI_SIBLINGS_LIMIT",
            12 if self.is_local else 4,
            minimum=1,
            maximum=30,
        )

        if not self.available():
            return {
                "lang": self.lang,
                "forced_type": forced_type or "auto",
                "filename": f.name,
                "filename_guess": filename_guess,
                "filename_clean": stem_clean,
                "filename_year": filename_year,
            }

        try:
            siblings = sorted(
                [
                    x.name
                    for x in f.parent.iterdir()
                    if x.is_file() and x.suffix.lower() in VIDEO_EXTS
                ]
            )
        except Exception:
            siblings = []
        if f.name in siblings:
            siblings.remove(f.name)
            siblings.insert(0, f.name)
        siblings = siblings[:siblings_limit]

        container_meta = ffprobe_meta(f)
        sidecar = read_sidecar(f)
        nfo = (sidecar or {}).get("nfo") or {}
        compact_meta = _compact_dict(
            {
                "title": container_meta.get("title"),
                "show": container_meta.get("show") or container_meta.get("series"),
                "season": container_meta.get("season"),
                "episode": container_meta.get("episode"),
                "date": container_meta.get("date"),
                "ids": _compact_dict(container_meta.get("tags") or {}),
            }
        )
        compact_sidecar = _compact_dict(
            {
                "title": nfo.get("title"),
                "season": nfo.get("season"),
                "episode": nfo.get("episode"),
                "ids": _compact_dict(
                    {
                        "tmdb_id": nfo.get("tmdb_id"),
                        "tvdb_id": nfo.get("tvdb_id"),
                        "imdb_id": nfo.get("imdb_id"),
                    }
                ),
            }
        )

        try:
            parent_videos = [
                x
                for x in f.parent.iterdir()
                if x.is_file() and x.suffix.lower() in VIDEO_EXTS
            ]
            parent_count = len(parent_videos)
        except Exception:
            parent_count = 0

        evidence = {
            "lang": self.lang,
            "forced_type": forced_type or "auto",
            "filename": f.name,
            "filename_guess": filename_guess,
            "filename_clean": stem_clean,
            "filename_year": filename_year,
            "parent_dir": parent_dir,
            "grandparent_dir": grandparent_dir,
            "path_hints": [x for x in (grandparent_dir, parent_dir) if x],
            "parent_video_count": parent_count,
            "siblings_sample": siblings,
            "container_meta": compact_meta,
            "sidecar": compact_sidecar,
        }
        evidence_mode = os.getenv(
            "LOCAL_AI_EVIDENCE_MODE" if self.is_local else "OPENAI_EVIDENCE_MODE",
            AI_EVIDENCE_MODE,
        ).lower()
        if evidence_mode == "minimal":
            evidence.pop("siblings_sample", None)
            evidence.pop("parent_video_count", None)
            if not compact_meta:
                evidence.pop("container_meta", None)
            if not compact_sidecar:
                evidence.pop("sidecar", None)
        return evidence

    def normalize_batch(self, evidences: List[dict]) -> Dict[str, dict]:
        mapping: Dict[str, dict] = {}

        # Nessuna AI → fallback heuristico
        if not self.available():
            for ev in evidences:
                fn = ev["filename"]
                mapping[fn.lower()] = {
                    "original_filename": fn,
                    "type": (
                        ev.get("forced_type")
                        if ev.get("forced_type") in ("tv", "movie")
                        else ("tv" if looks_like_tv_soft(fn) else "movie")
                    ),
                    "series_title": ev.get("filename_guess") or "",
                    "movie_title": ev.get("filename_guess") or "",
                    "episode_title": None,
                    "season": None,
                    "episode": None,
                    "year": ev.get("filename_year"),
                    "alternate_titles": None,
                    "ids": {"tmdb_id": None, "tvdb_id": None, "imdb_id": None},
                    "confidence": 0.5,
                    "looks_episode_title": False,
                    "notes": None,
                }
            return mapping

        # AI disponibile → processa in batch
        if self.is_local:
            batch_size = _env_int(
                "LOCAL_AI_BATCH_SIZE",
                min(AI_BATCH, 6),
                minimum=1,
                maximum=_env_int("LOCAL_AI_BATCH_MAX", 10, minimum=1),
            )
        else:
            batch_size = AI_BATCH
        chunks = [
            evidences[i : i + batch_size] for i in range(0, len(evidences), batch_size)
        ]
        total = len(evidences)

        for idx, batch in enumerate(chunks, start=1):
            start_i = sum(len(c) for c in chunks[: idx - 1]) + 1
            end_i = sum(len(c) for c in chunks[:idx])
            log(
                f"Analisi AI batch {start_i}-{end_i} di {total} "
                f"provider={self.provider} model={self.model}"
            )

            user_msg = {
                "instructions": {
                    "language_preference": self.lang,
                    "confidence_required": {
                        "title": AI_MIN_CONF_TITLE,
                        "se": AI_MIN_CONF_SE,
                    },
                },
                "items": batch,
            }

            content = "[]"
            for _ in range(2):
                try:
                    user_payload = json.dumps(user_msg, ensure_ascii=False)
                    if self.is_local:
                        local_prefix = "/no_think\n" if "qwen3" in self.model.lower() else ""
                        messages = [
                            {
                                "role": "user",
                                "content": f"{local_prefix}{SYS_MSG}\n\nDATI:\n{user_payload}",
                            }
                        ]
                    else:
                        messages = [
                            {"role": "system", "content": SYS_MSG},
                            {"role": "user", "content": user_payload},
                        ]
                    kwargs = {
                        "model": self.model,
                        "messages": messages,
                        "temperature": self.temperature,
                    }
                    if self.is_local:
                        kwargs["max_tokens"] = self.max_output_tokens
                        if _env_bool("LOCAL_AI_JSON_MODE", "0"):
                            kwargs["response_format"] = {"type": "json_object"}
                    else:
                        kwargs["response_format"] = {"type": "json_object"}
                        kwargs["max_completion_tokens"] = self.max_output_tokens
                        if self.model.startswith("gpt-5"):
                            kwargs.pop("temperature", None)
                        cache_key = os.getenv(
                            "OPENAI_PROMPT_CACHE_KEY", "jelly-media-organizer"
                        )
                        if cache_key:
                            kwargs["prompt_cache_key"] = cache_key
                    try:
                        resp = self.client.chat.completions.create(**kwargs)
                    except Exception:
                        legacy_kwargs = dict(kwargs)
                        legacy_kwargs.pop("response_format", None)
                        legacy_kwargs.pop("max_completion_tokens", None)
                        if not self.is_local:
                            legacy_kwargs.pop("max_tokens", None)
                        legacy_kwargs.pop("prompt_cache_key", None)
                        resp = self.client.chat.completions.create(**legacy_kwargs)
                    content = resp.choices[0].message.content or "[]"
                    self._record_usage(resp)
                    break
                except Exception as e:
                    log(f"Errore AI ({self.provider}): {e}", "WARN")
                    time.sleep(1)

            data = _items_from_payload(_extract_json_payload(content))

            if isinstance(data, list):
                for item in data:
                    try:
                        fn = item.get("original_filename") or item.get("filename") or ""
                        if not fn:
                            continue

                        # default fields
                        item.setdefault(
                            "type", "tv" if looks_like_tv_soft(fn) else "movie"
                        )
                        item.setdefault("series_title", "")
                        item.setdefault("movie_title", "")
                        item.setdefault("episode_title", None)
                        item.setdefault("season", None)
                        item.setdefault("episode", None)
                        item.setdefault("year", None)
                        item.setdefault("alternate_titles", None)
                        item.setdefault(
                            "ids",
                            {"tmdb_id": None, "tvdb_id": None, "imdb_id": None},
                        )
                        item.setdefault("confidence", 0.6)
                        item.setdefault("looks_episode_title", False)
                        item.setdefault("notes", None)

                        raw_type = str(item.get("type") or "").lower().strip()
                        if raw_type in {"series", "serie", "show", "tv_show", "tv series"}:
                            item["type"] = "tv"
                        elif raw_type in {"film", "films", "movies"}:
                            item["type"] = "movie"

                        confidence = item.get("confidence")
                        if isinstance(confidence, dict):
                            for key in ("overall", "title", "confidence", "score"):
                                try:
                                    value = confidence.get(key)
                                    if value is not None:
                                        item["confidence"] = float(value)
                                        break
                                except Exception:
                                    pass
                            else:
                                nums = []
                                for value in confidence.values():
                                    try:
                                        nums.append(float(value))
                                    except Exception:
                                        pass
                                item["confidence"] = max(nums) if nums else 0.6
                        else:
                            try:
                                item["confidence"] = float(confidence)
                            except Exception:
                                item["confidence"] = 0.6

                        ids = item.get("ids")
                        if not isinstance(ids, dict):
                            ids = {}
                        item["ids"] = {
                            "tmdb_id": ids.get("tmdb_id"),
                            "tvdb_id": ids.get("tvdb_id"),
                            "imdb_id": ids.get("imdb_id"),
                        }

                        # pulizia titoli AI
                        if item.get("series_title"):
                            item["series_title"] = strip_trailing_noise(
                                local_clean_title(str(item["series_title"]))
                            )
                        if item.get("movie_title"):
                            item["movie_title"] = strip_trailing_noise(
                                local_clean_title(str(item["movie_title"]))
                            )
                        if item.get("episode_title"):
                            ep_title = strip_trailing_noise(
                                local_clean_title(str(item["episode_title"]))
                            )
                            if re.fullmatch(
                                r"(?:s\d{1,2}e\d{1,3}|\d{1,2}x\d{1,3}|ep(?:isode)?\s*\d{1,3})",
                                ep_title.strip().lower(),
                            ):
                                ep_title = ""
                            item["episode_title"] = ep_title or None

                        # se è un film, azzera eventuali S/E strani dell'AI
                        if item["type"] == "movie":
                            item["season"] = None
                            item["episode"] = None

                        mapping[fn.lower()] = item
                        log(
                            f'AI decided → type={item.get("type")}, '
                            f'series="{item.get("series_title") or item.get("movie_title")}", '
                            f'S={item.get("season")}, E={item.get("episode")}, conf={item.get("confidence")}'
                        )
                    except Exception:
                        continue

        if mapping:
            log(
                "[AI USED] batch completato "
                f"requests={self.usage['requests']} "
                f"prompt_tokens={self.usage['prompt_tokens']} "
                f"completion_tokens={self.usage['completion_tokens']} "
                f"cached_tokens={self.usage['cached_tokens']}"
            )
        return mapping

    def _record_usage(self, resp: object) -> None:
        usage = getattr(resp, "usage", None)
        if not usage:
            return
        self.usage["requests"] += 1
        self.usage["prompt_tokens"] += _usage_value(usage, "prompt_tokens")
        self.usage["completion_tokens"] += _usage_value(usage, "completion_tokens")
        self.usage["total_tokens"] += _usage_value(usage, "total_tokens")
        details = getattr(usage, "prompt_tokens_details", None)
        cached = getattr(details, "cached_tokens", 0) if details else 0
        try:
            self.usage["cached_tokens"] += int(cached or 0)
        except Exception:
            pass


# --------------- Planner & Plan dataclasses ---------------
def quality_score_from_name(name: str) -> int:
    n = name.lower()
    score = 0
    if "2160p" in n or "4k" in n:
        score += 4000
    if "1080p" in n:
        score += 1080
    if "720p" in n:
        score += 720
    if "x265" in n or "h265" in n or "hevc" in n:
        score += 50
    if "x264" in n or "h264" in n:
        score += 20
    if "bluray" in n or "bdrip" in n:
        score += 10
    if "webrip" in n or "web-dl" in n or "webdl" in n:
        score += 5
    return score
