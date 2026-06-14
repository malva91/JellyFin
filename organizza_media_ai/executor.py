from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, Iterable

from .utils import filename_show_guess, log, parse_se_from_name, sanitize, SUB_EXTS
from .planner import _ensure_dirs, _resolve_conflict
from .model import Plan


# File non-video che di solito restano come residui dopo lo spostamento del video.
# La pulizia li elimina solo dentro cartelle che NON contengono video nel sottoalbero.
SAFE_NONVIDEO_CLEANUP_EXTS = {
    ".nfo", ".xml", ".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
    ".txt", ".url", ".db", ".ini",
}
SAFE_NONVIDEO_CLEANUP_NAMES = {"thumbs.db", ".ds_store", "desktop.ini"}


def _is_safe_nonvideo_residue(path: Path) -> bool:
    name = path.name.lower()
    return name in SAFE_NONVIDEO_CLEANUP_NAMES or path.suffix.lower() in SAFE_NONVIDEO_CLEANUP_EXTS


def _collect_tree_state(root: Path) -> tuple[set[Path], dict[Path, list[Path]]]:
    """Return directories that contain video somewhere and files by directory.

    This is intentionally one filesystem pass. The previous implementation called
    rglob() for every directory and became slow on large libraries.
    """
    from .utils import VIDEO_EXTS

    dirs_with_video: set[Path] = set()
    files_by_dir: dict[Path, list[Path]] = {}
    for path in root.rglob("*"):
        try:
            if path.is_dir():
                files_by_dir.setdefault(path, [])
                continue
            if not path.is_file():
                continue
        except OSError:
            continue

        parent = path.parent
        files_by_dir.setdefault(parent, []).append(path)
        if path.suffix.lower() in VIDEO_EXTS:
            cur = parent
            while True:
                dirs_with_video.add(cur)
                if cur == root:
                    break
                cur = cur.parent
    return dirs_with_video, files_by_dir


def _remove_nonvideo_dirs_under(root: Path) -> int:
    """Remove directories that contain no videos and only safe residue files.

    Safe mode: arbitrary documents are never deleted. A no-video directory is
    removed only if every file inside is a known media residue such as subtitles,
    posters, NFO/XML, Thumbs.db, etc.
    """
    root = root.resolve()
    if not root.exists() or not root.is_dir():
        return 0

    removed = 0
    try:
        dirs = [p for p in root.rglob("*") if p.is_dir()]
        dirs_with_video, files_by_dir = _collect_tree_state(root)
    except Exception:
        return 0

    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        if path in dirs_with_video:
            continue

        try:
            files = [p for p in path.rglob("*") if p.is_file()]
        except Exception:
            files = files_by_dir.get(path, [])

        unsafe = [p for p in files if not _is_safe_nonvideo_residue(p)]
        if unsafe:
            log(
                f"[CLEANUP] Cartella senza video lasciata intatta (file non riconosciuti): {path}",
                "WARN",
            )
            continue

        try:
            for file_path in files:
                try:
                    file_path.unlink()
                    log(f"[CLEANUP] Residuo non-video eliminato: {file_path}")
                except FileNotFoundError:
                    pass
            for subdir in sorted(
                [p for p in path.rglob("*") if p.is_dir()],
                key=lambda p: len(p.parts),
                reverse=True,
            ):
                try:
                    subdir.rmdir()
                except OSError:
                    pass
            path.rmdir()
            removed += 1
            log(f"[CLEANUP] Cartella senza video rimossa: {path}")
        except OSError:
            pass
        except Exception as e:
            log(f"[CLEANUP] Impossibile rimuovere cartella senza video {path}: {e}", "WARN")
    return removed


