"""Stage 4 - choose up to N key panels (scene changes, action, faces) for Claude to look at,
plus a numbered contact sheet of every panel and a compact script brief."""
from __future__ import annotations

import argparse
import math

import cv2
import numpy as np

from .util import Project


def score_panels(prj: Project, panels: list[dict], dialogue: dict) -> list[float]:
    try:
        face = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        face = None if face.empty() else face
    except Exception:
        face = None
    scores, prev_hist = [], None
    for pn in panels:
        img = cv2.imread(str(prj.dir / pn["file"]))
        small = cv2.resize(img, (160, max(1, int(160 * img.shape[0] / img.shape[1]))))
        hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        change = 1.0 if prev_hist is None else cv2.compareHist(prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA)
        prev_hist = hist
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, 80, 160).mean() / 255
        contrast = gray.std() / 128
        faces = len(face.detectMultiScale(gray, 1.1, 4)) if face is not None else 0
        size = min(1.0, (pn["w"] * pn["h"]) / (800 * 1000))
        text = 0.3 if str(pn["id"]) in dialogue else 0
        scores.append(1.6 * change + 1.2 * edges + 0.6 * contrast + 0.5 * min(faces, 2) + 0.4 * size + text)
    return scores


def contact_sheet(prj: Project, panels: list[dict], name: str, cols: int = 8, cell: int = 220) -> None:
    rows = math.ceil(len(panels) / cols)
    sheet = np.full((rows * (cell + 24), cols * cell, 3), 20, np.uint8)
    for i, pn in enumerate(panels):
        img = cv2.imread(str(prj.dir / pn["file"]))
        h, w = img.shape[:2]
        s = min(cell / w, cell / h)
        img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
        r, c = divmod(i, cols)
        y, x = r * (cell + 24) + 24, c * cell
        sheet[y:y + img.shape[0], x:x + img.shape[1]] = img
        cv2.putText(sheet, str(pn["id"]), (x + 4, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 220, 255), 2)
    cv2.imwrite(str(prj.p(name)), sheet, [cv2.IMWRITE_JPEG_QUALITY, 80])


def main(slug: str) -> None:
    prj = Project(slug)
    panels = prj.read_json("panels.json")
    dialogue = prj.read_json("dialogue.json") if prj.p("dialogue.json").exists() else {}
    n = int(prj.cfg["max_keyframes_to_claude"])
    scores = score_panels(prj, panels, dialogue)
    # pick best panel in each of n equal buckets, so picks cover the whole story
    buckets = np.array_split(np.arange(len(panels)), min(n, len(panels)))
    picks = [int(b[np.argmax([scores[i] for i in b])]) for b in buckets if len(b)]
    kdir = prj.dir / "keyframes"
    kdir.mkdir(exist_ok=True)
    for i in picks:
        img = cv2.imread(str(prj.dir / panels[i]["file"]))
        h, w = img.shape[:2]
        s = min(1.0, 640 / max(h, w))
        cv2.imwrite(str(kdir / f"{panels[i]['id']:04d}.jpg"),
                    cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_AREA),
                    [cv2.IMWRITE_JPEG_QUALITY, 82])
    # contact sheets of all panels, ~64 per sheet
    for k in range(0, len(panels), 64):
        contact_sheet(prj, panels[k:k + 64], f"contact/sheet_{k // 64 + 1:02d}.jpg")
    # brief for script writing: one line per panel
    lines = [f"# {prj.meta.get('series', slug)} - {len(panels)} panels. * = keyframe image provided"]
    keyset = {panels[i]["id"] for i in picks}
    for pn in panels:
        mark = "*" if pn["id"] in keyset else " "
        lines.append(f"{mark}{pn['id']:04d} [{pn['chapter']}] {dialogue.get(str(pn['id']), '')}")
    prj.p("brief.txt").write_text("\n".join(lines), "utf-8")
    prj.write_json("keyframes.json", sorted(keyset))
    prj.log.info(f"keyframes: {len(keyset)} picked, brief.txt written")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
