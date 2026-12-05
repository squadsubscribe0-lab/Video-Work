"""Stage 6 - voice-over.

Engines (all open source on GitHub):
  chatterbox : resemble-ai/chatterbox (MIT) - expressive English, emotion control, GPU recommended
  kokoro : thewh1teagle/kokoro-onnx  (Kokoro-82M, local, English/Hindi)
  edge   : rany2/edge-tts            (Microsoft neural voices, needs internet; English/Hindi/Urdu, real word timings)
  own    : the user's recording projects/<slug>/own_voice.wav aligned with SYSTRAN/faster-whisper
Writes vo/0001.wav..., voice.wav (48 kHz mono) and vo.json with per-word timings.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

from .util import ROOT, Project, ffmpeg_bin, has_nvidia, run

SR = 48000
KOKORO_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")


def resample(audio: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return audio.astype(np.float32)
    x = np.linspace(0, len(audio), int(len(audio) * SR / sr), endpoint=False)
    return np.interp(x, np.arange(len(audio)), audio).astype(np.float32)


def trim_silence(a: np.ndarray, thr: float = 0.01) -> np.ndarray:
    idx = np.where(np.abs(a) > thr)[0]
    if len(idx) == 0:
        return a
    return a[max(0, idx[0] - int(0.03 * SR)): idx[-1] + int(0.08 * SR)]


def stretch(audio: np.ndarray, speed: float) -> np.ndarray:
    """Change speaking rate without changing pitch (ffmpeg atempo)."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        a, b = Path(td) / "a.wav", Path(td) / "b.wav"
        sf.write(a, audio, SR)
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(a), "-af", f"atempo={speed:.3f}", str(b)])
        out, _ = sf.read(b, dtype="float32")
    return out


def estimate_words(text: str, dur: float) -> list[dict]:
    words = text.split()
    weights = np.array([len(re.sub(r"\W", "", w)) + 2 for w in words], float)
    edges = np.concatenate([[0], np.cumsum(weights)]) / weights.sum() * dur
    return [{"w": w, "s": float(edges[i]), "e": float(edges[i + 1])} for i, w in enumerate(words)]


def ensure_kokoro() -> Path:
    mdir = ROOT / "models"
    mdir.mkdir(exist_ok=True)
    for f in KOKORO_FILES:
        if not (mdir / f).exists():
            print(f"downloading {f} ...")
            urllib.request.urlretrieve(KOKORO_URL + f, mdir / f)
    return mdir


class KokoroTTS:
    def __init__(self, cfg: dict):
        from kokoro_onnx import Kokoro
        mdir = ensure_kokoro()
        self.k = Kokoro(str(mdir / KOKORO_FILES[0]), str(mdir / KOKORO_FILES[1]))
        self.voice, self.speed = cfg["voice"], float(cfg["speed"])
        self.lang = {"en": "en-us", "hi": "hi"}.get(cfg["language"], "en-us")

    def say(self, text: str) -> tuple[np.ndarray, list[dict]]:
        samples, sr = self.k.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
        audio = trim_silence(resample(np.asarray(samples), sr))
        return audio, estimate_words(text, len(audio) / SR)


class ChatterboxTTS:
    """Expressive English voice. 'exaggeration' raises emotion; lower cfg_weight = smoother, faster delivery.
    Optional voice_ref (a 10 s clean WAV) clones that voice."""

    def __init__(self, cfg: dict):
        import torch
        from chatterbox.tts import ChatterboxTTS as CB
        dev = "cuda" if torch.cuda.is_available() and cfg["gpu"] != "off" else "cpu"
        self.m = CB.from_pretrained(device=dev)
        c = cfg.get("chatterbox", {})
        self.exag = float(c.get("exaggeration", 0.6))
        self.cfgw = float(c.get("cfg_weight", 0.4))
        self.temp = float(c.get("temperature", 0.8))
        self.speed = float(c.get("speed", 1.0))
        self.gap = float(c.get("sentence_gap", 0.18))
        ref = c.get("voice_ref")
        self.ref = str(ROOT / ref) if ref and (ROOT / ref).exists() else None

    def say(self, text: str, emotion: float | None = None) -> tuple[np.ndarray, list[dict]]:
        import torch
        parts = [p for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()] or [text]
        chunks, buf = [], ""
        for p in parts:  # keep each call under ~35 words so the model stays stable
            if buf and len((buf + " " + p).split()) > 35:
                chunks.append(buf)
                buf = p
            else:
                buf = (buf + " " + p).strip()
        if buf:
            chunks.append(buf)
        out = []
        for c in chunks:
            kw = dict(exaggeration=emotion if emotion is not None else self.exag, cfg_weight=self.cfgw,
                      temperature=self.temp)
            if self.ref:
                kw["audio_prompt_path"] = self.ref
            with torch.inference_mode():
                wav = self.m.generate(c, **kw)
            a = trim_silence(resample(wav.squeeze().cpu().numpy(), self.m.sr))
            out += [a, np.zeros(int(self.gap * SR), np.float32)]
        audio = np.concatenate(out[:-1])
        if abs(self.speed - 1.0) > 0.01:
            audio = stretch(audio, self.speed)
        return audio, estimate_words(text, len(audio) / SR)


