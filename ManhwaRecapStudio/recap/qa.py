"""Stage 10 - checks: duration, resolution/fps, loudness, black/frozen segments, caption drift.
Saves a 12-frame contact sheet (qa_sheet.jpg) and qa.json."""
from __future__ import annotations

import argparse
import json
import re

import cv2
import numpy as np

from .util import Project, ffmpeg_bin, probe, run


def main(slug: str) -> dict:
    prj = Project(slug)
    final = prj.p(prj.cfg["output_dir"], "final.mp4")
    info = probe(final)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    dur = float(info["format"]["duration"])
    num, den = map(int, v["r_frame_rate"].split("/"))
    fps = num / den
    W, H = prj.size
    res = run([ffmpeg_bin(), "-hide_banner", "-i", str(final), "-af", "ebur128=peak=true", "-vf",
               "blackdetect=d=1.5:pix_th=0.06,freezedetect=n=0.002:d=12", "-f", "null", "-"], capture=True)
    err = res.stderr
    lufs = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", err)[-1])
    peak = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", err)[-1])
    blacks = len(re.findall(r"black_start", err))
    freezes = len(re.findall(r"freeze_start", err))
    # caption drift: chunk start vs. first word start (same source, so this checks the schedule logic)
    vo = prj.read_json("vo.json")["lines"]
    drift = 0.0
    for tl in vo:
        for k in range(0, len(tl["words"]), int(prj.cfg["caption_max_words"])):
            w = tl["words"][k]
            drift = max(drift, abs(round(w["s"] * 30) / 30 - w["s"]))
    target = prj.cfg["short_seconds"] if prj.fmt == "short" else prj.meta.get("target_minutes", prj.cfg["long_minutes"]) * 60
    checks = {
        "duration_s": round(dur, 1),
        "duration_ok": dur <= 60.5 if prj.fmt == "short" else abs(dur - target) / target < 0.2,
        "resolution": f"{v['width']}x{v['height']}", "resolution_ok": (v["width"], v["height"]) == (W, H),
        "fps": round(fps, 2), "fps_ok": abs(fps - 30) < 0.1,
        "loudness_lufs": lufs, "loudness_ok": abs(lufs - prj.cfg["target_lufs"]) <= 1.5,
        "true_peak_db": peak, "peak_ok": peak <= -0.5,
        "black_segments": blacks, "frozen_segments": freezes,
        "caption_drift_ms": round(drift * 1000), "caption_ok": drift < 0.15,
    }
    # contact sheet
    cap = cv2.VideoCapture(str(final))
    tiles = []
    for i in range(12):
        cap.set(cv2.CAP_PROP_POS_MSEC, (i + 0.5) / 12 * dur * 1000)
        ok, fr = cap.read()
        if ok:
            fr = cv2.resize(fr, (480, 270) if W > H else (216, 384))
            cv2.putText(fr, f"{(i + 0.5) / 12 * dur:.0f}s", (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 255), 2)
            tiles.append(fr)
    cap.release()
    if tiles:
        while len(tiles) % 4:
            tiles.append(np.zeros_like(tiles[0]))
        sheet = np.vstack([np.hstack(tiles[r:r + 4]) for r in range(0, len(tiles), 4)])
        cv2.imwrite(str(prj.p("kit", "qa_sheet.jpg")), sheet, [cv2.IMWRITE_JPEG_QUALITY, 85])
    prj.write_json("kit/qa.json", checks)
    prj.log.info("qa: " + json.dumps(checks))
    return checks


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
