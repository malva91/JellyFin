from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, List, Dict, Any

@dataclass
class DestInfo:
    series_dir: Optional[str]
    season_dir: Optional[str]
    filename: str
    full_path: str


@dataclass
class PlanItem:
    id: str
    src_path: str
    media_type: str  # "tv" | "movie"
    series_title: Optional[str]
    season: Optional[int]
    episode: Optional[int]
    episode_title: Optional[str]
    dest: DestInfo
    action: str  # "move" | "copy"
    on_conflict: str  # "skip" | "overwrite" | "rename"
    quality: int
    notes: Optional[str] = None
    confidence: Optional[float] = None
    title_source: Optional[str] = None
    year: Optional[int] = None
    match_status: Optional[str] = None
    match_score: Optional[float] = None
    suggestions: Optional[List[Dict[str, Any]]] = None


@dataclass
class Plan:
    version: int
    created_at: str
    root_destination: str
    items: List[PlanItem]
    source_root: Optional[str] = None
