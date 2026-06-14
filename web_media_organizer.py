# -*- coding: utf-8 -*-
import os
import json
import subprocess
import threading
import queue
import time
from pathlib import Path
from typing import Dict, Any, Optional, Callable
from functools import wraps

import requests
import organizza_media_ai.ai_client as ai_client_module
import organizza_media_ai.executor as executor_module
import organizza_media_ai.planner as planner_module
import organizza_media_ai.tmdb_client as tmdb_client_module
import organizza_media_ai.utils as utils_module
from flask import (
    Flask,
    render_template,
    request,
    jsonify,
    Response,
    stream_with_context,
)

# -----------------------------
# Import del motore organizer
# -----------------------------
import organizza_media_ai as organizer
from organizza_media_ai.media_meta import ffprobe_executable
from organizza_media_ai.utils import load_env_file

load_env_file()

APP_VERSION = "rapid-20260614-3"

app = Flask(
    __name__,
    template_folder="templates",
    static_folder="templates/static",
    static_url_path="/static",
)


# ============== SECURITY & VALIDATION ==============
def validate_path(path_str: str, base_dir: Optional[str] = None) -> Path:
    """Valida e sanitizza un path per prevenire path traversal."""
    if not path_str or not isinstance(path_str, str):
        raise ValueError("Path non valido")
    
    try:
        path_obj = Path(path_str).resolve()
    except (ValueError, RuntimeError) as e:
        raise ValueError(f"Path non risolvibile: {e}")
    
    # Se base_dir è specificato, verifica che il path sia dentro di esso
    if base_dir:
        try:
            base = Path(base_dir).resolve()
            path_obj.relative_to(base)
        except ValueError:
            raise ValueError(f"Path fuori dalla directory autorizzata")
    
    return path_obj


def validate_query_params(f: Callable) -> Callable:
    """Decorator per validare parametri query comuni."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        src = request.args.get("src", "").strip()
        dst = request.args.get("dst", "").strip()
        mode = request.args.get("mode", "auto").lower()
        lang = request.args.get("lang", "it-IT").strip()
        
        if not src:
            return jsonify({"error": "src è obbligatorio"}), 400
        if not dst:
            dst = src
        
        if mode not in ("auto", "movies", "tv"):
            mode = "auto"
        
        if lang not in ("it-IT", "en-US", "es-ES", "fr-FR", "de-DE"):
            lang = "it-IT"
        
        try:
            validate_path(src)
            validate_path(dst)
        except ValueError as e:
            return jsonify({"error": f"Path non valido: {str(e)}"}), 400
        
        return f(*args, **kwargs)
    return wrapper


# ----------------- CACHE CONTROL -----------------
@app.after_request
def add_no_cache_headers(response):
    """Evita che il browser tenga in cache vecchi HTML/JS/CSS durante gli aggiornamenti."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response

# ----------------- ROUTES BASE -----------------
@app.get("/")
def index() -> str:
    """Pagina principale con l'interfaccia web."""
    return render_template("index.html", app_version=APP_VERSION)


# ============== GENERIC API STATUS CHECK ==============
def env_bool(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).lower() not in {"0", "false", "no", "off", ""}


def normalize_openai_base_url(value: str) -> str:
    value = (value or "").strip().rstrip("/")
    if not value:
        return ""
    return value if value.endswith("/v1") else f"{value}/v1"


def check_api_status(
    api_key: str, 
    endpoint: str, 
    headers_fn: Optional[Callable[[str], Dict]] = None,
    timeout: int = 8
) -> Dict[str, Any]:
    """Verifica generica dello stato di un'API."""
    if not api_key:
        return {"present": False, "ok": False, "msg": f"Chiave API non impostata"}
    
    try:
        headers = headers_fn(api_key) if headers_fn else {}
        params = {} if headers_fn else {"api_key": api_key}
        r = requests.get(endpoint, headers=headers, params=params, timeout=timeout)
        
        if r.status_code == 200:
            return {"present": True, "ok": True, "msg": "Chiave valida"}
        if r.status_code == 401:
            return {"present": True, "ok": False, "msg": "Chiave non valida (401)"}
        if r.status_code in (403, 429):
            return {"present": True, "ok": False, "msg": f"Accesso negato/limitato ({r.status_code})"}
        return {"present": True, "ok": False, "msg": f"HTTP {r.status_code}"}
    except Exception as e:
        return {"present": True, "ok": False, "msg": f"Errore: {e.__class__.__name__}"}


