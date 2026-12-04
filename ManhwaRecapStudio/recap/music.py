"""Stage 7 - audio bed.

Music: tracks in music/ (royalty-free, looped and shuffled), or a synthesized dark ambient bed.
SFX: synthesized impacts/whooshes on emphasis lines (or MMAudio text-to-audio if enabled - non-commercial weights!).
Mix: music sidechain-ducked under the voice, then loudness-normalised to -14 LUFS / -1 dBTP.
Writes audio.wav (48 kHz stereo).
"""
from __future__ import annotations

import argparse
import json
import random
import re

import numpy as np
import soundfile as sf
from scipy.signal import lfilter

from .util import ROOT, Project, duration, ffmpeg_bin, run

SR = 48000


# ---------- synth helpers ----------
def _env(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / SR
    return np.minimum(1, t / max(attack, 1e-4)) * np.exp(-t / decay)


def sfx_impact(rng: np.random.Generator) -> np.ndarray:
    n = int(1.2 * SR)
    t = np.arange(n) / SR
    f = 55 * np.exp(-t * 3) + 35
    boom = np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.003, 0.35)
    noise = rng.standard_normal(n) * _env(n, 0.001, 0.05) * 0.5
    return (boom * 0.9 + noise).astype(np.float32)


def sfx_whoosh(rng: np.random.Generator) -> np.ndarray:
    n = int(0.7 * SR)
    noise = rng.standard_normal(n)
    # moving low-pass via cumulative smoothing
    lo = lfilter([0.04], [1, -0.96], noise)
    hi = lfilter([0.4], [1, -0.6], noise)
    mixw = np.linspace(0, 1, n)
    out = lo * (1 - mixw) + hi * mixw
    shape = np.sin(np.linspace(0, np.pi, n)) ** 2
    return (out * shape * 1.4).astype(np.float32)


def sfx_riser(rng: np.random.Generator) -> np.ndarray:
    n = int(1.5 * SR)
    t = np.arange(n) / SR
    f = 200 + 900 * (t / t[-1]) ** 2
    tone = np.sin(2 * np.pi * np.cumsum(f) / SR) * 0.25 + rng.standard_normal(n) * 0.15
    return (tone * (t / t[-1]) ** 2).astype(np.float32)


SFX = {"impact": sfx_impact, "boom": sfx_impact, "hit": sfx_impact, "whoosh": sfx_whoosh, "riser": sfx_riser}


def ambient_bed(path, seconds: float, seed: int = 7) -> None:
    """Dark ambient drone: slowly changing minor chords + filtered noise. Written in blocks (low RAM)."""
    rng = np.random.default_rng(seed)
    roots = [55.0, 49.0, 58.27, 43.65]  # A1, G1, Bb1, F1
    block = 30 * SR
    total = int(seconds * SR)
    phase = np.zeros(6)
    zi = np.zeros(1)
    with sf.SoundFile(str(path), "w", SR, 2, "PCM_16") as f:
        pos = 0
        while pos < total:
            n = min(block, total - pos)
            t = (pos + np.arange(n)) / SR
            chord_idx = (t // 12).astype(int) % len(roots)
            root = np.array(roots)[chord_idx]
            freqs = [root, root * 1.5, root * 2, root * 2.378, root * 3, root * 4.004]
            amps = [0.30, 0.18, 0.16, 0.10, 0.07, 0.04]
            sig = np.zeros(n)
            for j, (fq, a) in enumerate(zip(freqs, amps)):
                ph = phase[j] + 2 * np.pi * np.cumsum(fq) / SR
                sig += a * np.sin(ph)
                phase[j] = ph[-1]
            lfo = 0.75 + 0.25 * np.sin(2 * np.pi * t / 17)
            noise = rng.standard_normal(n)
            filt, zi = lfilter([0.01], [1, -0.99], noise, zi=zi)  # one-pole low-pass for wind
            mono = (sig * lfo + filt * 1.5) * 0.35
            stereo = np.stack([mono, np.roll(mono, 240)], axis=1)
            f.write(np.clip(stereo, -1, 1).astype(np.float32))
            pos += n


def music_bed(prj: Project, seconds: float) -> None:
    out = prj.p("music_bed.wav")
    if out.exists() and duration(out) >= seconds - 0.5:
        return
    tracks = sorted([p for p in (ROOT / "music").glob("*") if p.suffix.lower() in (".mp3", ".wav", ".ogg", ".m4a", ".flac")])
    if not tracks:
        prj.log.info("music: no tracks in music/, synthesizing ambient bed")
        ambient_bed(out, seconds)
        return
    random.Random(prj.slug).shuffle(tracks)
    lst = prj.p("music_list.txt")
    need, items = seconds, []
    while need > 0:
        for tr in tracks:
            items.append(tr)
            need -= duration(tr)
            if need <= 0:
                break
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in items), "utf-8")
    run([ffmpeg_bin(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
         "-t", f"{seconds:.2f}", "-ac", "2", "-ar", str(SR), str(out)])


def mmaudio_sfx(prj: Project, prompt: str):
    """Optional: MMAudio (hkchengrex/MMAudio) text-to-audio. Weights are CC-BY-NC (non-commercial)."""
    cache = prj.p("sfx_cache", re.sub(r"\W+", "_", prompt)[:60] + ".wav")
    if cache.exists():
        a, _ = sf.read(cache, dtype="float32")
        return a
    try:
        import subprocess
        import sys
        mm = ROOT / "third_party" / "MMAudio"
        subprocess.run([sys.executable, "demo.py", "--duration=4", "--prompt", prompt, "--output", str(cache.parent)],
                       cwd=mm, check=True, capture_output=True)
        produced = sorted(cache.parent.glob("*.flac"), key=lambda p: p.stat().st_mtime)[-1]
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(produced), "-ac", "1", "-ar", str(SR), str(cache)])
        a, _ = sf.read(cache, dtype="float32")
        return a
    except Exception as e:  # fall back to synth
        prj.log.warning(f"mmaudio failed ({e}); using synth sfx")
        return None


