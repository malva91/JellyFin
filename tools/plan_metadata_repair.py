from __future__ import annotations

import argparse
import csv
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def strip_accents(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in value if not unicodedata.combining(ch))


def norm(value: str) -> str:
    import re

    value = strip_accents(value).lower()
    value = re.sub(r"\b(?:19|20)\d{2}\b", " ", value)
    value = value.replace("&", " e ")
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def read_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, rows: list[dict]) -> None:
    fields = sorted({key for row in rows for key in row.keys()})
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def direct_child_of_root(relative_path: str) -> bool:
    return relative_path not in {"", "."} and len(Path(relative_path).parts) == 1


def count_conflicts(source: Path, target: Path) -> int:
    conflicts = 0
    try:
        for item in source.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(source)
            if (target / rel).exists():
                conflicts += 1
    except OSError:
        pass
    return conflicts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folders_csv")
    parser.add_argument("--out", default="reports")
    args = parser.parse_args()

    folders = read_csv(Path(args.folders_csv))
    by_key: dict[str, list[dict]] = {}
    for row in folders:
        key = norm(Path(row["relative_path"]).name)
        if key:
            by_key.setdefault(key, []).append(row)

    candidates = []
    manual = []
    empties = []

    for row in folders:
        path = Path(row["path"])
        rel = row["relative_path"]
        recursive_videos = int(row.get("recursive_videos") or 0)
        direct_files = int(row.get("direct_files") or 0)
        subdirs = int(row.get("subdirs") or 0)
        is_empty = str(row.get("empty")).lower() == "true"

        if rel in {"", "."}:
            continue
        if is_empty:
            empties.append(
                {
                    "action": "delete_empty_folder",
                    "source": str(path),
                    "reason": "Cartella realmente vuota.",
                }
            )
            continue
        if recursive_videos > 0:
            continue

        key = norm(path.name)
        possible_targets = [
            x
            for x in by_key.get(key, [])
            if int(x.get("recursive_videos") or 0) > 0 and Path(x["path"]) != path
        ]

        if len(possible_targets) == 1 and direct_child_of_root(rel):
            target = Path(possible_targets[0]["path"])
            candidates.append(
                {
                    "action": "merge_metadata_then_review_delete_source",
                    "source": str(path),
                    "target": str(target),
                    "source_direct_files": direct_files,
                    "source_subdirs": subdirs,
                    "target_recursive_videos": possible_targets[0]["recursive_videos"],
                    "conflicting_files": count_conflicts(path, target),
                    "reason": "Vecchia cartella senza video; cartella omonima con video trovata altrove.",
                }
            )
        elif possible_targets:
            manual.append(
                {
                    "action": "manual_review_multiple_targets",
                    "source": str(path),
                    "targets": " | ".join(x["path"] for x in possible_targets),
                    "reason": "Trovate piu' destinazioni possibili.",
                }
            )
        elif direct_files or subdirs:
            manual.append(
                {
                    "action": "manual_review_orphan_metadata",
                    "source": str(path),
                    "targets": "",
                    "reason": "Cartella senza video e senza destinazione omonima chiara.",
                }
            )

    stamp = time.strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = out_dir / f"metadata_repair_candidates_{stamp}.csv"
    manual_path = out_dir / f"metadata_repair_manual_{stamp}.csv"
    empty_path = out_dir / f"metadata_repair_empty_{stamp}.csv"
    write_csv(candidate_path, candidates)
    write_csv(manual_path, manual)
    write_csv(empty_path, empties)

    print(f"Candidates: {len(candidates)} -> {candidate_path.resolve()}")
    print(f"Manual: {len(manual)} -> {manual_path.resolve()}")
    print(f"Empty: {len(empties)} -> {empty_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