def check_local_ai_status(base_url: str) -> Dict[str, Any]:
    api_key = os.getenv("LOCAL_AI_API_KEY", "lm-studio")
    wanted_model = (os.getenv("LOCAL_AI_MODEL") or "").strip()
    if not base_url:
        return {"present": False, "ok": False, "msg": "Locale: URL non impostato"}

    try:
        r = requests.get(
            f"{base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=4,
        )
        if r.status_code != 200:
            return {
                "present": True,
                "ok": False,
                "msg": f"Locale: HTTP {r.status_code}",
            }
        data = r.json()
        model_ids = [
            str(item.get("id") or "").strip()
            for item in data.get("data", [])
            if isinstance(item, dict) and item.get("id")
        ]
        if wanted_model and wanted_model in model_ids:
            return {
                "present": True,
                "ok": True,
                "msg": f"Locale: modello attivo {wanted_model}",
            }
        if wanted_model:
            visible = ", ".join(model_ids[:3]) if model_ids else "nessuno"
            return {
                "present": True,
                "ok": False,
                "msg": f"Locale: carica {wanted_model} in LM Studio. Vedo: {visible}",
            }
        return {
            "present": True,
            "ok": bool(model_ids),
            "msg": f"Locale: modelli visibili {len(model_ids)}",
        }
    except Exception as e:
        return {
            "present": True,
            "ok": False,
            "msg": f"Locale: errore {e.__class__.__name__}",
        }


# ============== API SPECIFIC CHECKS ==============
@app.get("/check")
def check_apis() -> Response:
    """Verifica lo stato di TMDb, OpenAI e ffprobe."""
    load_env_file(override=True)
    tmdb_key = os.getenv("TMDB_API_KEY") or os.getenv("TMDB_KEY") or ""
    openai_key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENAI_APIKEY") or ""
    local_ai_enabled = env_bool("LOCAL_AI_ENABLED", "0")
    local_ai_base_url = normalize_openai_base_url(
        os.getenv("LOCAL_AI_BASE_URL") or os.getenv("OPENAI_BASE_URL") or ""
    )

    tmdb = check_api_status(tmdb_key, "https://api.themoviedb.org/3/configuration")
    if local_ai_enabled and local_ai_base_url:
        openai = check_local_ai_status(local_ai_base_url)
    else:
        openai = check_api_status(
            openai_key,
            "https://api.openai.com/v1/models",
            lambda key: {"Authorization": f"Bearer {key}"}
        )
    ffprobe = check_ffprobe_status()

    return jsonify({"tmdb": tmdb, "openai": openai, "ffprobe": ffprobe})


def check_ffprobe_status() -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            [ffprobe_executable(), "-version"],
            capture_output=True,
            text=True,
            timeout=4,
        )
        if proc.returncode == 0:
            return {"present": True, "ok": True, "msg": "ffprobe disponibile"}
        return {"present": True, "ok": False, "msg": "ffprobe non eseguibile"}
    except FileNotFoundError:
        return {"present": False, "ok": False, "msg": "ffprobe non trovato"}
    except Exception as e:
        return {
            "present": True,
            "ok": False,
            "msg": f"Errore: {e.__class__.__name__}",
        }


