from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Callable

from .utils import (
    VIDEO_EXTS,
    IGNORED_DIRS,
    filename_show_guess,
    local_clean_title,
    strip_trailing_noise,
    extract_year_from_stem,
    looks_like_tv_soft,
    log,
    sanitize,
    AI_MIN_CONF_TITLE,
    AI_MIN_CONF_SE,
    RE_SXXEYY,
    RE_XXxYY,
    RE_SEASON_WORD,
    parse_se_from_name,
    load_env_file,
)

from .tmdb_client import tmdb_episode_title, tmdb_resolve_detailed, tmdb_ping
from .ai_client import AINormalizer, quality_score_from_name
from .media_meta import ffprobe_meta, read_sidecar
from .model import DestInfo, PlanItem, Plan

YEAR_PAT = re.compile(r"\((19\d{2}|20\d{2})\)")
BARE_YEAR_PAT = re.compile(r"\b(?:19\d{2}|20\d{2})\b")
COLLECTION_WORDS_RE = re.compile(
    r"\b(collection|collezione|saga|serie|film|movie|movies|trilogy|trilogia|quadrilogy)\b",
    re.IGNORECASE,
)
SEASON_DIR_RE = re.compile(r"\b(?:season|stagione)\s*0*(\d{1,3})\b", re.IGNORECASE)

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
ROMAN_RE = re.compile(r"\b(?:I|II|III|IV|V|VI|VII|VIII|IX|X)\b", re.IGNORECASE)

FRANCHISE_STOPWORDS = {
    "il", "lo", "la", "i", "gli", "le", "un", "una", "uno", "the", "a", "an",
    "di", "del", "della", "dei", "degli", "delle", "of", "and", "e", "de", "da"
}


def _has_cjk(value: str) -> bool:
    return bool(CJK_RE.search(value or ""))


def _non_cjk_or_fallback(title: str, fallback: str) -> str:
    """Evita titoli localizzati in cinese/giapponese quando il nome file è latino."""
    if title and _has_cjk(title) and fallback and not _has_cjk(fallback):
        return fallback
    return title or fallback


def _title_tokens_for_collection(value: str) -> List[str]:
    key = Planner._collection_key(value) if "Planner" in globals() else re.sub(r"[^a-zA-Z0-9]+", " ", value or "").lower()
    return [t for t in key.split() if t and t not in FRANCHISE_STOPWORDS]


def _collection_base_from_movie_title(title: str) -> Optional[str]:
    """Inferisce una base saga da titoli tipo:
    - Pirati dei Caraibi - Ai confini del mondo -> Pirati dei Caraibi
    - Il Signore degli Anelli - Le due torri -> Il Signore degli Anelli
    - Mission Impossible 2 / Mission Impossible III -> Mission Impossible
    """
    title = clean_movie_title_guess(title or "")
    if not title:
        return None

    # Sottotitolo dopo trattino: caso più affidabile.
    if " - " in title:
        left = title.split(" - ", 1)[0].strip(" -._")
        if len(_title_tokens_for_collection(left)) >= 2:
            return left

    # Episode/Part/Chapter usati spesso nei sequel.
    m = re.search(r"\b(?:episode|episodio|part|parte|chapter|capitolo)\s+(?:\d+|[IVXLCDM]+)\b", title, flags=re.I)
    if m:
        left = title[:m.start()].strip(" -._:")
        if len(_title_tokens_for_collection(left)) >= 2:
            return left

    # Numero/romano finale: Mission Impossible 2, Rocky IV, ecc.
    m = re.search(r"\s+(?:\d{1,2}|[IVXLCDM]{1,6})\s*$", title, flags=re.I)
    if m:
        left = title[:m.start()].strip(" -._:")
        if len(_title_tokens_for_collection(left)) >= 2:
            return left

    return None



def _strip_movie_release_noise_keep_sequel_number(title: str) -> str:
    """Pulisce rumore release per film senza eliminare numeri sequel finali tipo 2/3/4."""
    title = re.sub(r"\s+", " ", title or "").strip(" -._")
    if not title:
        return ""
    tokens = title.split()
    while tokens:
        low = tokens[-1].lower()
        # anni e tag release sì, numeri piccoli no: possono essere sequel.
        if BARE_YEAR_PAT.fullmatch(tokens[-1]) or low in {"ita","eng","multi","sub","subs","mux","webrip","webdl","web-dl","bdrip","bluray","hdtv","hdrip","dvdrip","rip","x264","x265","hevc","aac","dts","ac3","eac3","1080p","2160p","720p","4k","uhd"}:
            tokens.pop()
            continue
        break
    return " ".join(tokens)


