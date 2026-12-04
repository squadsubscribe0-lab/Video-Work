"""Stage 8 - editor / renderer.

Short: 1080x1920 @30. Long: 1920x1080 @30.
Per panel: blurred darkened backdrop, sharp Lanczos-scaled panel, slow Ken Burns zoom (or a vertical
pan for tall webtoon panels), 0.25 s crossfades, shake + flash on emphasis words.
Captions: bold font, word-by-word yellow highlight, max 4 words per chunk.
Hook title card (first 3 s), credit line, channel tag, chapter title cards.
Frames are drawn with OpenCV/PIL and piped to ffmpeg. Long videos render in segments (resumable).
"""
from __future__ import annotations

import argparse
import math
import os
import subprocess
import time
from multiprocessing import get_context
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .util import Project, duration, ffmpeg_bin, hex_rgb, run, video_encoder

FPS = 30


def ease(u: float) -> float:
    return 0.5 - 0.5 * math.cos(math.pi * min(1.0, max(0.0, u)))


# ---------------------------------------------------------------- timeline
def build_timeline(prj: Project) -> dict:
    script = prj.read_json("script.json")
    vo = prj.read_json("vo.json")["lines"]
    panels = {p["id"]: p for p in prj.read_json("panels.json")}
    total = duration(prj.p("audio.wav")) if prj.p("audio.wav").exists() else vo[-1]["end"] + 1.5
    shots = []
    for i, (ln, tl) in enumerate(zip(script["lines"], vo)):
        t0 = 0.0 if i == 0 else tl["start"]
        t1 = vo[i + 1]["start"] if i + 1 < len(vo) else total
        ids = [pid for pid in ln.get("panel_ids", []) if pid in panels] or ([shots[-1]["panel"]] if shots else [])
        if not ids:
            raise SystemExit(f"script line {i} has no valid panel_ids")
        step = (t1 - t0) / len(ids)
        for k, pid in enumerate(ids):
            a, b = t0 + k * step, t0 + (k + 1) * step
            if shots and shots[-1]["panel"] == pid:
                shots[-1]["t1"] = b
            else:
                shots.append({"panel": pid, "t0": a, "t1": b})
    # emphasis hits
    hits = []
    for ln, tl in zip(script["lines"], vo):
        ew = (ln.get("emphasis_word") or "").strip().lower().strip(".,!?\"'")
        if not ew:
            continue
        at = tl["start"]
        for w in tl["words"]:
            if w["w"].lower().strip(".,!?\"'") == ew:
                at = w["s"]
                break
        hits.append(at)
    # caption chunks
    maxw = int(prj.cfg["caption_max_words"])
    chunks = []
    for tl in vo:
        ws = tl["words"]
        for k in range(0, len(ws), maxw):
            part = ws[k:k + maxw]
            chunks.append({"words": [w["w"] for w in part], "starts": [w["s"] for w in part],
                           "t0": part[0]["s"], "t1": part[-1]["e"] + 0.15})
    for a, b in zip(chunks, chunks[1:]):
        a["t1"] = min(max(a["t1"], b["t0"] - 0.02), b["t0"])
    # chapter cards
    cards = []
    for ch in script.get("chapters", []):
        li = int(ch.get("line", 0))
        if 0 < li < len(vo):
            cards.append({"t0": vo[li]["start"], "title": ch["title"]})
    return {"shots": shots, "hits": hits, "chunks": chunks, "cards": cards, "total": total,
            "hook": script.get("hook_title") or script.get("title", ""), "panels": panels}


