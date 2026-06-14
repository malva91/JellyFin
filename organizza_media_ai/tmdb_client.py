from __future__ import annotations

from typing import Any, Optional, Dict, Tuple, List
from collections import OrderedDict
from datetime import date
import re
import requests
import threading
import time
import unicodedata
from difflib import SequenceMatcher

from .utils import (
    API_TIMEOUT,
    TMDB_RETRIES,
    YEAR_PAT,
    strip_trailing_noise,
    local_clean_title,
    log,
)

TMDB_ACCEPT_SCORE = 0.86
TMDB_SUGGEST_SCORE = 0.42
TMDB_CACHE_MAX = 512
TMDB_QUERY_VARIANT_LIMIT = 6
TMDB_RESULT_SCAN_LIMIT = 8
TODAY = date.today()
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _has_cjk(value: str) -> bool:
    return bool(CJK_RE.search(value or ""))


def _display_title_guard(title: str, query: str, item: Optional[dict] = None, kind: str = "movie") -> str:
    """Non usare titoli CJK se il nome cercato è latino; preferisci originale o query."""
    if title and _has_cjk(title) and query and not _has_cjk(query):
        item = item or {}
        original = (item.get("original_title") if kind == "movie" else item.get("original_name")) or ""
        if original and not _has_cjk(original):
            return _clean_tmdb_title(original)
        return _clean_tmdb_title(query)
    return title

_CACHE_MISS = object()
_CACHE_LOCK = threading.Lock()


def _lru_get(cache: OrderedDict, key: Tuple) -> object:
    with _CACHE_LOCK:
        if key not in cache:
            return _CACHE_MISS
        cache.move_to_end(key)
        return cache[key]


def _lru_set(cache: OrderedDict, key: Tuple, value: object, maxsize: int = TMDB_CACHE_MAX) -> None:
    with _CACHE_LOCK:
        if key in cache:
            cache.move_to_end(key)
        cache[key] = value
        if len(cache) > maxsize:
            cache.popitem(last=False)

# --------------- TMDb ---------------
def tmdb_ping(api_key: str) -> bool:
    if not api_key:
        return False
    try:
        r = requests.get(
            "https://api.themoviedb.org/3/configuration",
            params={"api_key": api_key},
            timeout=API_TIMEOUT,
        )
        return r.ok
    except Exception:
        return False


def tmdb_search(
    query: str,
    kind: str,
    lang: str,
    api_key: str,
    year: Optional[int] = None,
    lang_alt: str = "en-US",
    retries: int = TMDB_RETRIES,
    timeout: int = API_TIMEOUT,
) -> Optional[dict]:
    if not api_key or not query:
        return None
    path = "movie" if kind == "movie" else "tv"
    url = f"https://api.themoviedb.org/3/search/{path}"
    params = {
        "api_key": api_key,
        "query": query,
        "language": lang,
        "include_adult": "false",
    }
    if year and kind == "movie":
        params["primary_release_year"] = year
    if year and kind == "tv":
        params["first_air_date_year"] = year

    for _ in range(retries):
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if not r.ok:
                raise RuntimeError(f"HTTP {r.status_code}")
            results = r.json().get("results", [])
            if not results and lang_alt and lang != lang_alt:
                params["language"] = lang_alt
                r = requests.get(url, params=params, timeout=timeout)
                if r.ok:
                    results = r.json().get("results", [])
            if not results:
                return None

            best, score = None, 0.0
            ql = query.lower()
            for x in results:
                name = (x.get("title") or x.get("name") or "").lower()
                sim = SequenceMatcher(None, ql, name).ratio()
                if sim > score:
                    best, score = x, sim
            return best if score >= 0.30 else None
        except Exception as e:
            log(f"Errore TMDb: {e}", "WARN")
            time.sleep(0.5)
    return None