def _shared_prefix_collection_base(titles: List[str]) -> Dict[str, str]:
    """Raggruppa localmente i film della stessa scansione quando condividono una base chiara."""
    candidates: Dict[str, List[str]] = {}

    for title in titles:
        title = clean_movie_title_guess(title or "")
        if not title:
            continue
        direct = _collection_base_from_movie_title(title)
        if direct:
            key = Planner._collection_key(direct)
            if len(key.split()) >= 2:
                candidates.setdefault(key, []).append(direct)

        tokens = _title_tokens_for_collection(title)
        if len(tokens) >= 3:
            # Prefissi a 2 e 3 token: utile per Mission Impossible 2 / Mission Impossible Fallout.
            for n in (3, 2):
                if len(tokens) >= n:
                    key = " ".join(tokens[:n])
                    candidates.setdefault(key, []).append(title)

    # Tieni solo basi presenti almeno 2 volte; display robusto dal primo candidato diretto oppure title-case.
    out: Dict[str, str] = {}
    for key, vals in candidates.items():
        if len(vals) < 2:
            continue
        # Evita basi troppo generiche.
        if len(key.split()) < 2:
            continue
        direct_vals = [v for v in vals if Planner._collection_key(v) == key]
        if direct_vals:
            display = direct_vals[0]
        else:
            # Ricostruisci un display semplice dal prefisso significativo.
            display = " ".join(w.capitalize() for w in key.split())
        display = _collection_base_from_movie_title(display) or display
        out[key] = sanitize(display)
    return out



class GlobalSeriesResolver:
    """
    Raggruppa episodi per "serie" usando:
    - ID (tmdb_id / tvdb_id / imdb_id) se presenti
    - altrimenti uno slug del titolo base.
    """

    def __init__(self, logger: Callable[[str], None] = print):
        self.key_by_filename: Dict[str, str] = {}
        self.display_by_key: Dict[str, str] = {}
        self._logger = logger

    @staticmethod
    def _slug_tokens(s: str) -> List[str]:
        """Tokenizza e pulisce una stringa in 'token' usabili come chiave."""
        s = unicodedata.normalize("NFKD", s)
        s = "".join(c for c in s if not unicodedata.combining(c))
        raw = re.split(r"[^0-9a-zA-Z]+", s)
        out: List[str] = []
        for t in raw:
            t = t.lower().strip()
            if not t:
                continue
            # filtra rumore banale tipo "s", "e", ecc.
            if t in {"s", "e"}:
                continue
            out.append(t)
        return out

    @staticmethod
    def _slug_from_title(title: str) -> str:
        """Crea uno slug stabile da un titolo."""
        tokens = GlobalSeriesResolver._slug_tokens(title)
        if not tokens:
            return ""
        return "-".join(tokens)

    @staticmethod
    def _display_from_slug(slug: str) -> str:
        """Versione 'umana' dello slug (per uso nelle cartelle)."""
        if not slug:
            return "Series"
        parts = slug.replace("-", " ").split()
        return " ".join(w.capitalize() for w in parts)

    def _key_for(self, info: dict, base_title: str) -> str:
        """
        Sceglie una chiave stabile:
        - priorità agli ID (tmdb/imdb/tvdb)
        - fallback allo slug del titolo base
        """
        ids = info.get("ids") or {}
        if isinstance(ids, dict):
            for k in ("tmdb_id", "tvdb_id", "imdb_id"):
                v = (ids.get(k) or "").strip()
                if v:
                    return f"{k}:{v}"
        slug = self._slug_from_title(base_title)
        return slug or "series"

    @staticmethod
    def _tokens_from_filename(path: Path) -> List[str]:
        """
        Token di fallback dal nome file, se non abbiamo titoli AI decenti.
        """
        stem = path.stem
        # togli pattern tipo S01E05, 1x03 ecc. per evitare rumore
        stem = re.sub(r"[Ss]\d{1,2}[\s\.\-x_]*\d{1,3}", " ", stem)
        return GlobalSeriesResolver._slug_tokens(stem)

    def fit(
        self,
        items: List[Tuple[Path, dict, str]],
        tmdb_normalize: Optional[Callable[[str], str]] = None,
    ) -> None:
        """
        items: lista di tuple (path, info_AI, titolo_candidato)
        Costruisce:
        - key_by_filename: filename -> chiave gruppo
        - display_by_key: chiave -> titolo "bello" per la serie
        """
        key_by_file: Dict[str, str] = {}
        display_by_key: Dict[str, str] = {}

        # 1) Prima passata: decidi chiave per ogni file
        for p, info, cand_title in items:
            fname = p.name.lower()
            info = info or {}
            base_title = (cand_title or "").strip()

            # Se non abbiamo titolo decente, usa fallback dal filename
            if not base_title:
                base_title = " ".join(self._tokens_from_filename(p)) or p.stem

            key = self._key_for(info, base_title)

            key_by_file[fname] = key
            # salva un titolo base per la chiave (il primo che capita o il più lungo)
            disp = display_by_key.get(key)
            if not disp or len(base_title) > len(disp):
                display_by_key[key] = base_title

        # 2) Normalizzazione opzionale via TMDb (se fornita)
        if tmdb_normalize:
            for key, base_title in list(display_by_key.items()):
                try:
                    norm = tmdb_normalize(base_title)
                except Exception:
                    norm = None
                if norm:
                    self._logger(
                        f"[GROUP][TMDB] '{base_title}' -> '{norm}' (key={key})"
                    )
                    display_by_key[key] = norm

        # 3) Fallback: se qualche chiave ha titolo vuoto
        for key, base_title in list(display_by_key.items()):
            if not base_title:
                display_by_key[key] = self._display_from_slug(key)

        self.key_by_filename = key_by_file
        self.display_by_key = {
            key: self._display_from_slug(title) for key, title in display_by_key.items()
        }

    def get_series_title(self, filename: str) -> Tuple[str, str]:
        """
        Ritorna (chiave_gruppo, titolo_display) per il filename.
        Se non trova niente, usa un fallback basato sul nome file.
        """
        key = self.key_by_filename.get(filename.lower())
        disp = self.display_by_key.get(key)
        if key and disp:
            return key, disp

        # fallback totalmente locale
        base = Path(filename).stem
        base = re.sub(r"\W+", "-", base.lower())
        disp = " ".join(w.capitalize() for w in base.replace("-", " ").split()) or "Series"
        return base, disp


