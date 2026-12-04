"""Stage 3 - dialogue extraction with EasyOCR (JaidedAI/EasyOCR on GitHub), GPU when available.
Writes dialogue.json: {"<panel id>": "text in reading order"}."""
from __future__ import annotations

import argparse

import cv2

from .util import Project, has_nvidia


def main(slug: str) -> None:
    prj = Project(slug)
    if prj.p("dialogue.json").exists():
        prj.log.info("ocr: already done, skipping")
        return
    panels = prj.read_json("panels.json")
    try:
        import easyocr
    except ImportError:
        prj.log.warning("ocr: easyocr not installed - writing empty dialogue.json")
        prj.write_json("dialogue.json", {})
        return
    gpu = prj.cfg["gpu"] != "off" and has_nvidia()
    reader = easyocr.Reader(prj.cfg.get("ocr_languages", ["en"]), gpu=gpu, verbose=False)
    out: dict[str, str] = {}
    for i, pn in enumerate(panels, 1):
        img = cv2.imread(str(prj.dir / pn["file"]))
        h, w = img.shape[:2]
        scale = min(1.0, 1100 / max(h, w)) if max(h, w) > 1100 else 1.0
        if scale < 1:
            img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
        res = reader.readtext(img, paragraph=True, min_size=12, text_threshold=0.6)
        res = sorted(res, key=lambda r: (min(p[1] for p in r[0]) // 40, min(p[0] for p in r[0])))
        text = " / ".join(r[1].strip() for r in res if len(r[1].strip()) > 1)
        if text:
            out[str(pn["id"])] = text
        if i % 50 == 0:
            prj.log.info(f"ocr: {i}/{len(panels)}")
    prj.write_json("dialogue.json", out)
    prj.log.info(f"ocr: text found on {len(out)}/{len(panels)} panels")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