def cleanup_media_roots(*roots: Path) -> Dict[str, int]:
    """Public safe cleanup used by normal apply and by quick cleanup.

    Removes empty dirs and no-video dirs with only safe residue files. The root
    folders themselves are never removed.
    """
    removed_nonvideo_dirs = 0
    removed_empty_dirs = 0
    seen: set[str] = set()
    for raw_root in roots:
        if not raw_root:
            continue
        root = Path(raw_root).resolve()
        key = str(root).lower()
        if key in seen or not root.exists() or not root.is_dir():
            continue
        seen.add(key)
        removed_nonvideo_dirs += _remove_nonvideo_dirs_under(root)
        removed_empty_dirs += _remove_empty_dirs_under(root)
    return {
        "removed_empty_dirs": removed_empty_dirs,
        "removed_nonvideo_dirs": removed_nonvideo_dirs,
    }


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _clean_path_segment(value: str, field_name: str) -> str:
    raw = str(value or "").strip()
    if not raw or raw in {".", ".."}:
        raise ValueError(f"{field_name} non valido")
    if "/" in raw or "\\" in raw or Path(raw).is_absolute():
        raise ValueError(f"{field_name} deve essere un singolo nome, non un percorso")

    cleaned = sanitize(raw)
    if not cleaned or cleaned in {".", ".."}:
        raise ValueError(f"{field_name} non valido")
    return cleaned


def _copy_or_move(src: Path, dst: Path, action: str, overwrite: bool) -> None:
    """Copia o sposta un file con protezione da perdita dati.
    
    ⚠️ CRITICO: Con overwrite=True, CANCELLA il file di destinazione!
    Usa con estrema cautela.
    """
    if overwrite and dst.exists():
        if dst.is_dir():
            raise IsADirectoryError(f"Destinazione è una cartella: {dst}")
        log(f"[APPLY] ⚠️  OVERWRITE: elimino file esistente: {dst}")
        dst.unlink()

    if action == "copy":
        shutil.copy2(src, dst)
    else:
        shutil.move(src, dst)


def _subtitle_matches_video(video: Path, subtitle: Path) -> bool:
    video_stem = video.stem.lower()
    sub_stem = subtitle.stem.lower()
    if sub_stem.startswith(video_stem) or video_stem.startswith(sub_stem):
        return True

    video_se = parse_se_from_name(video.name)
    sub_se = parse_se_from_name(subtitle.name)
    if video_se != (None, None) and video_se == sub_se:
        return filename_show_guess(video.name).lower() == filename_show_guess(
            subtitle.name
        ).lower()

    return False


def _remove_empty_dirs_under(root: Path) -> int:
    """Remove only truly empty directories below root; root itself is preserved."""
    root = root.resolve()
    if not root.exists() or not root.is_dir():
        return 0

    removed = 0
    try:
        dirs = [p for p in root.rglob("*") if p.is_dir()]
    except Exception:
        return 0

    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        try:
            path.rmdir()
            removed += 1
            log(f"[CLEANUP] Cartella vuota rimossa: {path}")
        except OSError:
            pass
        except Exception as e:
            log(f"[CLEANUP] Impossibile rimuovere {path}: {e}", "WARN")
    return removed