class Planner:
    def __init__(
        self,
        dst: Path,
        lang: str,
        tmdb_key: str,
        abs_rollover: int = 0,
        source_root: Optional[Path] = None,
    ):
        self.dst = Path(dst)
        self.source_root = Path(source_root) if source_root else None
        self.lang = lang
        self.tmdb_key = tmdb_key
        self.abs_rollover = max(0, abs_rollover)
        self._candidates: Dict[str, List[dict]] = {}
        self._existing_dirs = self._scan_existing_dirs()

    def _scan_existing_dirs(self) -> List[Path]:
        try:
            return [p for p in self.dst.iterdir() if p.is_dir()]
        except Exception:
            return []

    @staticmethod
    def _collection_key(value: str) -> str:
        value = strip_trailing_noise(local_clean_title(value or ""))
        value = COLLECTION_WORDS_RE.sub(" ", value)
        value = re.sub(r"[^a-zA-Z0-9]+", " ", value).lower()
        return re.sub(r"\s+", " ", value).strip()

    def _existing_collection_dir(self, collection_name: str) -> Optional[str]:
        target = self._collection_key(collection_name)
        if not target:
            return None
        best_name = None
        best_score = 0.0
        for path in self._existing_dirs:
            if YEAR_PAT.search(path.name):
                continue
            candidate = self._collection_key(path.name)
            if not candidate:
                continue
            score = SequenceMatcher(None, target, candidate).ratio()
            if target in candidate or candidate in target:
                score = max(score, 0.92)
            if score > best_score:
                best_name = path.name
                best_score = score
        return best_name if best_score >= 0.82 else None

    @staticmethod
    def _token_count_key(value: str) -> int:
        key = Planner._collection_key(value)
        return len([t for t in key.split() if t])

    def infer_existing_collection_dir_for_movie(self, movie_title: str) -> Optional[str]:
        """
        Fallback locale: se TMDb non restituisce belongs_to_collection, prova a
        riusare una cartella-saga gia presente nella destinazione.

        Esempio:
        - cartella esistente: "Pirati dei Caraibi"
        - nuovo film: "Pirati dei Caraibi - Ai confini del mondo"
        => mette il film dentro "Pirati dei Caraibi".

        Per evitare falsi positivi, non considera cartelle con anno e richiede che
        il nome cartella sia un prefisso reale del titolo e abbia almeno 2 token.
        "Matrix" da solo, quindi, non crea una saga per errore.
        """
        cleaned_movie = clean_movie_title_guess(movie_title)
        target = re.sub(r"[^a-zA-Z0-9]+", " ", cleaned_movie).lower()
        target = re.sub(r"\s+", " ", target).strip()
        if not target:
            return None

        best_name = None
        best_tokens = 0
        target_tokens = target.split()

        for path in self._existing_dirs:
            if YEAR_PAT.search(path.name):
                continue
            candidate = self._collection_key(path.name)
            if not candidate or candidate == target:
                continue
            cand_tokens = candidate.split()
            if len(cand_tokens) < 2:
                continue
            if len(target_tokens) <= len(cand_tokens):
                continue
            if target_tokens[: len(cand_tokens)] != cand_tokens:
                continue
            if len(cand_tokens) > best_tokens:
                best_tokens = len(cand_tokens)
                best_name = path.name

        return best_name

    def collection_dir_name(self, collection_name: Optional[str]) -> Optional[str]:
        if not collection_name:
            return None
        existing = self._existing_collection_dir(collection_name)
        if existing:
            return existing
        cleaned = sanitize(strip_trailing_noise(local_clean_title(collection_name)))
        cleaned = COLLECTION_WORDS_RE.sub(" ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -._")
        return sanitize(cleaned) if cleaned else None

    @staticmethod
    def _series_key(value: str) -> str:
        value = strip_trailing_noise(local_clean_title(value or ""))
        value = re.sub(r"\b(tv|serie|series|show|stagioni|stagione|season)\b", " ", value, flags=re.I)
        value = re.sub(r"[^a-zA-Z0-9]+", " ", value).lower()
        return re.sub(r"\s+", " ", value).strip()

    def series_dir_name(self, series_title: str) -> str:
        target = self._series_key(series_title)
        best_name = None
        best_score = 0.0
        if target:
            for path in self._existing_dirs:
                candidate = self._series_key(path.name)
                if not candidate:
                    continue
                score = SequenceMatcher(None, target, candidate).ratio()
                if target in candidate or candidate in target:
                    score = max(score, 0.92)
                if score > best_score:
                    best_name = path.name
                    best_score = score
        if best_name and best_score >= 0.84:
            return best_name
        return sanitize(series_title)

    def season_dir_name(self, series_dir: str, season: int) -> str:
        series_path = self.dst / series_dir
        try:
            for path in series_path.iterdir():
                if not path.is_dir():
                    continue
                match = SEASON_DIR_RE.search(path.name)
                if match and int(match.group(1)) == int(season):
                    return path.name
        except Exception:
            pass
        return f"Season {int(season):02d}"

    def normalize_se(
        self, info: dict, fname: str, meta: dict, sidecar: dict
    ) -> Tuple[Optional[int], Optional[int]]:
        s, e = parse_se_from_name(fname)
        if s is None or e is None:
            ms, me = meta.get("season"), meta.get("episode")
            if s is None and isinstance(ms, int):
                s = ms
            if e is None and isinstance(me, int):
                e = me
        if s is None or e is None:
            nfo = sidecar.get("nfo", {}) if sidecar else {}
            ns, ne = nfo.get("season"), nfo.get("episode")
            if s is None and isinstance(ns, int):
                s = ns
            if e is None and isinstance(ne, int):
                e = ne
        if (s is None or e is None) and info:
            ai_s, ai_e = info.get("season"), info.get("episode")
            ai_conf = float(info.get("confidence") or 0)
            if ai_conf >= AI_MIN_CONF_SE:
                if s is None and isinstance(ai_s, int):
                    s = ai_s
                if e is None and isinstance(ai_e, int):
                    e = ai_e

        if self.abs_rollover and e and e >= self.abs_rollover:
            new_s = 1 + (e - 1) // self.abs_rollover
            new_e = ((e - 1) % self.abs_rollover) + 1
            s, e = new_s, new_e
        return s, e

    def add_candidate(
        self,
        src: Path,
        content_type: str,
        show_or_title: str,
        season: Optional[int],
        episode: Optional[int],
        episode_title: Optional[str],
        year: Optional[str],
        confidence: Optional[float] = None,
        title_source: Optional[str] = None,
        match_status: Optional[str] = None,
        match_score: Optional[float] = None,
        suggestions: Optional[List[dict]] = None,
        collection_title: Optional[str] = None,
    ):
        if content_type == "movie":
            folder = f"{show_or_title} ({year})" if year else show_or_title
            collection_dir = self.collection_dir_name(collection_title)
            if not collection_dir:
                collection_dir = self.infer_existing_collection_dir_for_movie(show_or_title)
            out_dir = self.dst / collection_dir / sanitize(folder) if collection_dir else self.dst / sanitize(folder)
            out_name = f"{sanitize(show_or_title)}{src.suffix}"
            dest_base = out_dir / out_name
        else:
            series_dir = self.series_dir_name(show_or_title)
            season_folder = self.season_dir_name(series_dir, season or 1)
            out_dir = self.dst / series_dir / season_folder
            episode_part = f"S{(season or 1):02d}E{(episode or 1):02d}"
            if episode_title:
                episode_part = f"{episode_part} - {sanitize(episode_title)}"
            out_name = (
                f"{sanitize(series_dir)} - "
                f"{episode_part}{src.suffix}"
            )
            dest_base = out_dir / out_name

        cand = {
            "src": src,
            "dest_dir": out_dir,
            "dest_base": Path(dest_base),
            "score": quality_score_from_name(src.name),
            "series_title": show_or_title,
            "season": season,
            "episode": episode,
            "episode_title": episode_title,
            "media_type": content_type,
            "year": year,
            "confidence": confidence,
            "title_source": title_source,
            "match_status": match_status,
            "match_score": match_score,
            "suggestions": suggestions or [],
            "collection_title": collection_title,
        }
        self._candidates.setdefault(str(dest_base), []).append(cand)

    def export_plan(self) -> Plan:
        items: List[PlanItem] = []
        for dest_base, cands in self._candidates.items():
            cands.sort(key=lambda c: c["score"], reverse=True)
            winner = cands[0]

            src = winner["src"]
            out_dir = winner["dest_dir"]
            final_path = winner["dest_base"]
            if winner["media_type"] == "tv":
                series_dir = out_dir.parent.name
                season_dir = out_dir.name
            else:
                relative_parent = final_path.parent.relative_to(self.dst)
                parts = relative_parent.parts
                series_dir = parts[0] if parts else None
                season_dir = parts[1] if len(parts) > 1 else None

            year_val: Optional[int] = None
            wy = winner.get("year")
            if wy is not None:
                try:
                    wy_str = str(wy)
                    if wy_str.isdigit():
                        year_val = int(wy_str)
                except Exception:
                    year_val = None

            pi = PlanItem(
                id=(abs(hash(str(src))) % (10**8)).__format__("08d"),
                src_path=str(src),
                media_type=winner["media_type"],
                series_title=winner["series_title"],
                season=winner["season"],
                episode=winner["episode"],
                episode_title=winner.get("episode_title"),
                dest=DestInfo(
                    series_dir=series_dir,
                    season_dir=season_dir,
                    filename=final_path.name,
                    full_path=str(final_path),
                ),
                action="move",
                on_conflict="rename",
                quality=winner["score"],
                notes=None,
                confidence=winner.get("confidence"),
                title_source=winner.get("title_source"),
                year=year_val,
                match_status=winner.get("match_status"),
                match_score=winner.get("match_score"),
                suggestions=winner.get("suggestions") or [],
            )
            items.append(pi)

        plan = Plan(
            version=1,
            created_at=datetime.now().astimezone().isoformat(),
            root_destination=str(self.dst),
            items=items,
            source_root=str(self.source_root) if self.source_root else None,
        )
        return plan


