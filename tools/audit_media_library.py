from __future__ import annotations

import argparse
import csv
import json
import re
import time
import unicodedata
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from organizza_media_ai.utils import VIDEO_EXTS


RELEASE_WORDS = {
    "1080p",
    "2160p",
    "720p",
    "4k",
    "uhd",
    "bluray",
    "brrip",
    "webrip",
    "webdl",
    "web",
    "hdrip",
    "dvdrip",
    "x264",
    "x265",
    "h264",
    "h265",
    "hevc",
    "ita",
    "eng",
    "multi",
    "sub",
    "subs",
    "aac",
    "ac3",
    "dts",
    "ddp",
}


def strip_accents(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def norm_title(value: str) -> str:
    value = strip_accents(value).lower()
    value = re.sub(r"\b(?:19|20)\d{2}\b", " ", value)
    value = value.replace("&", " e ")
    value = re.sub(r"['`]", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    tokens = [t for t in value.split() if t not in RELEASE_WORDS]
    return " ".join(tokens).strip()


def is_video(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_EXTS


def file_size_gb(path: Path) -> float:
    try:
        return round(path.stat().st_size / (1024**3), 3)
    except OSError:
        return 0.0


def ts(path: Path) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(path.stat().st_mtime))
    except OSError:
        return ""


def rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def audit(root: Path, out_dir: Path) -> dict:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    folders = []
    videos = []
    suspicious = []

    all_dirs = [p for p in root.rglob("*") if p.is_dir()]
    all_dirs.insert(0, root)
    all_files = [p for p in root.rglob("*") if p.is_file()]
    all_videos = [p for p in all_files if is_video(p)]

    direct_video_count = defaultdict(int)
    recursive_video_count = defaultdict(int)
    direct_file_count = defaultdict(int)
    subdir_count = defaultdict(int)

    for f in all_files:
        direct_file_count[f.parent] += 1
        if is_video(f):
            direct_video_count[f.parent] += 1
            for parent in [f.parent, *f.parent.parents]:
                recursive_video_count[parent] += 1
                if parent == root:
                    break

    for d in all_dirs:
        try:
            children = list(d.iterdir())
        except OSError:
            children = []
        subdir_count[d] = sum(1 for x in children if x.is_dir())
        row = {
            "path": str(d),
            "relative_path": rel(d, root),
            "depth": len(Path(rel(d, root)).parts) if d != root else 0,
            "direct_videos": direct_video_count[d],
            "recursive_videos": recursive_video_count[d],
            "direct_files": direct_file_count[d],
            "subdirs": subdir_count[d],
            "empty": len(children) == 0,
            "modified": ts(d),
        }
        folders.append(row)

        if d != root and row["empty"]:
            suspicious.append(
                {
                    "type": "empty_folder",
                    "severity": "safe",
                    "path": str(d),
                    "details": "Cartella vuota: eliminabile in sicurezza.",
                }
            )
        elif d != root and row["recursive_videos"] == 0:
            suspicious.append(
                {
                    "type": "folder_without_video",
                    "severity": "review",
                    "path": str(d),
                    "details": "Contiene file/cartelle ma nessun video. Controllare prima di eliminare.",
                }
            )
        elif d != root and row["direct_videos"] > 1 and row["subdirs"] == 0:
            suspicious.append(
                {
                    "type": "multiple_videos_single_folder",
                    "severity": "review",
                    "path": str(d),
                    "details": f"{row['direct_videos']} video nella stessa cartella.",
                }
            )

    for v in all_videos:
        videos.append(
            {
                "path": str(v),
                "relative_path": rel(v, root),
                "parent": str(v.parent),
                "filename": v.name,
                "size_gb": file_size_gb(v),
                "modified": ts(v),
            }
        )
        if v.parent == root:
            suspicious.append(
                {
                    "type": "root_video",
                    "severity": "review",
                    "path": str(v),
                    "details": "Video direttamente nella root Film.",
                }
            )

    groups = defaultdict(list)
    for d in all_dirs:
        if d == root:
            continue
        key = norm_title(d.name)
        if key:
            groups[key].append(d)
    for key, dirs in groups.items():
        if len(dirs) < 2:
            continue
        suspicious.append(
            {
                "type": "duplicate_like_folders",
                "severity": "review",
                "path": " | ".join(str(x) for x in dirs),
                "details": f"Cartelle simili: {key}",
            }
        )

    summary = {
        "root": str(root),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "folders": len(folders),
        "videos": len(videos),
        "empty_folders": sum(1 for x in suspicious if x["type"] == "empty_folder"),
        "folders_without_video": sum(
            1 for x in suspicious if x["type"] == "folder_without_video"
        ),
        "multiple_video_folders": sum(
            1 for x in suspicious if x["type"] == "multiple_videos_single_folder"
        ),
        "root_videos": sum(1 for x in suspicious if x["type"] == "root_video"),
        "duplicate_like_groups": sum(
            1 for x in suspicious if x["type"] == "duplicate_like_folders"
        ),
    }

    base = out_dir / f"film_audit_{stamp}"
    paths = {
        "summary": base.with_name(base.name + "_summary.json"),
        "folders": base.with_name(base.name + "_folders.csv"),
        "videos": base.with_name(base.name + "_videos.csv"),
        "suspicious": base.with_name(base.name + "_suspicious.csv"),
    }

    paths["summary"].write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csv(paths["folders"], folders)
    write_csv(paths["videos"], videos)
    write_csv(paths["suspicious"], suspicious)

    summary["files"] = {k: str(v.resolve()) for k, v in paths.items()}
    return summary


def write_csv(path: Path, rows: list[dict]) -> None:
    fieldnames = sorted({key for row in rows for key in row.keys()})
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", default=r"E:\Torrent\Film")
    parser.add_argument("--out", default="reports")
    args = parser.parse_args()

    root = Path(args.root)
    if not root.exists() or not root.is_dir():
        raise SystemExit(f"Cartella non trovata: {root}")
    summary = audit(root.resolve(), Path(args.out))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