def apply_plan_obj(plan: Plan) -> Dict[str, object]:
    moved = skipped = errors = 0
    removed_empty_dirs = 0
    removed_nonvideo_dirs = 0
    results = []
    root_destination = Path(plan.root_destination)
    move_sources: list[Path] = []
    
    # ============ SAFETY CHECKS ============
    # Previeni overwrite accidentali: se più del 50% dei file ha on_conflict="overwrite", chiedi conferma
    overwrite_count = sum(1 for it in plan.items if it.on_conflict == "overwrite")
    total_items = len(plan.items)
    overwrite_ratio = overwrite_count / total_items if total_items > 0 else 0
    
    if overwrite_ratio > 0.5:
        log(f"[APPLY] ⚠️  AVVISO: {overwrite_count}/{total_items} file con on_conflict='overwrite'")
        log(f"[APPLY] ⚠️  Questo potrebbe cancellare file esistenti!")
        log(f"[APPLY] ⚠️  Consiglio: cambia in 'rename' per evitare perdita di dati")
    
    for it in plan.items:
        try:
            src = Path(it.src_path)
            if it.action == "move":
                move_sources.append(src)

            # Ricostruisce SEMPRE il percorso a partire dai campi modificabili
            recomputed = root_destination

            if it.media_type == "tv":
                # TV: usa series_dir + season_dir + filename
                if it.dest.series_dir:
                    recomputed = recomputed / _clean_path_segment(
                        it.dest.series_dir, "series_dir"
                    )
                if it.dest.season_dir:
                    recomputed = recomputed / _clean_path_segment(
                        it.dest.season_dir, "season_dir"
                    )
            else:
                # MOVIE: preferisce la struttura del piano.
                # series_dir = collezione o cartella film; season_dir = cartella film dentro collezione.
                if it.dest.series_dir:
                    recomputed = recomputed / _clean_path_segment(
                        it.dest.series_dir, "cartella film/collezione"
                    )
                if it.dest.season_dir:
                    recomputed = recomputed / _clean_path_segment(
                        it.dest.season_dir, "cartella film"
                    )
                if not it.dest.series_dir:
                    base_title = it.series_title or "Movie"
                    folder = f"{base_title} ({it.year})" if it.year else base_title
                    recomputed = recomputed / _clean_path_segment(
                        sanitize(folder), "cartella film"
                    )

            if it.action not in {"move", "copy"}:
                raise ValueError(f"Azione non valida: {it.action}")
            if it.on_conflict not in {"skip", "overwrite", "rename"}:
                raise ValueError(f"Politica conflitto non valida: {it.on_conflict}")

            filename = _clean_path_segment(it.dest.filename, "filename")
            dst = recomputed / filename

            if not src.is_file():
                raise FileNotFoundError(str(src))
            if not _is_relative_to(dst, root_destination):
                raise ValueError("Destinazione fuori dalla root configurata")
            if src.resolve() == dst.resolve():
                skipped += 1
                results.append({"id": it.id, "status": "skipped-same-path", "to": str(dst)})
                continue

            _ensure_dirs(dst)
            final_dst = _resolve_conflict(dst, it.on_conflict)
            if final_dst is None:
                skipped += 1
                results.append({"id": it.id, "status": "skipped-conflict"})
                continue

            # Trova i sottotitoli prima dello spostamento del video.
            subtitles = []
            try:
                for sub in src.parent.iterdir():
                    if not sub.is_file():
                        continue
                    if sub.suffix.lower() not in SUB_EXTS:
                        continue
                    if _subtitle_matches_video(src, sub):
                        subtitles.append(sub)
            except Exception as e_sub:
                log(f"[APPLY] Errore nella lettura sottotitoli per {src}: {e_sub}")

            # Sposta/copia il file video principale
            _copy_or_move(src, final_dst, it.action, it.on_conflict == "overwrite")

            # --- SPOSTA/COPIA I SOTTOTITOLI CORRELATI ---
            try:
                for sub in subtitles:
                    if not sub.exists():
                        continue

                    # Destinazione per il sottotitolo (stesso nome, nuova cartella)
                    sub_dst0 = final_dst.parent / sub.name
                    sub_dst = _resolve_conflict(sub_dst0, it.on_conflict)
                    if sub_dst is None:
                        continue

                    _copy_or_move(sub, sub_dst, it.action, it.on_conflict == "overwrite")

                    log(f"[APPLY] Sottotitolo spostato: {sub} -> {sub_dst}")

            except Exception as e_sub:
                log(f"[APPLY] Errore nello spostamento sottotitoli per {src}: {e_sub}")

            moved += 1
            results.append({"id": it.id, "status": "moved", "to": str(final_dst)})

        except Exception as e:
            errors += 1
            results.append({"id": it.id, "status": "error", "error": str(e)})

    if move_sources:
        source_root = Path(plan.source_root) if plan.source_root else None
        cleanup = cleanup_media_roots(source_root, root_destination)
        removed_empty_dirs += cleanup["removed_empty_dirs"]
        removed_nonvideo_dirs += cleanup["removed_nonvideo_dirs"]

    return {
        "summary": {
            "moved": moved,
            "skipped": skipped,
            "errors": errors,
            "total": len(plan.items),
            "removed_empty_dirs": removed_empty_dirs,
            "removed_nonvideo_dirs": removed_nonvideo_dirs,
        },
        "results": results,
    }