class EdgeTTS:
    def __init__(self, cfg: dict, tmp: Path):
        import edge_tts  # noqa: F401
        self.voice = cfg["edge_voice"][cfg["language"]]
        pct = round((float(cfg["speed"]) - 1) * 100)
        self.rate = f"{pct:+d}%"
        self.tmp = tmp

    async def _say(self, text: str) -> tuple[bytes, list[dict]]:
        import edge_tts
        try:
            com = edge_tts.Communicate(text, self.voice, rate=self.rate, boundary="WordBoundary")
        except TypeError:  # older edge-tts
            com = edge_tts.Communicate(text, self.voice, rate=self.rate)
        audio, words = bytearray(), []
        async for chunk in com.stream():
            if chunk["type"] == "audio":
                audio += chunk["data"]
            elif chunk["type"] == "WordBoundary":
                s = chunk["offset"] / 1e7
                words.append({"w": chunk["text"], "s": s, "e": s + chunk["duration"] / 1e7})
        return bytes(audio), words

    def say(self, text: str) -> tuple[np.ndarray, list[dict]]:
        for attempt in range(4):
            try:
                mp3, words = asyncio.run(self._say(text))
                break
            except Exception:  # network hiccup - retry
                if attempt == 3:
                    raise
        mp3_path, wav_path = self.tmp / "edge.mp3", self.tmp / "edge.wav"
        mp3_path.write_bytes(mp3)
        run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(mp3_path), "-ac", "1", "-ar", str(SR), str(wav_path)])
        audio, _ = sf.read(wav_path, dtype="float32")
        if not words:
            words = estimate_words(text, len(audio) / SR)
        return audio, words


_WHISPER = None


def align_words(text: str, audio: np.ndarray, words: list[dict]) -> list[dict]:
    """Replace estimated word times with faster-whisper timestamps when available (better caption sync)."""
    global _WHISPER
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return words
    if _WHISPER is None:
        _WHISPER = WhisperModel("base.en", device="cuda" if has_nvidia() else "cpu",
                                compute_type="float16" if has_nvidia() else "int8")
    a16 = audio[::3].astype(np.float32)  # 48k -> 16k
    segs, _ = _WHISPER.transcribe(a16, word_timestamps=True, language="en", beam_size=1)
    heard = [(w.start, w.end) for sg in segs for w in sg.words]
    script = text.split()
    if not heard or abs(len(heard) - len(script)) > max(2, len(script) // 5):
        return words  # transcription disagrees too much - keep estimate
    idx = np.linspace(0, len(heard) - 1, len(script)).round().astype(int)
    return [{"w": w, "s": float(heard[i][0]), "e": float(heard[i][1])} for w, i in zip(script, idx)]


def own_voice(prj: Project, lines: list[dict]) -> list[dict]:
    """Align the user's single recording to script lines using faster-whisper word timestamps."""
    from faster_whisper import WhisperModel
    src = prj.p("own_voice.wav")
    wav = prj.p("voice.wav")
    run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(src), "-ac", "1", "-ar", str(SR), str(wav)])
    model = WhisperModel("small", device="cuda" if has_nvidia() else "cpu",
                         compute_type="float16" if has_nvidia() else "int8")
    segs, _ = model.transcribe(str(wav), word_timestamps=True, language=prj.cfg["language"])
    heard = [{"w": w.word.strip(), "s": w.start, "e": w.end} for s in segs for w in s.words]
    out, k = [], 0
    for i, ln in enumerate(lines):
        n = len(ln["line"].split())
        chunk = heard[k:k + n] or heard[-1:]
        k += n
        words = [{"w": w, "s": c["s"], "e": c["e"]} for w, c in zip(ln["line"].split(), chunk + chunk[-1:] * n)]
        out.append({"i": i, "start": chunk[0]["s"], "end": chunk[-1]["e"], "words": words})
    return out


