"""Stage 2 - panel splitter.

Webtoon strips: slices are stitched per chapter and cut at solid gutter rows.
Manga pages: XY-cut (rows, then columns, right-to-left unless reading: ltr).
Drops tiny/blank panels, removes duplicates by perceptual hash, inpaints overlay boxes.
Writes panels/0001.png ... and panels.json.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import imagehash
import numpy as np
from PIL import Image

from .fetch import _local_images
from .util import Project


def load(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
    if img is None:  # webp etc. through PIL
        img = cv2.cvtColor(np.array(Image.open(path).convert("RGB")), cv2.COLOR_RGB2BGR)
    return img


def solid_runs(gray: np.ndarray, axis: int, max_std: float, min_len: int) -> list[tuple[int, int]]:
    """Runs of rows (axis=1 -> stats over each row) that look like a gutter.
    White/black solid rows count after min_len; any other flat colour only after 3x min_len
    (so flat sky or wall inside a panel is not mistaken for a gutter)."""
    std = gray.std(axis=axis)
    mean = gray.mean(axis=axis)
    label = np.where(std >= max_std, 0, np.where(mean > 232, 1, np.where(mean < 22, 2, 3)))
    runs, start = [], 0
    for i in range(1, len(label) + 1):
        if i == len(label) or label[i] != label[start]:
            lab, n = label[start], i - start
            if lab in (1, 2) and n >= min_len:
                runs.append((start, i))
            elif lab == 3 and n >= min_len * 3 and float(np.ptp(mean[start:i])) < 6:
                runs.append((start, i))
            start = i
    merged = []
    for r in runs:  # join touching runs
        if merged and r[0] <= merged[-1][1]:
            merged[-1] = (merged[-1][0], r[1])
        else:
            merged.append(r)
    return merged


def cut_between(length: int, runs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    pieces, pos = [], 0
    for a, b in runs:
        if a > pos:
            pieces.append((pos, a))
        pos = b
    if pos < length:
        pieces.append((pos, length))
    return pieces


def trim(img: np.ndarray, max_std: float) -> np.ndarray:
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    cols = np.where(gray.std(axis=0) >= max_std)[0]
    rows = np.where(gray.std(axis=1) >= max_std)[0]
    if len(cols) == 0 or len(rows) == 0:
        return img
    return img[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def split_tall(img: np.ndarray, max_ratio: float = 3.2) -> list[np.ndarray]:
    """Very tall single panels are split at the calmest rows so each piece can be shown properly."""
    h, w = img.shape[:2]
    if h <= w * max_ratio:
        return [img]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    energy = np.abs(np.diff(gray, axis=1)).mean(axis=1)
    out, top = [], 0
    step = int(w * 2.2)
    while h - top > w * max_ratio:
        lo, hi = top + int(step * 0.7), min(h - 1, top + int(step * 1.3))
        cut = lo + int(np.argmin(energy[lo:hi]))
        out.append(img[top:cut])
        top = cut
    out.append(img[top:])
    return out


def strip_panels(strip: np.ndarray, cfg: dict) -> list[np.ndarray]:
    gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY).astype(np.float32)
    runs = solid_runs(gray, 1, cfg["gutter_std"], cfg["gutter_min_rows"])
    return [strip[a:b] for a, b in cut_between(strip.shape[0], runs)]


def page_panels(page: np.ndarray, cfg: dict, rtl: bool) -> list[np.ndarray]:
    out = []
    for row in strip_panels(page, {**cfg, "gutter_min_rows": max(6, cfg["gutter_min_rows"] // 2)}):
        gray = cv2.cvtColor(row, cv2.COLOR_BGR2GRAY).astype(np.float32)
        runs = solid_runs(gray, 0, cfg["gutter_std"], 6)
        cols = [row[:, a:b] for a, b in cut_between(row.shape[1], runs)]
        out += cols[::-1] if rtl else cols
    return out


def remap_script(prj: Project, old: list[dict], new: list[dict]) -> None:
    """Small source changes: move each script panel id to the same position inside its chapter."""
    def by_chapter(items):
        out: dict[str, list[int]] = {}
        for it in items:
            out.setdefault(it["chapter"], []).append(it["id"])
        return out
    o, n = by_chapter(old), by_chapter(new)
    pos = {pid: (ch, k) for ch, ids in o.items() for k, pid in enumerate(ids)}
    path = prj.p("script.json")
    if not path.exists():
        return
    script = prj.read_json("script.json")
    moved = 0
    for ln in script["lines"]:
        new_ids = []
        for pid in ln.get("panel_ids", []):
            ch, k = pos.get(pid, (None, 0))
            if ch in n and n[ch]:
                nid = n[ch][min(k, len(n[ch]) - 1)]
                moved += nid != pid
                new_ids.append(nid)
        ln["panel_ids"] = new_ids
    prj.write_json("panels_prev.json", old)
    prj.write_json("script.json", script)
    diff = {ch: (len(o.get(ch, [])), len(n.get(ch, []))) for ch in set(o) | set(n) if len(o.get(ch, [])) != len(n.get(ch, []))}
    prj.log.warning(f"panels: source changed {diff}; remapped {moved} script panel ids by chapter position")


def main(slug: str) -> None:
    prj = Project(slug)
    cfg = prj.cfg
    old = prj.read_json("panels.json") if prj.p("panels.json").exists() else None
    if old and all((prj.dir / x["file"]).exists() for x in old):
        prj.log.info("panels: already done, skipping")
        return
    pdir = prj.dir / "panels"
    pdir.mkdir(exist_ok=True)
    rtl = prj.meta.get("reading", "rtl") == "rtl"
    boxes = cfg.get("overlay_inpaint_boxes") or []
    index, hashes, n = [], [], 0
    for ch in prj.meta["chapters"]:
        files = _local_images(prj.dir / "chapters" / ch["name"])
        imgs = [load(f) for f in files]
        if boxes:
            for img in imgs:
                mask = np.zeros(img.shape[:2], np.uint8)
                for x, y, w, h in boxes:
                    mask[y:y + h, x:x + w] = 255
                img[:] = cv2.inpaint(img, mask, 5, cv2.INPAINT_TELEA)
        if not imgs:
            continue
        is_strip = np.median([i.shape[0] / i.shape[1] for i in imgs]) > 1.9 or prj.meta.get("type") == "manhwa"
        if prj.meta.get("type") in ("manga",):
            is_strip = False
        raw: list[np.ndarray] = []
        if is_strip:
            width = int(np.median([i.shape[1] for i in imgs]))
            strip = np.vstack([cv2.resize(i, (width, round(i.shape[0] * width / i.shape[1])),
                                          interpolation=cv2.INTER_AREA) if i.shape[1] != width else i for i in imgs])
            raw = strip_panels(strip, cfg)
        else:
            for page in imgs:
                raw += page_panels(page, cfg, rtl)
        kept = 0
        for piece in raw:
            piece = trim(piece, cfg["gutter_std"])
            for part in split_tall(piece):
                h, w = part.shape[:2]
                if h < cfg["min_panel_height"] or w < cfg["min_panel_height"]:
                    continue
                if cv2.cvtColor(part, cv2.COLOR_BGR2GRAY).std() < 10:
                    continue  # blank
                ph = imagehash.phash(Image.fromarray(cv2.cvtColor(part, cv2.COLOR_BGR2RGB)))
                if any(ph - o <= 4 for o in hashes[-200:]):
                    continue  # duplicate
                hashes.append(ph)
                n += 1
                kept += 1
                name = f"{n:04d}.png"
                cv2.imwrite(str(pdir / name), part)
                index.append({"id": n, "file": f"panels/{name}", "chapter": ch["name"], "w": w, "h": h})
        prj.log.info(f"panels: {ch['name']} -> {kept} panels")
    if old and len(old) != len(index):
        if abs(len(old) - len(index)) > max(5, len(old) // 100):
            raise SystemExit(f"panels: got {len(index)} panels but script was written for {len(old)} - "
                             "the source images changed a lot; re-run the prepare phase")
        remap_script(prj, old, index)
    prj.write_json("panels.json", index)
    prj.log.info(f"panels: total {n}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
