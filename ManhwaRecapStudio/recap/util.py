"""Shared helpers: config, paths, logging, ffmpeg."""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent


def deep_merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in (b or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Project:
    """A per-video working folder: projects/<slug>/ (resumable)."""

    def __init__(self, slug: str, root: Path | None = None):
        self.slug = slug
        self.root = Path(root or ROOT)
        self.dir = self.root / "projects" / slug
        self.dir.mkdir(parents=True, exist_ok=True)
        meta_path = self.dir / "project.yaml"
        self.meta: dict[str, Any] = yaml.safe_load(meta_path.read_text("utf-8")) if meta_path.exists() else {}
        base = yaml.safe_load((self.root / "config.yaml").read_text("utf-8"))
        self.cfg: dict[str, Any] = deep_merge(base, self.meta.get("config", {}))
        self.log = get_logger(slug, self.dir / "log.txt")

    # paths
    def p(self, *parts: str) -> Path:
        path = self.dir.joinpath(*parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def asset(self, rel: str) -> Path:
        path = Path(rel)
        return path if path.is_absolute() else self.root / path

    @property
    def fmt(self) -> str:
        return self.meta.get("format", "long")  # short | long

    @property
    def size(self) -> tuple[int, int]:
        return (1080, 1920) if self.fmt == "short" else (1920, 1080)

    def read_json(self, name: str) -> Any:
        return json.loads(self.p(name).read_text("utf-8"))

    def write_json(self, name: str, data: Any) -> Path:
        path = self.p(name)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
        return path


def get_logger(name: str, file: Path) -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        log.setLevel(logging.INFO)
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S")
        fh = logging.FileHandler(file, encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        log.addHandler(fh)
        log.addHandler(sh)
    return log


def run(cmd: list[str], check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, text=True,
                          stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.PIPE if capture else subprocess.DEVNULL)


def ffmpeg_bin() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("ffmpeg not found. Windows: winget install ffmpeg | Linux: apt install ffmpeg")
    return exe


def probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                         check=True, text=True, capture_output=True).stdout
    return json.loads(out)


def duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


@lru_cache(maxsize=1)
def has_nvidia() -> bool:
    try:
        return subprocess.run(["nvidia-smi"], capture_output=True).returncode == 0
    except FileNotFoundError:
        return False


@lru_cache(maxsize=4)
def video_encoder(gpu: str = "auto") -> list[str]:
    """h264_nvenc when it actually works, else libx264 veryfast."""
    if gpu != "off" and has_nvidia():
        test = subprocess.run([ffmpeg_bin(), "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.2",
                               "-c:v", "h264_nvenc", "-f", "null", "-"], capture_output=True)
        if test.returncode == 0:
            return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"]


def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