def shard_lines(lines: list[dict], k: int, n: int) -> range:
    """Contiguous slice k of n, balanced by word count."""
    words = np.cumsum([len(l["line"].split()) for l in lines])
    total = words[-1]
    lo = int(np.searchsorted(words, total * k / n, side="right")) if k else 0
    hi = int(np.searchsorted(words, total * (k + 1) / n, side="right")) if k + 1 < n else len(lines)
    return range(lo, hi)


def main(slug: str, shard: int | None = None, of: int = 1) -> None:
    prj = Project(slug)
    cfg = prj.cfg
    if shard is None and prj.p("vo.json").exists() and prj.p("voice.wav").exists():
        prj.log.info("tts: already done, skipping")
        return
    script = prj.read_json("script.json")
    lines = script["lines"]
    engine = cfg["voice_engine"]
    if engine == "auto":
        engine = "chatterbox" if cfg["language"] == "en" else "edge"
    if engine == "own":
        timeline = own_voice(prj, lines)
        prj.write_json("vo.json", {"engine": "own", "lines": timeline})
        return
    vdir = prj.dir / "vo"
    vdir.mkdir(exist_ok=True)
    tts = None

    def engine_obj():
        nonlocal tts
        if tts is None:
            try:
                tts = {"kokoro": lambda: KokoroTTS(cfg), "chatterbox": lambda: ChatterboxTTS(cfg),
                       "edge": lambda: EdgeTTS(cfg, vdir)}[engine]()
            except Exception as e:
                prj.log.warning(f"tts: {engine} failed to start ({e}); falling back to kokoro")
                tts = KokoroTTS(cfg)
        return tts

    def synth(i: int, ln: dict) -> None:
        clip, meta = vdir / f"{i + 1:04d}.wav", vdir / f"{i + 1:04d}.json"
        if clip.exists() and meta.exists():
            return
        eng = engine_obj()
        if isinstance(eng, ChatterboxTTS):
            audio, words = eng.say(ln["line"], ln.get("emotion"))
        else:
            audio, words = eng.say(ln["line"])
        words = align_words(ln["line"], audio, words)
        sf.write(clip, audio, SR)
        meta.write_text(json.dumps(words, ensure_ascii=False), "utf-8")

    if shard is not None:  # only make this shard's clips, no assembly
        rng = shard_lines(lines, shard, of)
        prj.log.info(f"tts: shard {shard}/{of} -> lines {rng.start + 1}-{rng.stop}")
        for n, i in enumerate(rng, 1):
            synth(i, lines[i])
            if n % 10 == 0:
                prj.log.info(f"tts: shard {shard}: {n}/{len(rng)} lines")
        return
    gap = np.zeros(int(float(cfg["pause_s"]) * SR), np.float32)
    timeline, t = [], 0.0
    master = sf.SoundFile(str(prj.p("voice_tmp.wav")), "w", SR, 1, "PCM_16")
    for i, ln in enumerate(lines):
        clip = vdir / f"{i + 1:04d}.wav"
        meta = vdir / f"{i + 1:04d}.json"
        synth(i, ln)
        audio, _ = sf.read(clip, dtype="float32")
        words = json.loads(meta.read_text("utf-8"))
        dur = len(audio) / SR
        timeline.append({"i": i, "start": t, "end": t + dur,
                         "words": [{"w": w["w"], "s": t + w["s"], "e": t + w["e"]} for w in words]})
        master.write(audio)
        master.write(gap)
        t += dur + len(gap) / SR
        if (i + 1) % 25 == 0:
            prj.log.info(f"tts: {i + 1}/{len(lines)} lines, {t / 60:.1f} min")
    master.close()
    prj.p("voice_tmp.wav").replace(prj.p("voice.wav"))
    prj.write_json("vo.json", {"engine": engine, "lines": timeline})
    prj.log.info(f"tts: {len(lines)} lines, {t / 60:.1f} min of voice ({engine})")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--shard", type=int)
    ap.add_argument("--of", type=int, default=1)
    a = ap.parse_args()
    main(a.project, a.shard, a.of)
