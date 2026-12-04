"""10-second self-test render with 3 generated placeholder panels (no downloads of comic images).
  python -m recap.selftest [--format short|long] [--engine kokoro|chatterbox|edge]"""
from __future__ import annotations

import argparse
import shutil

import cv2
import numpy as np
import yaml

from .util import ROOT, Project


def make_panel(i: int, w: int, h: int) -> np.ndarray:
    rng = np.random.default_rng(i)
    img = np.zeros((h, w, 3), np.uint8)
    top, bot = rng.integers(40, 200, 3), rng.integers(0, 90, 3)
    for y in range(h):
        img[y] = (top * (1 - y / h) + bot * (y / h)).astype(np.uint8)
    for _ in range(14):
        c = tuple(int(v) for v in rng.integers(60, 255, 3))
        cv2.circle(img, (int(rng.integers(0, w)), int(rng.integers(0, h))), int(rng.integers(20, w // 4)), c, -1)
    cv2.rectangle(img, (0, 0), (w - 1, h - 1), (0, 0, 0), 8)
    cv2.putText(img, f"PANEL {i}", (w // 8, h // 2), cv2.FONT_HERSHEY_DUPLEX, w / 300, (255, 255, 255), 6)
    return img


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", default="short", choices=["short", "long"])
    ap.add_argument("--engine", default="kokoro")
    a = ap.parse_args()
    slug = f"selftest_{a.format}"
    d = ROOT / "projects" / slug
    shutil.rmtree(d, ignore_errors=True)
    (d / "panels").mkdir(parents=True)
    sizes = [(800, 1000), (800, 2600), (800, 600)]
    index = []
    for i, (w, h) in enumerate(sizes, 1):
        cv2.imwrite(str(d / "panels" / f"{i:04d}.png"), make_panel(i, w, h))
        index.append({"id": i, "file": f"panels/{i:04d}.png", "chapter": "ch001", "w": w, "h": h})
    (d / "panels.json").write_text(__import__("json").dumps(index), "utf-8")
    meta = {"series": "Self Test", "episodes": "Ep 1", "source_name": "Placeholder", "channel": "@MyChannel",
            "format": a.format, "chapters": [], "config": {"voice_engine": a.engine, "workers": 1}}
    (d / "project.yaml").write_text(yaml.safe_dump(meta), "utf-8")
    script = {"title": "Self test", "hook_title": "HE WOKE UP INSIDE THE GAME",
              "titles": ["Self test A", "Self test B", "Self test C"], "tags": ["test"],
              "chapters": [{"line": 2, "title": "Chapter Two"}],
              "lines": [
                  {"line": "He spent nine years beating a game nobody could finish.", "panel_ids": [1], "sfx": "whoosh"},
                  {"line": "Then the screen flashed, and suddenly he was inside it.", "panel_ids": [2],
                   "emphasis_word": "inside", "emotion": 0.8},
                  {"line": "And he was not a hero. He was a barbarian.", "panel_ids": [3], "emphasis_word": "barbarian"},
              ]}
    (d / "script.json").write_text(__import__("json").dumps(script, indent=1), "utf-8")
    from . import music, qa, render, tts
    for m in (tts, music, render, qa):
        m.main(slug)
    prj = Project(slug)
    print("SELFTEST OK ->", prj.p(prj.cfg["output_dir"], "final.mp4"))


if __name__ == "__main__":
    main()
