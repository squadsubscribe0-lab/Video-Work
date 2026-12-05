"""Build a Kaggle script-kernel folder that clones this repo on a Kaggle GPU machine and runs one phase.

  python kaggle/build_kernel.py --repo owner/name --project <slug> --phase prepare|render --out /tmp/kernel
Then: kaggle kernels push -p /tmp/kernel
Needs KAGGLE_USERNAME in the environment (the GitHub secret).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

RUNNER = r'''
import os, shutil, subprocess, sys, glob
REPO, SLUG, PHASE, REF, SUB = {repo!r}, {slug!r}, {phase!r}, {ref!r}, {sub!r}
def sh(c):
    print("+", c, flush=True)
    subprocess.run(c, shell=True, check=True)
work = "/kaggle/temp/studio" if os.path.isdir("/kaggle/temp") else "/tmp/studio"
shutil.rmtree(work, ignore_errors=True)
sh(f"git clone --depth 1 --branch {{REF}} https://github.com/{{REPO}}.git {{work}}")
os.chdir(os.path.join(work, SUB))
sh("which ffmpeg || (apt-get -qq update && apt-get -qq install -y ffmpeg)")
sh("pip install -q -r requirements.txt")
if PHASE == "prepare":
    sh("pip install -q easyocr")
    sh(f"python -m recap.run --project {{SLUG}} --phase prepare")
else:
    sh("pip install -q chatterbox-tts faster-whisper")
    sh(f"python -m recap.run --project {{SLUG}} --from fetch --to panels")
    sh(f"python -m recap.run --project {{SLUG}} --phase render")
out = "/kaggle/working/output"
os.makedirs(out, exist_ok=True)
p = f"projects/{{SLUG}}"
keep = ["panels.json", "dialogue.json", "brief.txt", "keyframes.json", "keyframes", "contact", "kit", "out", "vo.json", "log.txt"]
for k in keep:
    src = os.path.join(p, k)
    if os.path.isdir(src):
        shutil.copytree(src, os.path.join(out, k), dirs_exist_ok=True)
    elif os.path.exists(src):
        shutil.copy(src, out)
print("DONE", os.listdir(out))
'''


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--phase", required=True, choices=["prepare", "render"])
    ap.add_argument("--ref", default="main")
    ap.add_argument("--subdir", default="")
    ap.add_argument("--suffix", default="", help="optional kernel name suffix (fresh kernel)")
    ap.add_argument("--machine", default="", help="optional Kaggle machine_shape, e.g. NvidiaTeslaT4; empty = any GPU")
    ap.add_argument("--out", default="/tmp/kernel")
    a = ap.parse_args()
    user = os.environ["KAGGLE_USERNAME"]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "run.py").write_text(RUNNER.format(repo=a.repo, slug=a.project, phase=a.phase, ref=a.ref, sub=a.subdir), "utf-8")
    title = (f"recap-{a.project}-{a.phase}" + (f"-{a.suffix}" if a.suffix else ""))[:50]
    meta = {
        "id": f"{user}/{title}", "title": title, "code_file": "run.py", "language": "python",
        "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_internet": True,
"dataset_sources": [], "kernel_sources": [], "competition_sources": [],
    }
    if a.machine.lower() == "cpu":
        meta["enable_gpu"] = False
    elif a.machine:
        meta["machine_shape"] = a.machine
    ds = None
    pj = Path("projects") / a.project / "project.yaml"
    if pj.exists():
        import yaml
        ds = (yaml.safe_load(pj.read_text("utf-8")) or {}).get("kaggle_dataset")
    if ds:
        meta["dataset_sources"] = [ds]
    (out / "kernel-metadata.json").write_text(json.dumps(meta, indent=1), "utf-8")
    print(f"kernel ready: {meta['id']}")


if __name__ == "__main__":
    main()
