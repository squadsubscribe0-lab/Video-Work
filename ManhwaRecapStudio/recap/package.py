"""Stage 9 - upload kit: SRT, 3 titles, description with timestamps + credit, tags,
3 thumbnail candidate frames + a thumbnail prompt (Tyler's-Manhwa style), and 3 auto-cut Shorts for long videos."""
from __future__ import annotations

import argparse

import cv2

from .render import Painter, build_timeline
from .util import Project, ffmpeg_bin, run


def ts(t: float, srt: bool = False) -> str:
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    if srt:
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int((s % 1) * 1000):03d}"
    return f"{int(h)}:{int(m):02d}:{int(s):02d}" if h else f"{int(m)}:{int(s):02d}"


def write_srt(prj: Project) -> None:
    vo = prj.read_json("vo.json")["lines"]
    cues, n = [], 0
    for tl in vo:
        ws = tl["words"]
        for k in range(0, len(ws), 7):
            part = ws[k:k + 7]
            n += 1
            cues.append(f"{n}\n{ts(part[0]['s'], True)} --> {ts(part[-1]['e'], True)}\n{' '.join(w['w'] for w in part)}\n")
    prj.p("kit", "subtitles.srt").write_text("\n".join(cues), "utf-8")


def write_text(prj: Project) -> None:
    script = prj.read_json("script.json")
    vo = prj.read_json("vo.json")["lines"]
    meta = prj.meta
    titles = script.get("titles") or [script.get("title", meta.get("series", ""))]
    prj.p("kit", "titles.txt").write_text("\n".join(titles[:3]), "utf-8")
    chapters = [("0:00", script.get("chapter_0", "Intro"))]
    for ch in script.get("chapters", []):
        li = int(ch.get("line", 0))
        if 0 < li < len(vo):
            chapters.append((ts(vo[li]["start"]), ch["title"]))
    desc = [script.get("description", script.get("hook", "")), "",
            "Chapters:", *[f"{a} {b}" for a, b in chapters], "",
            f"Series: {meta.get('series', '')} ({meta.get('episodes', '')})",
            f"Original work: {meta.get('author', '')}",
            f"Read it officially on {meta.get('source_name', '')}: {meta.get('series_url', '')}",
            "This video is a commentary/review recap. Please support the official release.", "",
            " ".join("#" + t.replace(" ", "") for t in script.get("tags", [])[:5])]
    prj.p("kit", "description.txt").write_text("\n".join(desc), "utf-8")
    prj.p("kit", "tags.txt").write_text(", ".join(script.get("tags", [])), "utf-8")
    th = script.get("thumbnail", {})
    prompt = th.get("prompt") or (
        "Bright, saturated anime illustration, 16:9 YouTube thumbnail. Split composition: LEFT side shows the hero "
        "at his weakest, RIGHT side shows him overpowered with glowing aura; a vertical yellow divider. "
        "Clean cel shading, vivid colors, dramatic lighting, expressive faces, NO text in the image.")
    prj.p("kit", "thumbnail_prompt.txt").write_text(
        f"{prompt}\n\nOverlay text (add in editor, yellow Anton with thick black outline):\n"
        f"LEFT: {th.get('left_text', '')}\nRIGHT: {th.get('right_text', '')}\nCorner tag: {th.get('tag', '#FULL')}\n", "utf-8")


def thumbs(prj: Project, tl: dict) -> None:
    painter = Painter(prj, tl)
    painter.captions = False
    shots = tl["shots"]
    scored = []
    for h in tl["hits"] or [s["t0"] + 0.5 for s in shots[:: max(1, len(shots) // 6)]]:
        si = max(i for i, s in enumerate(shots) if s["t0"] <= h) if h >= shots[0]["t0"] else 0
        p = tl["panels"][shots[si]["panel"]]
        scored.append((p["w"] * min(p["h"], p["w"] * 1.2), si, h))
    seen = set()
    k = 0
    for _, si, h in sorted(scored, reverse=True):
        if shots[si]["panel"] in seen:
            continue
        seen.add(shots[si]["panel"])
        k += 1
        img = painter.shot_frame(shots[si], (shots[si]["t0"] + shots[si]["t1"]) / 2)
        cv2.imwrite(str(prj.p("kit", f"thumb_candidate_{k}.jpg")), cv2.resize(img, (1280, 720) if prj.fmt == "long"
                                                                                 else (720, 1280)), [cv2.IMWRITE_JPEG_QUALITY, 92])
        if k == 3:
            break


def shorts(prj: Project, tl: dict) -> None:
    final = prj.p(prj.cfg["output_dir"], "final.mp4")
    total = tl["total"]
    hits = sorted(tl["hits"])
    starts = [c["t0"] for c in tl["cards"]] + [h - 5 for h in hits]
    # pick 3 windows of 55 s with the most emphasis hits, non-overlapping
    cands = sorted({max(0.0, min(total - 56, s)) for s in starts})
    scored = sorted(((sum(1 for h in hits if s <= h < s + 55), s) for s in cands), reverse=True)
    picks = []
    for _, s in scored:
        if all(abs(s - p) > 60 for p in picks):
            picks.append(s)
        if len(picks) == 3:
            break
    vf = ("[0:v]split=2[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:2,"
          "eq=brightness=-0.15[bg];[b]scale=1080:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-120")
    for i, s in enumerate(sorted(picks), 1):
        run([ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{s:.2f}", "-t", "55", "-i", str(final), "-filter_complex", vf,
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-c:a", "aac", "-b:a", "160k",
             str(prj.p("kit", "shorts", f"short_{i}.mp4"))])


def main(slug: str) -> None:
    prj = Project(slug)
    tl = build_timeline(prj)
    write_srt(prj)
    write_text(prj)
    thumbs(prj, tl)
    if prj.fmt == "long" and tl["total"] > 180:
        shorts(prj, tl)
    prj.log.info("package: upload kit written to kit/")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