def _norm_title(value: str) -> str:
    value = strip_trailing_noise(value or "")
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = value.lower()
    value = re.sub(r"\b(the|a|an|il|lo|la|i|gli|le|un|una|uno)\b", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _clean_tmdb_title(value: str) -> str:
    value = strip_trailing_noise(value or "")
    value = re.sub(r"\s+", " ", value).strip(" -._")
    return value


def _year_from_result(item: dict, kind: str) -> Optional[str]:
    key = "release_date" if kind == "movie" else "first_air_date"
    value = item.get(key) or ""
    return value[:4] if len(value) >= 4 else None


def _date_from_result(item: dict, kind: str) -> str:
    key = "release_date" if kind == "movie" else "first_air_date"
    return item.get(key) or ""


def _is_future_result(item: dict, kind: str) -> bool:
    value = _date_from_result(item, kind)
    if len(value) < 10:
        return False
    try:
        return date.fromisoformat(value[:10]) > TODAY
    except Exception:
        return False


def _title_from_result(item: dict, kind: str) -> str:
    if kind == "movie":
        return item.get("title") or item.get("original_title") or ""
    return item.get("name") or item.get("original_name") or ""


def _score_result(query: str, item: dict, kind: str, year: Optional[int]) -> float:
    q = _norm_title(query)
    names = [_title_from_result(item, kind)]
    if kind == "movie":
        names.append(item.get("original_title") or "")
    else:
        names.append(item.get("original_name") or "")
    base = max((SequenceMatcher(None, q, _norm_title(n)).ratio() for n in names if n), default=0.0)
    result_year = _year_from_result(item, kind)
    if year and result_year:
        if str(year) == result_year:
            base = min(1.0, base + 0.12)
        else:
            base = max(0.0, base - 0.08)
    popularity = float(item.get("popularity") or 0.0)
    if popularity > 20:
        base = min(1.0, base + 0.02)
    if not year and _is_future_result(item, kind):
        base = max(0.0, base - 0.08)
    return round(base, 4)


def _candidate_from_result(
    item: dict,
    kind: str,
    query: str,
    year: Optional[int],
    aliases: Optional[List[str]] = None,
) -> dict:
    title = _clean_tmdb_title(_title_from_result(item, kind))
    title = _display_title_guard(title, query, item, kind)
    score = max(
        (_score_result(q, item, kind, year) for q in [query] + [a for a in (aliases or []) if a]),
        default=0.0,
    )
    return {
        "id": item.get("id"),
        "title": title,
        "year": _year_from_result(item, kind),
        "date": _date_from_result(item, kind),
        "popularity": float(item.get("popularity") or 0.0),
        "future": _is_future_result(item, kind),
        "score": score,
        "overview": (item.get("overview") or "")[:220],
        "source": "tmdb",
    }


def _collection_from_detail(detail: dict) -> Optional[dict]:
    collection = (detail or {}).get("belongs_to_collection") or {}
    if not isinstance(collection, dict):
        return None
    name = strip_trailing_noise(local_clean_title(collection.get("name") or ""))
    collection_id = collection.get("id")
    if not name:
        return None
    return {"id": collection_id, "name": name}


_EPISODE_CACHE: OrderedDict[Tuple[int, int, int, str], Optional[str]] = OrderedDict()


def tmdb_episode_title(
    tmdb_id: int,
    season: int,
    episode: int,
    lang: str,
    api_key: str,
    timeout: int = API_TIMEOUT,
) -> Optional[str]:
    """Return the localized TV episode title when TMDb has it."""
    if not api_key or not tmdb_id or not season or not episode:
        return None

    cache_key = (int(tmdb_id), int(season), int(episode), lang)
    cached = _lru_get(_EPISODE_CACHE, cache_key)
    if cached is not _CACHE_MISS:
        return cached

    langs = [lang]
    if lang != "en-US":
        langs.append("en-US")

    for language in langs:
        try:
            r = requests.get(
                f"https://api.themoviedb.org/3/tv/{tmdb_id}/season/{season}/episode/{episode}",
                params={"api_key": api_key, "language": language},
                timeout=timeout,
            )
            if not r.ok:
                continue
            name = strip_trailing_noise(local_clean_title((r.json() or {}).get("name") or ""))
            if name:
                _lru_set(_EPISODE_CACHE, cache_key, name)
                return name
        except Exception as e:
            log(f"Errore TMDb episode: {e}", "WARN")

    _lru_set(_EPISODE_CACHE, cache_key, None)
    return None


def _query_variants(query: str, fuzzy: bool = True) -> List[str]:
    clean = re.sub(r"[^A-Za-z0-9 ]+", " ", query or "")
    clean = re.sub(r"\s+", " ", clean).strip()
    variants: List[str] = []
    if clean:
        variants.append(clean)

    if not fuzzy:
        return variants

    tokens = [t for t in clean.split() if len(t) >= 3]
    if len(tokens) > 1:
        variants.extend(tokens[:3])
        for i, token in enumerate(tokens):
            if len(token) >= 4:
                variants.append(token[:-1])
            if len(token) >= 5:
                variants.append(token[:-2])
            if len(token) >= 7:
                shorter = token[:-1]
                rebuilt = tokens[:]
                rebuilt[i] = shorter
                variants.append(" ".join(rebuilt))
    elif tokens:
        token = tokens[0]
        if len(token) >= 7:
            variants.extend([token[:-1], token[:-2]])

    out = []
    seen = set()
    for item in variants:
        key = item.lower()
        if item and key not in seen:
            out.append(item)
            seen.add(key)
    return out[:8]


def tmdb_search_candidates(
    query: str,
    kind: str,
    lang: str,
    api_key: str,
    year: Optional[int] = None,
    aliases: Optional[List[str]] = None,
    fuzzy: bool = True,
    limit: int = 5,
    retries: int = TMDB_RETRIES,
    timeout: int = API_TIMEOUT,
) -> List[dict]:
    if not api_key or not query:
        return []

    path = "movie" if kind == "movie" else "tv"
    url = f"https://api.themoviedb.org/3/search/{path}"
    queries = []
    for q in [query] + [a for a in (aliases or []) if a and a != query]:
        queries.extend(_query_variants(q, fuzzy=fuzzy))
    langs = [lang]
    if lang != "en-US":
        langs.append("en-US")

    found: Dict[int, dict] = {}
    for q in queries[:TMDB_QUERY_VARIANT_LIMIT]:
        for language in langs:
            params: Dict[str, Any] = {
                "api_key": api_key,
                "query": q,
                "language": language,
                "include_adult": "false",
            }
            if year and kind == "movie":
                params["primary_release_year"] = year
            if year and kind == "tv":
                params["first_air_date_year"] = year

            for attempt in range(retries):
                try:
                    r = requests.get(url, params=params, timeout=timeout)
                    if not r.ok:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    for item in (r.json().get("results") or [])[:TMDB_RESULT_SCAN_LIMIT]:
                        tmdb_id = item.get("id")
                        if not tmdb_id:
                            continue
                        cand = _candidate_from_result(item, kind, query, year, aliases=aliases)
                        old = found.get(tmdb_id)
                        if not old or cand["score"] > old["score"]:
                            found[tmdb_id] = cand
                    break
                except Exception as e:
                    log(f"Errore TMDb candidates: {e}", "WARN")
                    if attempt + 1 < retries:
                        time.sleep(0.4)

    candidates = sorted(
        found.values(),
        key=lambda x: (
            x.get("score") or 0,
            0 if x.get("future") else 1,
            x.get("popularity") or 0,
            x.get("date") or "",
        ),
        reverse=True,
    )
    return [c for c in candidates if (c.get("score") or 0) >= TMDB_SUGGEST_SCORE][:limit]


def tmdb_fetch_details(
    tmdb_id: int,
    kind: str,
    lang: str,
    api_key: str,
    timeout: int = API_TIMEOUT,
) -> dict:
    path = "movie" if kind == "movie" else "tv"
    try:
        r = requests.get(
            f"https://api.themoviedb.org/3/{path}/{tmdb_id}",
            params={
                "api_key": api_key,
                "language": lang,
                "append_to_response": "external_ids,alternative_titles,translations",
            },
            timeout=timeout,
        )
        if r.ok:
            return r.json() or {}
    except Exception as e:
        log(f"Errore TMDb details: {e}", "WARN")
    return {}


def _detail_titles(detail: dict, kind: str) -> List[str]:
    titles: List[str] = []
    for key in ("title", "original_title") if kind == "movie" else ("name", "original_name"):
        value = detail.get(key)
        if value:
            titles.append(str(value))

    alt = detail.get("alternative_titles") or {}
    for item in alt.get("titles") or alt.get("results") or []:
        value = item.get("title") or item.get("name")
        if value:
            titles.append(str(value))

    translations = detail.get("translations") or {}
    for item in translations.get("translations") or []:
        data = item.get("data") or {}
        value = data.get("title") or data.get("name")
        if value:
            titles.append(str(value))

    out = []
    seen = set()
    for title in titles:
        key = _norm_title(title)
        if key and key not in seen:
            out.append(title)
            seen.add(key)
    return out


def _details_cross_check(
    query: str,
    candidate: dict,
    kind: str,
    lang: str,
    api_key: str,
    year: Optional[int],
    timeout: int,
) -> dict:
    tmdb_id = candidate.get("id")
    if not tmdb_id:
        return candidate

    detail = tmdb_fetch_details(int(tmdb_id), kind, lang, api_key, timeout=timeout)
    if not detail:
        return candidate

    titles = _detail_titles(detail, kind)
    norm_query = _norm_title(query)
    best_title = ""
    best_title_score = candidate.get("score") or 0.0
    for title in titles:
        score = SequenceMatcher(None, norm_query, _norm_title(title)).ratio()
        if score > best_title_score:
            best_title = title
            best_title_score = score
    result_year = _year_from_result(detail, kind) or candidate.get("year")
    final_score = best_title_score
    if year and result_year:
        final_score = min(1.0, final_score + (0.12 if str(year) == str(result_year) else -0.12))

    checked = dict(candidate)
    checked["score"] = round(max(candidate.get("score") or 0.0, final_score), 4)
    checked["year"] = result_year
    if best_title:
        checked["title"] = _display_title_guard(_clean_tmdb_title(best_title), query, detail, kind)
    else:
        checked["title"] = _display_title_guard(checked.get("title") or "", query, detail, kind)
    checked["aliases_checked"] = titles[:8]
    collection = _collection_from_detail(detail)
    if collection:
        checked["collection"] = collection
    return checked


_TMDB_CACHE: OrderedDict[Tuple, dict] = OrderedDict()


def tmdb_resolve_with_ids(
    clean_title: str,
    kind: str,
    year: Optional[int],
    aliases: Optional[List[str]],
    lang: str,
    api_key: str,
    ids: Optional[dict],
    retries: int = TMDB_RETRIES,
    timeout: int = API_TIMEOUT,
) -> Tuple[str, Optional[str]]:
    """Risoluzione TMDb con priorità agli ID (tmdb/imdb/tvdb) se presenti.
    Ritorna (title, year_str).
    Usa una cache in memoria per evitare richieste duplicate.
    """
    if not api_key:
        log(
            f"[TMDB][RESOLVE] NO_API kind={kind} clean_title={clean_title!r} year={year} ids={ids}",
            "INFO",
        )
        return clean_title, str(year) if year else None

    ids = ids or {}
    if not isinstance(ids, dict):
        ids = {}
    tmdb_id = (ids.get("tmdb_id") or "").strip()
    imdb_id = (ids.get("imdb_id") or "").strip()
    tvdb_id = (ids.get("tvdb_id") or "").strip()

    log(
        f"[TMDB][RESOLVE] kind={kind} clean_title={clean_title!r} year={year} "
        f"tmdb_id={tmdb_id!r} imdb_id={imdb_id!r} tvdb_id={tvdb_id!r}",
        "INFO",
    )

    cache_key = (
        kind,
        clean_title.lower(),
        year,
        tmdb_id or None,
        imdb_id or None,
        tvdb_id or None,
    )
    cached = _lru_get(_TMDB_CACHE, cache_key)
    if cached is not _CACHE_MISS:
        return cached["title"], cached["year"]

    base_url = "https://api.themoviedb.org/3"
    path = "movie" if kind == "movie" else "tv"

    # 1) lookup diretto per TMDb id
    if tmdb_id:
        url = f"{base_url}/{path}/{tmdb_id}"
        try:
            r = requests.get(url, params={"api_key": api_key}, timeout=timeout)
            if r.ok:
                data = r.json() or {}
                if kind == "movie":
                    title = (
                        data.get("title") or data.get("original_title") or clean_title
                    )
                    yr = (data.get("release_date") or "")[:4]
                else:
                    title = data.get("name") or data.get("original_name") or clean_title
                    yr = (data.get("first_air_date") or "")[:4]

                log(
                    f"[TMDB][BY_ID] kind={kind} tmdb_id={tmdb_id!r} "
                    f"title={title!r} yr={yr!r}",
                    "INFO",
                )

                res = {"title": title, "year": yr or (str(year) if year else None)}
                _lru_set(_TMDB_CACHE, cache_key, res)
                return res["title"], res["year"]
        except Exception as e:
            log(f"Errore TMDb by id: {e}", "WARN")

    # 2) endpoint /find per IMDB/TVDB
    def _find_external(ext_id: str, source: str) -> Optional[dict]:
        if not ext_id:
            return None
        url = f"{base_url}/find/{ext_id}"
        params = {"api_key": api_key, "external_source": source}
        try:
            r = requests.get(url, params=params, timeout=timeout)
            if not r.ok:
                return None
            data = r.json() or {}
            movie_results = data.get("movie_results") or []
            tv_results = data.get("tv_results") or []
            if kind == "movie" and movie_results:
                return movie_results[0]
            if kind == "tv" and tv_results:
                return tv_results[0]
            return (movie_results or tv_results or [None])[0]
        except Exception as e:
            log(f"Errore TMDb find external: {e}", "WARN")
            return None

    for ext_id, src in ((imdb_id, "imdb_id"), (tvdb_id, "tvdb_id")):
        res = _find_external(ext_id, src)
        if res:
            if kind == "movie":
                title = res.get("title") or res.get("original_title") or clean_title
                yr = (res.get("release_date") or "")[:4]
            else:
                title = res.get("name") or res.get("original_name") or clean_title
                yr = (res.get("first_air_date") or "")[:4]

            log(
                f"[TMDB][FIND] kind={kind} source={src} ext_id={ext_id!r} "
                f"title={title!r} yr={yr!r}",
                "INFO",
            )

            out = {"title": title, "year": yr or (str(year) if year else None)}
            _lru_set(_TMDB_CACHE, cache_key, out)
            return out["title"], out["year"]

    # 3) fallback: ricerca testuale standard + pulizia finale
    detail = tmdb_resolve_detailed(
        clean_title,
        kind,
        year,
        aliases,
        lang,
        api_key,
        ids={},
        retries=retries,
        timeout=timeout,
    )
    if detail["status"] == "matched":
        out = {"title": detail["title"], "year": detail["year"]}
        _lru_set(_TMDB_CACHE, cache_key, out)
        return out["title"], out["year"]

    out = {"title": clean_title, "year": str(year) if year else None}
    _lru_set(_TMDB_CACHE, cache_key, out)
    return out["title"], out["year"]


def tmdb_resolve_detailed(
    clean_title: str,
    kind: str,
    year: Optional[int],
    aliases: Optional[List[str]],
    lang: str,
    api_key: str,
    ids: Optional[dict],
    retries: int = TMDB_RETRIES,
    timeout: int = API_TIMEOUT,
) -> dict:
    fallback = {
        "title": clean_title,
        "year": str(year) if year else None,
        "tmdb_id": None,
        "status": "not-found",
        "score": None,
        "suggestions": [],
    }
    if not api_key:
        return fallback

    ids = ids or {}
    if not isinstance(ids, dict):
        ids = {}
    tmdb_id = (ids.get("tmdb_id") or "").strip()
    imdb_id = (ids.get("imdb_id") or "").strip()
    tvdb_id = (ids.get("tvdb_id") or "").strip()

    base_url = "https://api.themoviedb.org/3"
    path = "movie" if kind == "movie" else "tv"

    if tmdb_id:
        try:
            r = requests.get(
                f"{base_url}/{path}/{tmdb_id}",
                params={"api_key": api_key, "language": lang},
                timeout=timeout,
            )
            if r.ok:
                data = r.json() or {}
                title = _title_from_result(data, kind) or clean_title
                yr = _year_from_result(data, kind)
                collection = _collection_from_detail(data) if kind == "movie" else None
                return {
                    "title": _display_title_guard(_clean_tmdb_title(title), clean_title, data, kind),
                    "year": yr or (str(year) if year else None),
                    "tmdb_id": int(tmdb_id),
                    "status": "matched",
                    "score": 1.0,
                    "suggestions": [],
                    "collection": collection,
                }
        except Exception as e:
            log(f"Errore TMDb by id: {e}", "WARN")

    def _find_external(ext_id: str, source: str) -> Optional[dict]:
        if not ext_id:
            return None
        try:
            r = requests.get(
                f"{base_url}/find/{ext_id}",
                params={"api_key": api_key, "external_source": source, "language": lang},
                timeout=timeout,
            )
            if not r.ok:
                return None
            data = r.json() or {}
            movie_results = data.get("movie_results") or []
            tv_results = data.get("tv_results") or []
            if kind == "movie" and movie_results:
                return movie_results[0]
            if kind == "tv" and tv_results:
                return tv_results[0]
            return None
        except Exception as e:
            log(f"Errore TMDb find external: {e}", "WARN")
            return None

    for ext_id, source in ((imdb_id, "imdb_id"), (tvdb_id, "tvdb_id")):
        item = _find_external(ext_id, source)
        if item:
            cand = _candidate_from_result(item, kind, clean_title, year)
            if cand.get("id"):
                cand = _details_cross_check(
                    clean_title,
                    cand,
                    kind,
                    lang,
                    api_key,
                    year,
                    timeout,
                )
            return {
                "title": cand["title"],
                "year": cand["year"] or (str(year) if year else None),
                "tmdb_id": cand.get("id"),
                "status": "matched",
                "score": 1.0,
                "suggestions": [],
                "collection": cand.get("collection"),
            }

    strict_candidates = tmdb_search_candidates(
        clean_title,
        kind,
        lang,
        api_key,
        year=year,
        aliases=aliases,
        fuzzy=False,
        limit=5,
        retries=retries,
        timeout=timeout,
    )

    if strict_candidates:
        checked_best = _details_cross_check(
            clean_title,
            strict_candidates[0],
            kind,
            lang,
            api_key,
            year,
            timeout,
        )
        strict_candidates[0] = checked_best
        if (checked_best.get("score") or 0) >= TMDB_ACCEPT_SCORE:
            log(
                f"[TMDB][STRICT] HIT kind={kind} query={clean_title!r} "
                f"title={checked_best['title']!r} year={checked_best.get('year')!r} "
                f"score={checked_best['score']}"
            )
            return {
                "title": checked_best["title"],
                "year": checked_best.get("year") or (str(year) if year else None),
                "tmdb_id": checked_best.get("id"),
                "status": "matched",
                "score": checked_best.get("score"),
                "suggestions": strict_candidates,
                "collection": checked_best.get("collection"),
            }

    suggestions = tmdb_search_candidates(
        clean_title,
        kind,
        lang,
        api_key,
        year=year,
        aliases=aliases,
        fuzzy=True,
        limit=5,
        retries=retries,
        timeout=timeout,
    )
    if not suggestions:
        log(f"[TMDB][SEARCH] NO_MATCH kind={kind} query={clean_title!r} year={year}")
        return fallback

    checked_suggestions = []
    for candidate in suggestions[:3]:
        checked_suggestions.append(
            _details_cross_check(
                clean_title,
                candidate,
                kind,
                lang,
                api_key,
                year,
                timeout,
            )
        )
    if checked_suggestions:
        suggestions[: len(checked_suggestions)] = checked_suggestions
        suggestions = sorted(
            suggestions,
            key=lambda x: (
                x.get("score") or 0,
                0 if x.get("future") else 1,
                x.get("popularity") or 0,
                x.get("date") or "",
            ),
            reverse=True,
        )

    best = suggestions[0]
    if (best.get("score") or 0) >= TMDB_ACCEPT_SCORE:
        log(
            f"[TMDB][FUZZY] HIT kind={kind} query={clean_title!r} "
            f"title={best.get('title')!r} year={best.get('year')!r} "
            f"score={best.get('score')}"
        )
        return {
            "title": best.get("title") or clean_title,
            "year": best.get("year") or (str(year) if year else None),
            "tmdb_id": best.get("id"),
            "status": "matched",
            "score": best.get("score"),
            "suggestions": suggestions,
            "collection": best.get("collection"),
        }

    log(
        f"[TMDB][FUZZY] SUGGEST kind={kind} query={clean_title!r} "
        f"best={best.get('title')!r} score={best.get('score')}"
    )
    return {
        "title": clean_title,
        "year": str(year) if year else None,
        "tmdb_id": None,
        "status": "suggested",
        "score": best.get("score"),
        "suggestions": suggestions,
    }