# ============== /PLAN_STREAM: GENERAZIONE PIANO CON SSE ==============
@app.get("/plan_stream")
@validate_query_params
def plan_stream() -> Response:
    load_env_file(override=True)
    src = request.args.get("src", "").strip()
    dst = request.args.get("dst", "").strip() or src
    mode = request.args.get("mode", "auto").lower()
    lang = request.args.get("lang", "it-IT").strip()

    try:
        abs_rollover = int(request.args.get("abs_rollover", "0") or "0")
    except (ValueError, TypeError):
        abs_rollover = 0

    q: "queue.Queue[str]" = queue.Queue(maxsize=1000)

    # Monkeypatch logger → invia log allo stream (solo se organizer.log esiste)
    log_targets = [
        organizer,
        utils_module,
        planner_module,
        ai_client_module,
        tmdb_client_module,
        executor_module,
    ]
    orig_logs = {
        target: getattr(target, "log", None)
        for target in log_targets
        if getattr(target, "log", None) is not None
    }

    def put_event(event: str, **payload: Any) -> None:
        try:
            q.put_nowait(json.dumps({"event": event, **payload}))
        except queue.Full:
            pass

    def status(phase: str, pct: int, current: int = 0, total: int = 0, item: str = "") -> None:
        put_event(
            "status",
            phase=phase,
            pct=max(0, min(100, int(pct))),
            current=max(0, int(current or 0)),
            total=max(0, int(total or 0)),
            item=item or "",
        )

    def stream_log(msg: str, level: str = "INFO", end: str = "\n") -> None:
        """Logger che scrive nella coda SSE invece che su stdout."""
        text = msg.strip()
        put_event("log", msg=f"[{level}] {text}")

        lower = text.lower()
        if "file video trovati:" in lower:
            try:
                total = int(text.rsplit(":", 1)[1].strip())
            except Exception:
                total = 0
            status("Scansione file", 12, 0, total)
        elif "analisi ai batch" in lower:
            import re

            m = re.search(r"batch\s+(\d+)-(\d+)\s+di\s+(\d+)", lower)
            if m:
                current = int(m.group(2))
                total = int(m.group(3))
                pct = 20 + int((current / max(total, 1)) * 30)
                status("AI locale", pct, current, total)
            else:
                status("AI locale", 35)
        elif "tmdb abilitato" in lower or "[tmdb]" in lower:
            status("Ricerca TMDb", 58)
        elif "raggruppo" in lower:
            status("Raggruppo serie", 62)
        elif "inizio analisi file:" in lower:
            item = text.split(":", 1)[-1].strip()
            status("Analisi file", 65, 1, 0, item)
        elif "analizzati " in lower and "/" in lower:
            import re

            m = re.search(r"analizzati\s+(\d+)/(\d+).*ultimo:\s*(.+?)\)?$", text, re.I)
            if m:
                current = int(m.group(1))
                total = int(m.group(2))
                item = m.group(3).strip(" )")
                pct = 65 + int((current / max(total, 1)) * 20)
                status("Analisi file", pct, current, total, item)
        elif "analisi completata" in lower:
            status("Costruzione piano", 88)
        elif "piano costruito" in lower:
            status("Preparazione risultati", 92)

    def video_count(path: Path) -> int:
        try:
            return sum(
                1
                for p in path.rglob("*")
                if p.is_file()
                and p.suffix.lower() in organizer.VIDEO_EXTS
                and not any(part in organizer.IGNORED_DIRS for part in p.parts)
            )
        except Exception:
            return 0

    def worker() -> None:
        try:
            for target in orig_logs:
                target.log = stream_log  # type: ignore[attr-defined]

            # log lato web, così qualcosa si vede SEMPRE
            status("Avvio", 5)
            put_event("log", msg="[WEB] Avvio scansione e normalizzazione")
            src_path = Path(src)
            dst_path = Path(dst)
            put_event("log", msg=f"[WEB] Sorgente: {src_path}")
            put_event("log", msg=f"[WEB] Destinazione: {dst_path}")

            if not src_path.exists() or not src_path.is_dir():
                status("Cartella non trovata", 100, item=str(src_path))
                put_event(
                    "log",
                    msg=f"[WEB] ERRORE: la cartella sorgente non esiste o non è una cartella: {src_path}",
                )
                put_event(
                    "plan",
                    data=organizer.asdict(
                        organizer.Plan(1, "", str(dst_path), [], source_root=str(src_path))
                    ),
                )
                return

            total_videos = video_count(src_path)
            status("Scansione file", 10, 0, total_videos, str(src_path))
            put_event("log", msg=f"[WEB] Video trovati nella sorgente: {total_videos}")
            if total_videos == 0:
                status("Nessun video trovato", 100, 0, 0, str(src_path))
                put_event(
                    "log",
                    msg="[WEB] Nessun file video supportato trovato. Controlla percorso o estensioni.",
                )
                put_event(
                    "plan",
                    data=organizer.asdict(
                        organizer.Plan(1, "", str(dst_path), [], source_root=str(src_path))
                    ),
                )
                return

            plan = organizer.scan_and_build_plan(
                src_path,
                dst_path,
                mode,
                lang,
                abs_rollover,
            )

            status("Invio piano", 96)
            put_event("log", msg="[WEB] Piano generato, preparo invio al client")
            put_event("plan", data=organizer.asdict(plan))
            status("Piano pronto", 100, len(plan.items), len(plan.items))
            put_event("log", msg="[WEB] Piano inviato, pronto per la revisione")
        except Exception as e:
            status("Errore", 100, item=f"{e.__class__.__name__}: {e}")
            put_event("log", msg=f"[WEB] ERRORE: {e.__class__.__name__}: {e}")
        finally:
            for target, original in orig_logs.items():
                target.log = original  # type: ignore[attr-defined]
            q.put("__END__")

    threading.Thread(target=worker, daemon=True).start()

    @stream_with_context
    def event_stream():
        """Generatore SSE che consuma la coda e invia eventi al client."""
        while True:
            try:
                item = q.get(timeout=5)
            except queue.Empty:
                payload = {"ts": time.time()}
                yield "event: heartbeat\ndata: " + json.dumps(payload) + "\n\n"
                continue

            if item == "__END__":
                yield ": end\n\n"
                break

            try:
                obj = json.loads(item)
                ev = obj.get("event")
                if ev == "log":
                    payload = {"msg": obj.get("msg", "")}
                    yield "event: log\ndata: " + json.dumps(payload) + "\n\n"
                elif ev == "status":
                    payload = {
                        "phase": obj.get("phase", ""),
                        "pct": obj.get("pct", 0),
                        "current": obj.get("current", 0),
                        "total": obj.get("total", 0),
                        "item": obj.get("item", ""),
                    }
                    yield "event: status\ndata: " + json.dumps(payload) + "\n\n"
                elif ev == "plan":
                    payload = obj.get("data", {})
                    yield "event: plan\ndata: " + json.dumps(payload) + "\n\n"
                else:
                    # fallback generico
                    payload = {"msg": str(item)}
                    yield "event: log\ndata: " + json.dumps(payload) + "\n\n"
            except Exception:
                payload = {"msg": str(item)}
                yield "event: log\ndata: " + json.dumps(payload) + "\n\n"

            time.sleep(0.01)

    return Response(
        event_stream(),
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ============== /PLAN: GENERAZIONE PIANO (FALLBACK NON-SSE) ==============
@app.get("/plan")
@validate_query_params
def plan() -> Response:
    src = request.args.get("src", "").strip()
    dst = request.args.get("dst", "").strip() or src
    mode = request.args.get("mode", "auto").lower()
    lang = request.args.get("lang", "it-IT").strip()

    try:
        abs_rollover = int(request.args.get("abs_rollover", "0") or "0")
    except (ValueError, TypeError):
        abs_rollover = 0

    try:
        plan_obj = organizer.scan_and_build_plan(
            Path(src),
            Path(dst),
            mode,
            lang,
            abs_rollover,
        )
        return jsonify(organizer.asdict(plan_obj))
    except Exception as e:
        return jsonify({"error": f"{e.__class__.__name__}: {e}"}), 500


def _request_value(name: str, default: str = "") -> str:
    """Read a value from JSON, form body, or query string."""
    data = request.get_json(silent=True) if request.is_json else None
    if isinstance(data, dict) and name in data:
        return str(data.get(name) or "").strip()
    if name in request.form:
        return str(request.form.get(name) or "").strip()
    return str(request.args.get(name, default) or "").strip()


@app.post("/quick_clean")
def quick_clean() -> Response:
    """One-click safe flow: build plan, move selected media, clean residue folders.

    It intentionally uses the same accurate planner as the review workflow. The
    speed-up is UX-level: no manual review step. Conflict policy is always
    'rename' to avoid data loss.
    """
    load_env_file(override=True)
    src = _request_value("src")
    dst = _request_value("dst") or src
    mode = (_request_value("mode", "auto") or "auto").lower()
    lang = _request_value("lang", "it-IT") or "it-IT"

    if not src:
        return jsonify({"error": "src è obbligatorio"}), 400
    if mode not in ("auto", "movies", "tv"):
        mode = "auto"
    if lang not in ("it-IT", "en-US", "es-ES", "fr-FR", "de-DE"):
        lang = "it-IT"

    try:
        src_path = validate_path(src)
        dst_path = validate_path(dst)
    except ValueError as e:
        return jsonify({"error": f"Path non valido: {e}"}), 400

    if not src_path.exists() or not src_path.is_dir():
        return jsonify({"error": f"Cartella sorgente non trovata: {src_path}"}), 400

    try:
        abs_rollover = int(_request_value("abs_rollover", "0") or "0")
    except (ValueError, TypeError):
        abs_rollover = 0

    try:
        started = time.strftime("%Y-%m-%dT%H:%M:%S")
        plan_obj = organizer.scan_and_build_plan(src_path, dst_path, mode, lang, abs_rollover)

        # Safe quick mode: never overwrite. Always move and rename on conflict.
        for item in plan_obj.items:
            item.action = "move"
            item.on_conflict = "rename"

        report = organizer.apply_plan_obj(plan_obj)

        # If there were no media moves, still perform safe cleanup on the chosen roots.
        if not plan_obj.items:
            cleanup = organizer.cleanup_media_roots(src_path, dst_path)
            summary = report.setdefault("summary", {})
            summary["removed_empty_dirs"] = summary.get("removed_empty_dirs", 0) + cleanup["removed_empty_dirs"]
            summary["removed_nonvideo_dirs"] = summary.get("removed_nonvideo_dirs", 0) + cleanup["removed_nonvideo_dirs"]

        report["quick"] = True
        report["plan_items"] = len(plan_obj.items)
        report["source_root"] = str(src_path)
        report["root_destination"] = str(dst_path)

        try:
            reports_dir = Path("reports")
            reports_dir.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            saved = {
                "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "started_at": started,
                "quick": True,
                "source_root": str(src_path),
                "root_destination": str(dst_path),
                "mode": mode,
                "summary": report.get("summary", {}),
                "results": report.get("results", []),
                "items": [organizer.asdict(item) for item in plan_obj.items],
            }
            report_path = reports_dir / f"quick_clean_report_{stamp}.json"
            report_path.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
            (reports_dir / "last_quick_clean_report.json").write_text(
                json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            report["saved_report"] = str(report_path.resolve())
        except Exception as e:
            report["save_warning"] = f"Report non salvato: {e.__class__.__name__}"

        return jsonify(report)
    except Exception as e:
        return jsonify({"error": f"{e.__class__.__name__}: {e}"}), 500


# ============== /APPLY: APPLICA PIANO (POST JSON) ==============
@app.post("/apply")
def apply() -> Response:
    try:
        data = request.get_json(force=True, silent=False)
    except Exception as e:
        return jsonify({"error": f"Body non JSON: {e}"}), 400

    if not data or "items" not in data:
        return jsonify({"error": "JSON piano non valido"}), 400

    # Validazione path nel body
    root_dst = data.get("root_destination", "")
    if root_dst:
        try:
            validate_path(root_dst)
        except ValueError as e:
            return jsonify({"error": f"Root destination non valido: {str(e)}"}), 400

    try:
        items = []
        for it in data["items"]:
            di = it.get("dest", {}) or {}
            items.append(
                organizer.PlanItem(
                    id=str(it.get("id")),
                    src_path=it["src_path"],
                    media_type=it["media_type"],
                    series_title=it.get("series_title"),
                    season=it.get("season"),
                    episode=it.get("episode"),
                    episode_title=it.get("episode_title"),
                    dest=organizer.DestInfo(
                        series_dir=di.get("series_dir"),
                        season_dir=di.get("season_dir"),
                        filename=di["filename"],
                        full_path=di.get("full_path", ""),
                    ),
                    action=it.get("action", "move"),
                    on_conflict=it.get("on_conflict", "rename"),
                    quality=it.get("quality", 0),
                    notes=it.get("notes"),
                    confidence=it.get("confidence"),
                    title_source=it.get("title_source"),
                    year=it.get("year"),
                    match_status=it.get("match_status"),
                    match_score=it.get("match_score"),
                    suggestions=it.get("suggestions") or [],
                )
            )

        plan_obj = organizer.Plan(
            version=data.get("version", 1),
            created_at=data.get("created_at", ""),
            root_destination=data["root_destination"],
            items=items,
            source_root=data.get("source_root"),
        )

        report = organizer.apply_plan_obj(plan_obj)
        try:
            reports_dir = Path("reports")
            reports_dir.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S")
            saved = {
                "applied_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "source_root": data.get("source_root"),
                "root_destination": data.get("root_destination"),
                "summary": report.get("summary", {}),
                "results": report.get("results", []),
                "items": data.get("items", []),
            }
            report_path = reports_dir / f"apply_report_{stamp}.json"
            report_path.write_text(
                json.dumps(saved, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (reports_dir / "last_apply_report.json").write_text(
                json.dumps(saved, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            report["saved_report"] = str(report_path.resolve())
        except Exception as e:
            report["save_warning"] = f"Report non salvato: {e.__class__.__name__}"
        return jsonify(report)
    except KeyError as ke:
        return jsonify({"error": f"Campo mancante: {ke}"}), 400
    except Exception as e:
        return jsonify({"error": f"{e.__class__.__name__}: {e}"}), 500


# -----------------
# Avvio dell'app
# -----------------
if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "5000")),
        debug=False,
        threaded=True,
    )