# ---------------------------------------------------------------- drawing
class Painter:
    def __init__(self, prj: Project, tl: dict):
        self.prj, self.tl, self.cfg = prj, tl, prj.cfg
        self.W, self.H = prj.size
        self.short = prj.fmt == "short"
        self.z = float(self.cfg["zoom_strength"])
        self.xf = float(self.cfg["crossfade_s"])
        lang = self.cfg["language"]
        font = self.cfg.get(f"caption_font_{lang}") or self.cfg["caption_font"]
        self.font_path = str(prj.asset(font))
        self.cap_size = int(self.cfg["caption_size"] * (1.15 if self.short else 1.0) * self.H / (1920 if self.short else 1080))
        cc = self.cfg["caption_colors"]
        self.col_text, self.col_hi, self.col_stroke = hex_rgb(cc["text"]), hex_rgb(cc["highlight"]), hex_rgb(cc["stroke"])
        self.upper = lang == "en"
        self.captions = self.cfg.get("captions", True)
        meta = prj.meta
        credit = f"{meta.get('series', '')} • {meta.get('episodes', '')} • {meta.get('source_name', '')}".strip(" •")
        self.credit = self.text_img(credit, int(self.H * 0.022), (235, 235, 235), stroke=2, font=self.cfg["caption_font"]
                                    if lang == "en" else font) if credit else None
        ch = meta.get("channel", "")
        self.tag = self.text_img(ch, int(self.H * 0.026), (255, 255, 255), stroke=3) if ch else None
        self._prep: dict[int, tuple] = {}
        self._caps: dict[tuple, np.ndarray] = {}
        self.layout = self.cfg.get("layout", "focus")
        self.hook_card = self.cfg.get("hook_card", True)
        self.flash = self.cfg.get("flash", True)
        self.shake_px = float(self.cfg.get("shake_px", 16))
        self.collage = Collage(self) if self.layout == "collage" else None

    # text -> RGBA numpy
    def text_img(self, text: str, size: int, color, stroke: int = 6, font: str | None = None,
                 max_w: int | None = None) -> np.ndarray:
        f = ImageFont.truetype(str(self.prj.asset(font)) if font else self.font_path, size)
        lines = self.wrap(text, f, max_w or int(self.W * 0.9))
        dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        boxes = [dummy.textbbox((0, 0), ln, font=f, stroke_width=stroke) for ln in lines]
        w = max(b[2] - b[0] for b in boxes) + stroke * 2 + 4
        lh = int(size * 1.15)
        img = Image.new("RGBA", (w, lh * len(lines) + stroke * 2 + 6), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        for i, (ln, b) in enumerate(zip(lines, boxes)):
            x = (w - (b[2] - b[0])) // 2 - b[0]
            d.text((x, i * lh + stroke - b[1] + 2), ln, font=f, fill=color + (255,), stroke_width=stroke,
                   stroke_fill=self.col_stroke + (255,))
        return np.array(img)

    @staticmethod
    def wrap(text: str, f, max_w: int) -> list[str]:
        words, lines, cur = text.split(), [], ""
        d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        for w in words:
            test = (cur + " " + w).strip()
            if cur and d.textlength(test, font=f) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = test
        return lines + [cur] if cur else lines or [""]

    def caption(self, ci: int, hi: int) -> np.ndarray:
        key = (ci, hi)
        if key not in self._caps:
            if len(self._caps) > 64:
                self._caps.clear()
            ch = self.tl["chunks"][ci]
            words = [w.upper() if self.upper else w for w in ch["words"]]
            f = ImageFont.truetype(self.font_path, self.cap_size)
            stroke = max(4, self.cap_size // 11)
            d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
            space = d.textlength(" ", font=f)
            widths = [d.textlength(w, font=f) for w in words]
            max_w = self.W * (0.86 if self.short else 0.8)
            # wrap into rows
            rows, row, rw = [], [], 0.0
            for i, w in enumerate(widths):
                if row and rw + space + w > max_w:
                    rows.append(row)
                    row, rw = [], 0.0
                row.append(i)
                rw += (space if len(row) > 1 else 0) + w
            rows.append(row)
            lh = int(self.cap_size * 1.12)
            Wimg = int(max(sum(widths[i] for i in r) + space * (len(r) - 1) for r in rows) + stroke * 2 + 8)
            img = Image.new("RGBA", (Wimg, lh * len(rows) + stroke * 2 + 8), (0, 0, 0, 0))
            dd = ImageDraw.Draw(img)
            for ri, r in enumerate(rows):
                rwid = sum(widths[i] for i in r) + space * (len(r) - 1)
                x = (Wimg - rwid) / 2
                for i in r:
                    col = self.col_hi if i == hi else self.col_text
                    dd.text((x, ri * lh + stroke + 2), words[i], font=f, fill=col + (255,), stroke_width=stroke,
                            stroke_fill=self.col_stroke + (255,))
                    x += widths[i] + space
            self._caps[key] = np.array(img)
        return self._caps[key]

    # panel preparation (cached per shot panel)
    def prepare(self, pid: int):
        if pid in self._prep:
            return self._prep[pid]
        if len(self._prep) > 4:
            self._prep.pop(next(iter(self._prep)))
        W, H = self.W, self.H
        img = cv2.imread(str(self.prj.dir / self.tl["panels"][pid]["file"]))
        ph, pw = img.shape[:2]
        # backdrop: cover, blur, darken
        s = max(W / pw, H / ph)
        bg = cv2.resize(img, (int(pw * s) + 2, int(ph * s) + 2), interpolation=cv2.INTER_AREA)
        y0, x0 = (bg.shape[0] - H) // 2, (bg.shape[1] - W) // 2
        bg = bg[y0:y0 + H, x0:x0 + W]
        bg = cv2.GaussianBlur(cv2.resize(bg, (W // 8, H // 8), interpolation=cv2.INTER_AREA), (0, 0), 4)
        bg = (cv2.resize(bg, (W, H), interpolation=cv2.INTER_LINEAR) * 0.42).astype(np.uint8)
        # foreground box
        box_w = W * (0.94 if self.short else 0.9)
        box_h = H * (0.6 if self.short else 0.92)
        cy = H * (0.42 if self.short else 0.5)
        tall = ph / pw > box_h / box_w * 1.35
        if tall:  # vertical pan: fit width, scroll
            dw = int(min(box_w, (W * 0.62 if not self.short else box_w)))
            scale = dw / pw
            dh = int(min(box_h, ph * scale))
            src_h_full = ph * scale
            mode = "pan"
        else:
            scale = min(box_w / pw, box_h / ph)
            dw, dh = int(pw * scale), int(ph * scale)
            src_h_full = dh
            mode = "zoom"
        # pre-scale source once (Lanczos + unsharp) to (1+z) of display size
        pre = scale * (1 + self.z if mode == "zoom" else 1.0)
        src = cv2.resize(img, (max(1, int(pw * pre)), max(1, int(ph * pre))),
                         interpolation=cv2.INTER_LANCZOS4 if pre > 1 else cv2.INTER_AREA)
        blur = cv2.GaussianBlur(src, (0, 0), 1.2)
        src = cv2.addWeighted(src, 1.35, blur, -0.35, 0)
        x, y = int((W - dw) / 2), int(cy - dh / 2)
        # soft shadow
        sh = np.zeros((H, W), np.float32)
        cv2.rectangle(sh, (x + 10, y + 14), (x + dw + 10, y + dh + 14), 1.0, -1)
        sh = cv2.GaussianBlur(sh, (0, 0), 18)[..., None]
        bg = (bg * (1 - 0.6 * sh)).astype(np.uint8)
        out = (bg, src, mode, (x, y, dw, dh), src_h_full)
        self._prep[pid] = out
        return out

    def shot_frame(self, shot: dict, t: float) -> np.ndarray:
        bg, src, mode, (x, y, dw, dh), _ = self.prepare(shot["panel"])
        frame = bg.copy()
        u = (t - shot["t0"]) / max(0.001, shot["t1"] - shot["t0"])
        sh, sw = src.shape[:2]
        if mode == "zoom":
            k = 1 + self.z * ease(u) if (shot["panel"] % 2) else 1 + self.z * (1 - ease(u))
            cw, ch_ = sw / k, sh / k
            cx = sw / 2 + (sw - cw) / 2 * 0.3 * (1 if shot["panel"] % 3 else -1) * ease(u)
            cy = sh / 2
            x0, y0 = int(max(0, min(sw - cw, cx - cw / 2))), int(max(0, min(sh - ch_, cy - ch_ / 2)))
            crop = src[y0:y0 + int(ch_), x0:x0 + int(cw)]
        else:
            travel = max(0, sh - dh)
            y0 = int(travel * ease(min(1.0, u * 1.08)))
            crop = src[y0:y0 + dh, :dw]
        fg = cv2.resize(crop, (dw, dh), interpolation=cv2.INTER_LINEAR)
        frame[y:y + dh, x:x + dw] = fg
        return frame

    @staticmethod
    def blit(frame: np.ndarray, rgba: np.ndarray, x: int, y: int, alpha: float = 1.0) -> None:
        h, w = rgba.shape[:2]
        H, W = frame.shape[:2]
        x0, y0, x1, y1 = max(0, x), max(0, y), min(W, x + w), min(H, y + h)
        if x0 >= x1 or y0 >= y1:
            return
        src = rgba[y0 - y:y1 - y, x0 - x:x1 - x]
        a = (src[..., 3:4].astype(np.float32) / 255.0) * alpha
        roi = frame[y0:y1, x0:x1].astype(np.float32)
        rgb = src[..., 2::-1].astype(np.float32)  # RGBA -> BGR
        frame[y0:y1, x0:x1] = (roi * (1 - a) + rgb * a).astype(np.uint8)

    def frame(self, t: float, si: int) -> np.ndarray:
        shots = self.tl["shots"]
        shot = shots[si]
        if self.layout == "collage":
            f = self.collage.draw(t)
        else:
            f = self.shot_frame(shot, t)
        # crossfade into next shot
        if self.layout != "collage" and si + 1 < len(shots) and t > shot["t1"] - self.xf:
            a = (t - (shot["t1"] - self.xf)) / self.xf
            nxt = self.shot_frame(shots[si + 1], shots[si + 1]["t0"])
            f = cv2.addWeighted(f, 1 - a, nxt, a, 0)
        # shake + flash
        for h in (self.tl["hits"] if self.shake_px > 0 else []):
            dt = t - h
            if 0 <= dt < 0.35:
                amp = self.shake_px * (1 - dt / 0.35) * self.H / 1080
                dx, dy = amp * math.sin(dt * 90), amp * math.cos(dt * 70)
                f = cv2.warpAffine(f, np.float32([[1.02, 0, dx - self.W * 0.01], [0, 1.02, dy - self.H * 0.01]]),
                                   (self.W, self.H), borderMode=cv2.BORDER_REFLECT)
                if self.flash and dt < 0.15:
                    fa = 0.35 * (1 - dt / 0.15)
                    f = cv2.addWeighted(f, 1 - fa, np.full_like(f, 255), fa, 0)
                break
        # captions
        if self.captions:
            ci = self.chunk_at(t)
            if ci is not None:
                ch = self.tl["chunks"][ci]
                hi = max([i for i, s in enumerate(ch["starts"]) if s <= t] or [0])
                img = self.caption(ci, hi)
                cy = self.H * (0.80 if self.short else 0.86)
                pop = 1.0
                if t - ch["t0"] < 0.08:
                    pop = 0.9 + (t - ch["t0"]) / 0.08 * 0.1
                if pop != 1.0:
                    img = cv2.resize(img, (max(1, int(img.shape[1] * pop)), max(1, int(img.shape[0] * pop))))
                self.blit(f, img, int((self.W - img.shape[1]) / 2), int(cy - img.shape[0] / 2))
        # hook title card
        if self.hook_card and t < 3.0 and self.tl["hook"]:
            if not hasattr(self, "_hook"):
                self._hook = self.text_img(self.tl["hook"].upper() if self.upper else self.tl["hook"],
                                           int(self.H * (0.06 if self.short else 0.085)), self.col_hi, stroke=8,
                                           max_w=int(self.W * 0.88))
            a = min(1.0, t / 0.2) * min(1.0, (3.0 - t) / 0.3)
            self.blit(f, self._hook, int((self.W - self._hook.shape[1]) / 2), int(self.H * (0.1 if self.short else 0.07)), a)
        # chapter cards
        for c in self.tl["cards"]:
            dt = t - c["t0"]
            if 0 <= dt < 2.6:
                key = "_card_" + c["title"]
                if not hasattr(self, key):
                    setattr(self, key, self.text_img(c["title"].upper() if self.upper else c["title"],
                                                     int(self.H * 0.07), (255, 255, 255), stroke=7))
                img = getattr(self, key)
                a = min(1.0, dt / 0.25) * min(1.0, (2.6 - dt) / 0.4)
                band_h = img.shape[0] + int(self.H * 0.06)
                y = int(self.H * 0.5 - band_h / 2)
                roi = f[y:y + band_h]
                f[y:y + band_h] = (roi * (1 - 0.55 * a)).astype(np.uint8)
                self.blit(f, img, int((self.W - img.shape[1]) / 2), y + (band_h - img.shape[0]) // 2, a)
        # credit + channel tag
        m = int(self.H * 0.025)
        if self.credit is not None:
            self.blit(f, self.credit, m, m, 0.75)
        if self.tag is not None:
            self.blit(f, self.tag, self.W - self.tag.shape[1] - m, m, 0.8)
        return f

    def chunk_at(self, t: float):
        ch = self.tl["chunks"]
        lo, hi = 0, len(ch) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if ch[mid]["t1"] <= t:
                lo = mid + 1
            elif ch[mid]["t0"] > t:
                hi = mid - 1
            else:
                return mid
        return None



# ---------------------------------------------------------------- collage layout
def ease_out(u: float) -> float:
    u = min(1.0, max(0.0, u))
    return 1 - (1 - u) ** 3


class Collage:
    """Reference style: blurred full-frame backdrop of the newest panel; panels slide in one by one from an
    edge and build a row (2-3 panels); at the end of a group the frame blurs/fades into the next backdrop
    and the next group's first panel slides in."""

    SLIDE = 0.55   # seconds for a panel to slide in
    BGX = 0.40     # backdrop crossfade
    EXIT = 0.35    # group fade-out

    def __init__(self, painter: "Painter"):
        self.p = painter
        self.W, self.H = painter.W, painter.H
        self.horizontal = self.W > self.H
        self.groups = self.make_groups()
        self._bg: dict[int, np.ndarray] = {}
        self._img: dict[tuple, np.ndarray] = {}

    def aspect(self, pid: int) -> float:
        pn = self.p.tl["panels"][pid]
        return pn["w"] / pn["h"]

    def layout(self, pids: list[int]) -> list[tuple[int, int, int, int]]:
        W, H = self.W, self.H
        gap = int((W if self.horizontal else H) * 0.02)
        if self.horizontal:
            hmax, wmax = H * 0.84, W * 0.94
            ws = [hmax * self.aspect(p) for p in pids]
            s = min(1.0, (wmax - gap * (len(pids) - 1)) / sum(ws))
            h = hmax * s
            ws = [w * s for w in ws]
            x = (W - (sum(ws) + gap * (len(pids) - 1))) / 2
            out = []
            for i, w in enumerate(ws):
                dy = (0.015 if i % 2 else -0.015) * H if len(pids) > 1 else 0
                out.append((int(x), int((H - h) / 2 + dy), int(w), int(h)))
                x += w + gap
            return out
        wmax, hmax = W * 0.9, H * 0.82
        hs = [wmax / self.aspect(p) for p in pids]
        s = min(1.0, (hmax - gap * (len(pids) - 1)) / sum(hs))
        w = wmax * s
        hs = [h * s for h in hs]
        y = (H - (sum(hs) + gap * (len(pids) - 1))) / 2
        out = []
        for h in hs:
            out.append((int((W - w) / 2), int(y), int(w), int(h)))
            y += h + gap
        return out

    def fits(self, pids: list[int]) -> bool:
        r = self.layout(pids)
        return (r[0][3] >= self.H * 0.55) if self.horizontal else (r[0][2] >= self.W * 0.6)

    def make_groups(self) -> list[dict]:
        shots, groups, cur = self.p.tl["shots"], [], []
        card_times = [c["t0"] for c in self.p.tl["cards"]]
        for i, sh in enumerate(shots):
            new_chapter = any(abs(sh["t0"] - ct) < 0.05 for ct in card_times)
            if cur and (len(cur) >= 3 or new_chapter or not self.fits([shots[j]["panel"] for j in cur] + [sh["panel"]])
                        or sh["t1"] - shots[cur[0]]["t0"] > 14):
                groups.append(cur)
                cur = []
            cur.append(i)
        if cur:
            groups.append(cur)
        out = []
        for gi, g in enumerate(groups):
            pids = [shots[i]["panel"] for i in g]
            out.append({"shots": g, "pids": pids, "rects": self.layout(pids),
                        "t0": shots[g[0]]["t0"], "t1": shots[g[-1]]["t1"],
                        "dirs": [("bottom", "top", "right", "left")[(gi + k) % 4] if k else ("bottom" if gi % 2 == 0 else "right")
                                 for k in range(len(g))]})
        return out

    def bg(self, pid: int) -> np.ndarray:
        if pid not in self._bg:
            if len(self._bg) > 6:
                self._bg.pop(next(iter(self._bg)))
            img = cv2.imread(str(self.p.prj.dir / self.p.tl["panels"][pid]["file"]))
            ph, pw = img.shape[:2]
            s = max(self.W / pw, self.H / ph) * 1.25
            small = cv2.resize(img, (max(1, int(pw * s / 10)), max(1, int(ph * s / 10))), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(small, (0, 0), 3.5)
            big = cv2.resize(small, (int(pw * s), int(ph * s)), interpolation=cv2.INTER_CUBIC)
            y0, x0 = (big.shape[0] - self.H) // 2, (big.shape[1] - self.W) // 2
            self._bg[pid] = (big[y0:y0 + self.H, x0:x0 + self.W] * 0.88).astype(np.uint8)
        return self._bg[pid]

    def panel_img(self, pid: int, w: int, h: int) -> np.ndarray:
        key = (pid, w, h)
        if key not in self._img:
            if len(self._img) > 10:
                self._img.pop(next(iter(self._img)))
            img = cv2.imread(str(self.p.prj.dir / self.p.tl["panels"][pid]["file"]))
            ph, pw = img.shape[:2]
            # cover-crop to the slot aspect (slots keep the panel aspect, so this is ~no crop)
            s = max(w / pw, h / ph)
            r = cv2.resize(img, (max(w, int(pw * s)), max(h, int(ph * s))),
                           interpolation=cv2.INTER_LANCZOS4 if s > 1 else cv2.INTER_AREA)
            y0, x0 = (r.shape[0] - h) // 2, (r.shape[1] - w) // 2
            r = r[y0:y0 + h, x0:x0 + w]
            blur = cv2.GaussianBlur(r, (0, 0), 1.0)
            r = cv2.addWeighted(r, 1.3, blur, -0.3, 0)
            cv2.rectangle(r, (0, 0), (w - 1, h - 1), (15, 15, 15), max(2, self.H // 400))
            self._img[key] = r
        return self._img[key]

    def group_at(self, t: float) -> int:
        lo, hi = 0, len(self.groups) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.groups[mid]["t0"] <= t:
                lo = mid
            else:
                hi = mid - 1
        return lo

    def draw(self, t: float) -> np.ndarray:
        gi = self.group_at(t)
        g = self.groups[gi]
        shots = self.p.tl["shots"]
        starts = [shots[i]["t0"] for i in g["shots"]]
        k = max([j for j, st in enumerate(starts) if st <= t] or [0])
        # backdrop with crossfade
        frame = self.bg(g["pids"][k]).copy()
        dt = t - starts[k]
        if dt < self.BGX:
            prev = g["pids"][k - 1] if k > 0 else (self.groups[gi - 1]["pids"][-1] if gi > 0 else None)
            if prev is not None:
                frame = cv2.addWeighted(self.bg(prev), 1 - dt / self.BGX, frame, dt / self.BGX, 0)
        # panels (slide in)
        for j in range(k + 1):
            x, y, w, h = g["rects"][j]
            u = ease_out((t - starts[j]) / self.SLIDE)
            d = g["dirs"][j]
            off = {"bottom": (0, self.H - y), "top": (0, -(y + h)), "right": (self.W - x, 0), "left": (-(x + w), 0)}[d]
            xx, yy = int(x + off[0] * (1 - u)), int(y + off[1] * (1 - u))
            img = self.panel_img(g["pids"][j], w, h)
            # soft shadow
            x0, y0, x1, y1 = max(0, xx + 8), max(0, yy + 10), min(self.W, xx + w + 8), min(self.H, yy + h + 10)
            if x0 < x1 and y0 < y1:
                frame[y0:y1, x0:x1] = (frame[y0:y1, x0:x1] * 0.55).astype(np.uint8)
            X0, Y0, X1, Y1 = max(0, xx), max(0, yy), min(self.W, xx + w), min(self.H, yy + h)
            if X0 < X1 and Y0 < Y1:
                frame[Y0:Y1, X0:X1] = img[Y0 - yy:Y1 - yy, X0 - xx:X1 - xx]
        # group exit: fade into the next backdrop
        if gi + 1 < len(self.groups) and t > g["t1"] - self.EXIT:
            a = min(1.0, (t - (g["t1"] - self.EXIT)) / self.EXIT)
            frame = cv2.addWeighted(frame, 1 - a, self.bg(self.groups[gi + 1]["pids"][0]), a, 0)
        return frame

# ---------------------------------------------------------------- segments
def render_segment(args) -> str:
    slug, seg_idx, f0, f1 = args
    prj = Project(slug)
    out = prj.p("segments", f"seg_{seg_idx:04d}.mp4")
    if out.exists() and out.stat().st_size > 1000:
        return str(out)
    tl = build_timeline(prj)
    painter = Painter(prj, tl)
    tmp = out.with_suffix(".tmp.mp4")
    W, H = prj.size
    cmd = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS),
           "-i", "-", *video_encoder(prj.cfg["gpu"]), "-r", str(FPS), "-an", str(tmp)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    shots = tl["shots"]
    si = 0
    for fi in range(f0, f1):
        t = fi / FPS
        while si + 1 < len(shots) and t >= shots[si]["t1"]:
            si += 1
        if t < shots[si]["t0"]:  # seek backwards for a fresh segment start
            si = max(i for i, s in enumerate(shots) if s["t0"] <= t) if t >= shots[0]["t0"] else 0
        proc.stdin.write(painter.frame(t, si).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed on segment {seg_idx}")
    tmp.replace(out)
    return str(out)


def main(slug: str) -> None:
    prj = Project(slug)
    final = prj.p(prj.cfg["output_dir"], "final.mp4")
    if final.exists():
        prj.log.info("render: final.mp4 exists, skipping")
        return
    tl = build_timeline(prj)
    total_frames = int(math.ceil(tl["total"] * FPS))
    seg_frames = int(prj.cfg["segment_seconds"]) * FPS if prj.fmt == "long" else total_frames
    jobs = [(slug, i, f0, min(total_frames, f0 + seg_frames)) for i, f0 in enumerate(range(0, total_frames, seg_frames))]
    workers = max(1, min(int(prj.cfg["workers"]), len(jobs), os.cpu_count() or 1))
    prj.log.info(f"render: {tl['total'] / 60:.1f} min, {len(tl['shots'])} shots, {len(jobs)} segment(s), "
                 f"{workers} worker(s), encoder {video_encoder(prj.cfg['gpu'])[1]}")
    t_start, done = time.time(), 0
    if workers == 1:
        results = []
        for j in jobs:
            results.append(render_segment(j))
            done += 1
            el = time.time() - t_start
            prj.log.info(f"render: {done}/{len(jobs)} segments, ETA {el / done * (len(jobs) - done) / 60:.1f} min")
    else:
        with get_context("spawn").Pool(workers) as pool:
            results = []
            for r in pool.imap(render_segment, jobs):
                results.append(r)
                done += 1
                el = time.time() - t_start
                prj.log.info(f"render: {done}/{len(jobs)} segments, ETA {el / done * (len(jobs) - done) / 60:.1f} min")
    lst = prj.p("segments", "list.txt")
    lst.write_text("".join(f"file '{Path(r).name}'\n" for r in results), "utf-8")
    video = prj.p("segments", "video.mp4")
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(video)])
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(video), "-i", str(prj.p("audio.wav")), "-map", "0:v", "-map", "1:a",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{tl['total']:.3f}", "-movflags", "+faststart", str(final)])
    prj.log.info(f"render: done in {(time.time() - t_start) / 60:.1f} min -> {final}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
