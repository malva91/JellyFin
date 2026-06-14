from __future__ import annotations

import json
import argparse
from pathlib import Path
from dataclasses import asdict
from typing import List     # <--- AGGIUNTO

from .planner import scan_and_build_plan
from .executor import apply_plan_obj
from .model import Plan, PlanItem, DestInfo   # <--- AGGIUNTI

# --------------- CLI for compatibility ---------------
def parse_args():
    ap = argparse.ArgumentParser(
        description="Organizza file per Jellyfin: modalità piano + applicazione."
    )
    ap.add_argument("--src", help="Cartella sorgente")
    ap.add_argument("--dst", help="Cartella destinazione")
    ap.add_argument("--mode", choices=["auto", "movies", "tv"], default="auto")
    ap.add_argument("--lang", default="it-IT")
    ap.add_argument("--abs-rollover", type=int, default=0)
    ap.add_argument("--plan-json-out", help="Genera piano in JSON e salva qui")
    ap.add_argument("--apply-json", help="Applica un piano JSON esistente")
    return ap.parse_args()


def main():
    args = parse_args()
    if args.apply_json:
        data = json.loads(Path(args.apply_json).read_text(encoding="utf-8"))
        items: List[PlanItem] = []
        for it in data["items"]:
            di = it["dest"]
            items.append(
                PlanItem(
                    id=str(it["id"]),
                    src_path=it["src_path"],
                    media_type=it["media_type"],
                    series_title=it.get("series_title"),
                    season=it.get("season"),
                    episode=it.get("episode"),
                    episode_title=it.get("episode_title"),
                    dest=DestInfo(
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
        plan = Plan(
            version=data.get("version", 1),
            created_at=data.get("created_at", ""),
            root_destination=data["root_destination"],
            items=items,
            source_root=data.get("source_root"),
        )
        report = apply_plan_obj(plan)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    if not (args.src and args.dst and args.plan_json_out):
        print(
            "Usa --src --dst --plan-json-out per generare un piano, oppure --apply-json per applicare.",
            flush=True,
        )
        return

    plan = scan_and_build_plan(
        Path(args.src), Path(args.dst), args.mode, args.lang, args.abs_rollover
    )
    Path(args.plan_json_out).write_text(
        json.dumps(asdict(plan), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Piano scritto in {args.plan_json_out}")


if __name__ == "__main__":
    main()