# --------------- Orchestrator: scan -> plan ---------------
def detect_content_type(info: dict, forced_type: Optional[str], fname: str) -> str:
    """Decide se è movie o tv combinando AI + pattern nel nome."""
    if forced_type == "movie":
        return "movie"
    if forced_type == "tv":
        return "tv"

    t = (info.get("type") or "").lower()
    try:
        conf = float(info.get("confidence") or 0.0)
    except Exception:
        conf = 0.0

    strong_tv_pattern = bool(
        RE_SXXEYY.search(fname)
        or RE_XXxYY.search(fname)
        or RE_SEASON_WORD.search(fname)
    )

    if strong_tv_pattern:
        if t == "movie" and conf >= 0.90:
            return "movie"
        return "tv"

    if t == "tv" and conf >= 0.70:
        return "tv"

    return "movie"


def _info_confidence(info: dict) -> float:
    try:
        return float((info or {}).get("confidence") or 0.0)
    except Exception:
        return 0.0


def _listify_titles(value) -> List[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        out: List[str] = []
        for item in value:
            if isinstance(item, dict):
                item = item.get("title") or item.get("name") or item.get("value")
            if item:
                out.append(str(item))
        return out
    return []


def _clean_title_aliases(*values, limit: int = 14) -> List[str]:
    aliases: List[str] = []
    seen = set()
    for value in values:
        for item in _listify_titles(value) if not isinstance(value, Path) else [value.stem]:
            raw = str(item or "").strip()
            if not raw:
                continue
            variants = [raw, YEAR_PAT.sub("", raw).strip()]
            cleaned = strip_trailing_noise(local_clean_title(raw))
            if cleaned and cleaned != raw:
                variants.append(cleaned)
            for variant in variants:
                variant = re.sub(r"\s+", " ", variant).strip(" -._")
                key = variant.lower()
                if len(key) < 2 or key in seen:
                    continue
                aliases.append(variant)
                seen.add(key)
                if len(aliases) >= limit:
                    return aliases
    return aliases




def movie_filename_guess(fname: str) -> str:
    """Guess locale per FILM: conserva sottotitoli/franchise dopo " - ".

    filename_show_guess() e local_clean_title() sono volutamente aggressivi per
    le serie TV; per i film tagliare al primo " - " rovina esempi come
    "Pirati dei Caraibi - Ai confini del mondo".
    """
    stem = Path(fname).stem
    stem = re.sub(r"\[[^\]]*\]", " ", stem)
    stem = re.sub(r"\([^)]*\)", " ", stem)
    stem = YEAR_PAT.sub(" ", stem)
    stem = BARE_YEAR_PAT.sub(" ", stem)
    stem = re.split(
        r"\b(?:ITA|ENG|MULTI|SUB|SUBS|DLMux|DL-Mux|Mux|WEBDL|WEB[- ]?DL|WEBRip|BluRay|BDRip|BRRip|HDTV|CAM|TS|TC|XviD|DivX|x264|x265|H\.?264|H\.?265|HEVC|AV1|AC3|EAC3|DDP?|AAC|DTS|10bit|8bit|HDR10|HDR|2160p|1080p|720p|540p|480p|4K|UHD)\b",
        stem,
        maxsplit=1,
        flags=re.I,
    )[0]
    stem = re.sub(r"[_.]+", " ", stem)
    stem = re.sub(r"\s*-\s*", " - ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -._")
    return _strip_movie_release_noise_keep_sequel_number(stem) or filename_show_guess(fname)


def clean_movie_title_guess(value: str) -> str:
    title = str(value or "")
    title = re.sub(r"\[[^\]]*\]", " ", title)
    title = re.sub(r"\([^)]*\)", " ", title)
    title = YEAR_PAT.sub(" ", title)
    title = BARE_YEAR_PAT.sub(" ", title)
    title = re.split(
        r"\b(?:ITA|ENG|MULTI|SUB|SUBS|DLMux|DL-Mux|Mux|WEBDL|WEB[- ]?DL|WEBRip|BluRay|BDRip|BRRip|HDTV|CAM|TS|TC|XviD|DivX|x264|x265|H\.?264|H\.?265|HEVC|AV1|AC3|EAC3|DDP?|AAC|DTS|10bit|8bit|HDR10|HDR|2160p|1080p|720p|540p|480p|4K|UHD)\b",
        title,
        maxsplit=1,
        flags=re.I,
    )[0]
    title = re.sub(r"[_.]+", " ", title)
    title = re.sub(r"\s*-\s*", " - ", title)
    title = re.sub(r"\s+", " ", title).strip(" -._")
    return _strip_movie_release_noise_keep_sequel_number(title)


def movie_year_hint(path: Path, info: Optional[dict] = None) -> Optional[int]:
    """Find a movie year from AI info, filename, or existing parent folders."""
    info = info or {}
    raw = info.get("year")
    if raw:
        try:
            return int(raw)
        except Exception:
            pass
    for text in (path.stem, path.parent.name, path.parent.parent.name if path.parent else ""):
        year = extract_year_from_stem(str(text))
        if year:
            return int(year)
        match = BARE_YEAR_PAT.search(str(text))
        if match:
            return int(match.group(0))
    return None

def _best_ai_title(info: dict, content_type: str) -> str:
    info = info or {}
    if content_type == "movie":
        return (info.get("movie_title") or info.get("series_title") or "").strip()
    return (info.get("series_title") or info.get("movie_title") or "").strip()


def _ids_from_sources(info: dict, meta: Optional[dict] = None, side: Optional[dict] = None) -> dict:
    ids: dict = {}

    tags = (meta or {}).get("tags") or {}
    for key in ("tmdb_id", "tvdb_id", "imdb_id"):
        value = tags.get(key) or tags.get(key.upper())
        if value:
            ids[key] = str(value)

    nfo = (side or {}).get("nfo") or {}
    for src_key, dst_key in (
        ("tmdbid", "tmdb_id"),
        ("tmdb_id", "tmdb_id"),
        ("tvdbid", "tvdb_id"),
        ("tvdb_id", "tvdb_id"),
        ("imdbid", "imdb_id"),
        ("imdb_id", "imdb_id"),
    ):
        value = nfo.get(src_key)
        if value:
            ids[dst_key] = str(value)

    ai_ids = (info or {}).get("ids") or {}
    if isinstance(ai_ids, dict):
        for key in ("tmdb_id", "tvdb_id", "imdb_id"):
            value = ai_ids.get(key)
            if value and key not in ids:
                ids[key] = str(value)

    return ids


def scan_and_build_plan(
    src: Path, dst: Path, mode: str, lang: str, abs_rollover: int
) -> Plan:
    load_env_file()

    src = Path(src)
    dst = Path(dst)

    # --- scan filesystem ---
    files = [
        p
        for p in src.rglob("*")
        if p.is_file()
        and p.suffix.lower() in VIDEO_EXTS
        and not any(part in IGNORED_DIRS for part in p.parts)
    ]

    log(f"[SCAN] Avvio scansione e normalizzazione…")
    log(f"[SCAN] Cartella sorgente: {src}")
    log(f"[SCAN] File video trovati: {len(files)}")

    tmdb_key = os.getenv("TMDB_API_KEY") or os.getenv("TMDB_KEY") or ""
    openai_key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENAI_APIKEY") or ""

    log(f"[SCAN] TMDb key presente: {bool(tmdb_key)}")
    log(f"[SCAN] OpenAI key presente: {bool(openai_key)}")

    forced_type: Optional[str] = None
    if mode in {"movies", "movie"}:
        forced_type = "movie"
    elif mode in {"tv", "series", "shows"}:
        forced_type = "tv"

    # --- AI normalizer ---
    ai = AINormalizer(openai_key, lang=lang)
    evidences = [ai.build_evidence(f, forced_type or "auto") for f in files]
    mapping = ai.normalize_batch(evidences) if evidences else {}

    # --- TMDb availability ---
    tmdb_enabled = os.getenv("TMDB_ENABLED", "1").lower() not in {"0", "false", "no"}
    if tmdb_enabled and tmdb_key and tmdb_ping(tmdb_key):
        effective_tmdb_key = tmdb_key
        log("[SCAN] TMDb abilitato (ping OK)")
    else:
        effective_tmdb_key = ""
        if not tmdb_enabled:
            log("[SCAN] TMDb disabilitato da configurazione")
        elif tmdb_key:
            log("[SCAN] TMDb key presente ma ping fallito, disabilitato")
        else:
            log("[SCAN] TMDb non configurato, salto risoluzione remota")

    planner = Planner(
        dst=dst,
        lang=lang,
        tmdb_key=effective_tmdb_key,
        abs_rollover=abs_rollover,
        source_root=src,
    )

    log(f"[SCAN] AI disponibile: {ai.available()}  mode={mode}  forced_type={forced_type}")

    # --- prepara grouping TV per serie ---
    tv_items: List[Tuple[Path, dict, str]] = []
    for f in files:
        info = mapping.get(f.name.lower()) or {}
        content_type = detect_content_type(info, forced_type, f.name)
        if content_type != "movie":
            local_guess = (filename_show_guess(f.name) or "").strip()
            ai_title = _best_ai_title(info, "tv")
            cand_title = ai_title if _info_confidence(info) >= AI_MIN_CONF_TITLE and ai_title else local_guess
            if not cand_title:
                cand_title = local_clean_title(Path(f.stem).name.split(" - ", 1)[0])
            tv_items.append((f, info, cand_title))

    tmdb_detail_cache: Dict[Tuple, dict] = {}

    def _tmdb_detail(
        title: str,
        kind: str,
        year: Optional[int],
        aliases: Optional[List[str]],
        ids: Optional[dict],
    ) -> dict:
        alias_key = tuple(a.lower() for a in (aliases or [])[:8])
        ids = ids or {}
        ids_key = tuple((k, str(ids.get(k) or "")) for k in ("tmdb_id", "tvdb_id", "imdb_id"))
        cache_key = (kind, title.lower(), year, alias_key, ids_key)
        if cache_key not in tmdb_detail_cache:
            match = tmdb_resolve_detailed(
                title,
                kind,
                year,
                aliases,
                planner.lang,
                planner.tmdb_key,
                ids or {},
            )
            tmdb_detail_cache[cache_key] = match
            matched_title = (match.get("title") or "").strip().lower()
            if matched_title:
                tmdb_detail_cache.setdefault((kind, matched_title, year, alias_key, ids_key), match)
        return tmdb_detail_cache[cache_key]

    def _tmdb_norm(title: str) -> str:
        if not planner.tmdb_key or not title:
            return title
        match = _tmdb_detail(
            title,
            "tv",
            None,
            None,
            {},
        )
        if match.get("status") == "matched":
            return match.get("title") or title
        return title

    resolver = GlobalSeriesResolver(logger=lambda m: None)
    if tv_items:
        log(f"[SCAN] Raggruppo {len(tv_items)} episodi per serie…")
        resolver.fit(tv_items, tmdb_normalize=_tmdb_norm)

    # --- raggruppamento locale film/saghe nella stessa scansione ---
    movie_seed_by_file: Dict[str, str] = {}
    for f in files:
        info = mapping.get(f.name.lower()) or {}
        content_type = detect_content_type(info, forced_type, f.name)
        if content_type != "movie":
            continue
        raw_guess = movie_filename_guess(f.name)
        ai_title = _best_ai_title(info, "movie")
        try:
            ai_conf = float(info.get("confidence") or 0.0)
        except Exception:
            ai_conf = 0.0
        seed = ai_title if ai_conf >= AI_MIN_CONF_TITLE and ai_title else raw_guess
        seed = clean_movie_title_guess(seed or raw_guess)
        if seed:
            movie_seed_by_file[f.name.lower()] = seed

    local_collection_by_key = _shared_prefix_collection_base(list(movie_seed_by_file.values()))
    local_collection_for_file: Dict[str, str] = {}
    if local_collection_by_key:
        for fname, seed in movie_seed_by_file.items():
            seed_key = Planner._collection_key(seed)
            best_key = ""
            for coll_key in local_collection_by_key:
                if seed_key == coll_key or seed_key.startswith(coll_key + " "):
                    if len(coll_key) > len(best_key):
                        best_key = coll_key
            if best_key:
                local_collection_for_file[fname] = local_collection_by_key[best_key]
        log(f"[MOVIE][GROUP] Saghe locali rilevate: {sorted(set(local_collection_for_file.values()))}")

    total = len(files)
    tv_match_cache: Dict[str, dict] = {}
    # --- main loop: costruzione canditati ---
    for idx, f in enumerate(files, start=1):
        # log di avanzamento ogni 10 file (o al primo/ultimo)
        if idx == 1:
            log(f"[SCAN] Inizio analisi file: {f.name}")
        elif idx == total:
            log(f"[SCAN] Analisi completata ({idx}/{total})")
        elif idx % 10 == 0:
            log(f"[SCAN] Analizzati {idx}/{total} file… (ultimo: {f.name})")

        info = mapping.get(f.name.lower()) or {
            "type": forced_type or ("tv" if looks_like_tv_soft(f.name) else "movie"),
            "series_title": filename_show_guess(f.name),
            "movie_title": filename_show_guess(f.name),
            "episode_title": None,
            "season": None,
            "episode": None,
            "year": extract_year_from_stem(Path(f.name).stem),
            "alternate_titles": None,
            "ids": {"tmdb_id": None, "tvdb_id": None, "imdb_id": None},
            "confidence": 0.5,
            "looks_episode_title": False,
        }

        content_type = detect_content_type(info, forced_type, f.name)

        # --------- MOVIES ---------
        if content_type == "movie":
            raw_guess = movie_filename_guess(f.name)
            ai_series = (info.get("series_title") or "").strip()
            ai_movie = (info.get("movie_title") or "").strip()
            try:
                ai_conf = float(info.get("confidence") or 0.0)
            except Exception:
                ai_conf = 0.0

            year_hint = movie_year_hint(f, info)

            log(
                f"[MOVIE][PRE] file={f.name!r} "
                f"raw_guess={raw_guess!r} ai_series={ai_series!r} "
                f"ai_movie={ai_movie!r} ai_conf={ai_conf!r} year_hint={year_hint!r}"
            )

            # Scegliamo la base del titolo:
            # - se l'AI è sicura, usiamo il titolo AI
            # - altrimenti usiamo il guess dal filename
            if ai_conf >= AI_MIN_CONF_TITLE and (ai_movie or ai_series):
                base_raw_title = ai_movie or ai_series
                title_source = "ai"
            else:
                base_raw_title = raw_guess
                title_source = "filename"

            base_raw_title = base_raw_title or raw_guess
            clean_base = clean_movie_title_guess(base_raw_title)
            if not clean_base:
                clean_base = base_raw_title

            guess = clean_base
            title = guess
            year_str = str(year_hint) if year_hint else None
            match_status = "not-checked"
            match_score = None
            suggestions: List[dict] = []
            collection_title = None

            ids: dict = {}

            # --- TMDb (se disponibile) ---
            if planner.tmdb_key:
                meta = ffprobe_meta(f)
                side = read_sidecar(f)

                ids = _ids_from_sources(info, meta, side)
                nfo = side.get("nfo") or {}
                aliases = _clean_title_aliases(
                    guess,
                    raw_guess,
                    ai_movie,
                    ai_series,
                    info.get("alternate_titles"),
                    meta.get("title"),
                    meta.get("album"),
                    nfo.get("title"),
                    f.parent.name,
                )

                match = _tmdb_detail(
                    guess,
                    "movie",
                    year_hint,
                    aliases or None,
                    ids,
                )
                match_status = match.get("status") or "not-found"
                match_score = match.get("score")
                suggestions = match.get("suggestions") or []
                collection = match.get("collection") or {}
                if isinstance(collection, dict):
                    collection_title = collection.get("name")

                if match_status == "matched":
                    tmdb_title = match.get("title") or title
                    title = _non_cjk_or_fallback(tmdb_title, guess)
                    if title != tmdb_title:
                        title_source = "filename-tmdb-cjk-guard"
                    else:
                        title_source = "tmdb-id" if ids else "tmdb-search"
                    year_str = match.get("year") or year_str
                elif match_status == "suggested":
                    title_source = "tmdb-suggest"
                else:
                    title_source = "filename-no-match"

            log(
                f"[MOVIE][FINAL] file={f.name!r} "
                f"title={title!r} year={year_str!r} source={title_source} "
                f"match={match_status} score={match_score} ids={ids}"
            )

            if not collection_title:
                collection_title = local_collection_for_file.get(f.name.lower())

            planner.add_candidate(
                f,
                "movie",
                title,
                None,
                None,
                None,
                year_str,
                confidence=info.get("confidence"),
                title_source=title_source,
                match_status=match_status,
                match_score=match_score,
                suggestions=suggestions,
                collection_title=collection_title,
            )
            continue

        # --------- TV ---------
        key, series_display = resolver.get_series_title(f.name)
        match_status = "not-checked"
        match_score = None
        suggestions: List[dict] = []
        meta = ffprobe_meta(f)
        side = read_sidecar(f)
        if planner.tmdb_key:
            tv_cache_key = f"{key}:{series_display.lower()}"
            match = tv_match_cache.get(tv_cache_key)
            if match is None:
                ids = _ids_from_sources(info, meta, side)
                nfo = side.get("nfo") or {}
                aliases = _clean_title_aliases(
                    series_display,
                    _best_ai_title(info, "tv"),
                    filename_show_guess(f.name),
                    info.get("alternate_titles"),
                    meta.get("show"),
                    meta.get("series"),
                    meta.get("album"),
                    nfo.get("title"),
                    f.parent.name,
                    f.parent.parent.name if f.parent and f.parent.parent else "",
                )
                match = _tmdb_detail(
                    series_display,
                    "tv",
                    None,
                    aliases or None,
                    ids,
                )
                tv_match_cache[tv_cache_key] = match

            match_status = match.get("status") or "not-found"
            match_score = match.get("score")
            suggestions = match.get("suggestions") or []
            if match_status == "matched":
                series_display = match.get("title") or series_display

        s, e = planner.normalize_se(info, f.name, meta, side)
        if not (s and e):
            s = s or 1
            e = e or 1

        episode_title = None
        tmdb_id = match.get("tmdb_id") if planner.tmdb_key and match_status == "matched" else None
        if tmdb_id:
            episode_title = tmdb_episode_title(
                int(tmdb_id),
                int(s),
                int(e),
                planner.lang,
                planner.tmdb_key,
            )
        if not episode_title:
            episode_title = info.get("episode_title")

        planner.add_candidate(
            f,
            "tv",
            series_display,
            s,
            e,
            episode_title,
            None,
            confidence=info.get("confidence"),
            title_source=(
                "tmdb-search"
                if match_status == "matched"
                else ("tmdb-suggest" if match_status == "suggested" else "ai/group")
            ),
            match_status=match_status,
            match_score=match_score,
            suggestions=suggestions,
        )

    log("[SCAN] Piano costruito, preparo export…")
    return planner.export_plan()


# --------------- Apply plan ---------------
def _ensure_dirs(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)


def _resolve_conflict(dst: Path, policy: str) -> Optional[Path]:
    if not dst.exists():
        return dst
    if policy == "skip":
        return None
    if policy == "overwrite":
        return dst
    base = dst.stem
    suf = dst.suffix
    parent = dst.parent
    i = 1
    while True:
        cand = parent / f"{base} ({i}){suf}"
        if not cand.exists():
            return cand
        i += 1