def sfx_track(prj: Project, seconds: float) -> None:
    vo = prj.read_json("vo.json")["lines"]
    script = prj.read_json("script.json")["lines"]
    rng = np.random.default_rng(3)
    events = []
    for tl, ln in zip(vo, script):
        kind = (ln.get("sfx") or "").strip().lower()
        if not kind and ln.get("emphasis_word"):
            kind = "impact"
        if not kind or kind == "none":
            continue
        clip = None
        if prj.cfg.get("mmaudio") and kind not in SFX:
            clip = mmaudio_sfx(prj, kind)
        if clip is None:
            clip = SFX.get(kind, sfx_impact)(rng)
        at = tl["start"]
        if ln.get("emphasis_word"):
            for w in tl["words"]:
                if re.sub(r"\W", "", w["w"]).lower() == re.sub(r"\W", "", ln["emphasis_word"]).lower():
                    at = w["s"]
                    break
        if kind == "riser":
            at = max(0.0, at - len(clip) / SR)
        events.append((int(at * SR), clip))
    total = int(seconds * SR)
    block = 60 * SR
    with sf.SoundFile(str(prj.p("sfx.wav")), "w", SR, 1, "PCM_16") as f:
        for b0 in range(0, total, block):
            n = min(block, total - b0)
            buf = np.zeros(n, np.float32)
            for st, clip in events:
                a, b = max(st, b0), min(st + len(clip), b0 + n)
                if a < b:
                    buf[a - b0:b - b0] += clip[a - st:b - st] * 0.55
            f.write(np.clip(buf, -1, 1))


def main(slug: str) -> None:
    prj = Project(slug)
    cfg = prj.cfg
    if prj.p("audio.wav").exists():
        prj.log.info("music: already done, skipping")
        return
    voice = prj.p("voice.wav")
    seconds = duration(voice) + 1.5
    music_bed(prj, seconds)
    sfx_track(prj, seconds)
    vol = float(cfg["music_volume"])
    ratio = 10 ** (float(cfg["duck_db"]) / 20)
    mix = prj.p("mix_raw.wav")
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(voice), "-i", str(prj.p("music_bed.wav")), "-i", str(prj.p("sfx.wav")),
         "-filter_complex",
         f"[0:a]aresample={SR},pan=stereo|c0=c0|c1=c0,asplit=2[v][sc];"
         f"[1:a]volume={vol}[m];"
         f"[m][sc]sidechaincompress=threshold=0.02:ratio={ratio:.1f}:attack=20:release=400[md];"
         f"[2:a]pan=stereo|c0=c0|c1=c0[s];"
         f"[v][md][s]amix=inputs=3:normalize=0:duration=longest[out]",
         "-map", "[out]", "-t", f"{seconds:.2f}", "-ar", str(SR), str(mix)])
    # two-pass loudnorm
    lufs, tp = float(cfg["target_lufs"]), float(cfg["true_peak"])
    res = run([ffmpeg_bin(), "-hide_banner", "-i", str(mix), "-af", f"loudnorm=I={lufs}:TP={tp}:LRA=11:print_format=json",
               "-f", "null", "-"], capture=True)
    m = json.loads(res.stderr[res.stderr.rfind("{"):res.stderr.rfind("}") + 1])
    af = (f"loudnorm=I={lufs}:TP={tp}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
          f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true,"
          f"alimiter=limit={10 ** ((tp - 0.3) / 20):.3f}:level=false")
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(mix), "-af", af, "-ar", str(SR), str(prj.p("audio.wav"))])
    prj.log.info(f"music: audio.wav ready ({seconds / 60:.1f} min)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
