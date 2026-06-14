from __future__ import annotations

from dataclasses import asdict

from .utils import (
    log,
    sanitize,
    is_video,
    safe_mkdir,
    VIDEO_EXTS,
    SUB_EXTS,
    NFO_EXTS,
    IGNORED_DIRS,
)
from .model import DestInfo, PlanItem, Plan
from .tmdb_client import (
    tmdb_episode_title,
    tmdb_ping,
    tmdb_search,
    tmdb_resolve_with_ids,
    tmdb_resolve_detailed,
)
from .ai_client import AINormalizer
from .media_meta import ffprobe_available, ffprobe_meta, read_sidecar
from .planner import scan_and_build_plan
from .executor import apply_plan_obj, cleanup_media_roots
from .cli import main

__all__ = [
    "log",
    "sanitize",
    "is_video",
    "safe_mkdir",
    "VIDEO_EXTS",
    "SUB_EXTS",
    "NFO_EXTS",
    "IGNORED_DIRS",
    "DestInfo",
    "PlanItem",
    "Plan",
    "tmdb_ping",
    "tmdb_search",
    "tmdb_resolve_with_ids",
    "tmdb_resolve_detailed",
    "tmdb_episode_title",
    "AINormalizer",
    "ffprobe_available",
    "ffprobe_meta",
    "read_sidecar",
    "scan_and_build_plan",
    "apply_plan_obj",
    "cleanup_media_roots",
    "asdict",
    "main",
]

if __name__ == "__main__":
    main()
