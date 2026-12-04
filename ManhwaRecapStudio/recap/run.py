"""Run the pipeline.

  python -m recap.run --project <slug> --phase prepare    # fetch, panels, ocr, keyframes  -> Claude writes script.json
  python -m recap.run --project <slug> --phase render     # tts, music, render, package, qa
  python -m recap.run --project <slug> --from render      # resume from a stage
"""
from __future__ import annotations

import argparse
import importlib
import shutil

from .util import Project

PREPARE = ["fetch", "panels", "ocr", "pick_keyframes"]
RENDER = ["tts", "music", "render", "package", "qa"]
ALL = PREPARE + RENDER
OUTPUTS = {"tts": ["vo.json", "voice.wav"], "music": ["audio.wav"], "render": ["out", "segments"],
           "panels": ["panels.json", "panels"], "ocr": ["dialogue.json"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--phase", choices=["prepare", "render", "all"], default="all")
    ap.add_argument("--from", dest="start", choices=ALL)
    ap.add_argument("--to", dest="end", choices=ALL)
    ap.add_argument("--redo", action="store_true", help="delete outputs of --from stage onwards first")
    a = ap.parse_args()
    stages = {"prepare": PREPARE, "render": RENDER, "all": ALL}[a.phase]
    if a.start:
        stages = ALL[ALL.index(a.start):]
    if a.end:
        stages = stages[:stages.index(a.end) + 1]
    prj = Project(a.project)
    if a.redo:
        for st in stages:
            for o in OUTPUTS.get(st, []):
                p = prj.dir / o
                shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
    if "tts" in stages and not prj.p("script.json").exists():
        raise SystemExit("script.json missing - run the prepare phase and write the script first")
    for st in stages:
        prj.log.info(f"=== {st} ===")
        importlib.import_module(f"recap.{st}").main(a.project)


if __name__ == "__main__":
    main()
