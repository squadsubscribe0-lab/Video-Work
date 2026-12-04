"""Stage 1 - chapter downloader.

Sources, in order, for each chapter in project.yaml:
  1. a local folder  (chapter "dir:", or projects/<slug>/input/<chapter>/, or a Kaggle dataset)
  2. an official free chapter URL (WEBTOON, Tapas, or any page that lists the images)

This never bypasses paywalls, logins, coin-locked episodes or bot challenges.
If a page is blocked it stops and asks for the images to be dropped in a folder instead.
"""
from __future__ import annotations

import argparse
import re
import shutil
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .util import Project

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")
BLOCK_SIGNS = ("just a moment", "cf-challenge", "captcha", "verify you are human", "please log in",
               "sign in to continue", "coin", "unlock this episode", "purchase this episode")


class Blocked(RuntimeError):
    pass


def _local_images(folder: Path) -> list[Path]:
    return sorted([p for p in folder.rglob("*") if p.suffix.lower() in IMG_EXT],
                  key=lambda p: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(p))])


def _candidates_from_html(html: str, base: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    # WEBTOON viewer
    box = soup.select("#_imageList img") or soup.select(".viewer_img img")
    # Tapas viewer
    box = box or soup.select("article.viewer__body img, .js-episode-article img, .ep-epub-contents img")
    imgs = box or soup.find_all("img")
    urls = []
    for img in imgs:
        src = img.get("data-url") or img.get("data-src") or img.get("data-original") or img.get("src") or ""
        src = src.strip()
        if not src or src.startswith("data:"):
            continue
        url = urljoin(base, src)
        low = url.lower()
        if any(k in low for k in ("logo", "icon", "avatar", "banner", "thumb", "sprite", "/ads/")):
            continue
        urls.append(url)
    seen, ordered = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            ordered.append(u)
    return ordered


def _check_blocked(resp: requests.Response, text: str) -> None:
    low = text[:20000].lower()
    if resp.status_code in (401, 402, 403, 429, 503) or any(s in low for s in BLOCK_SIGNS):
        raise Blocked(f"{resp.url} returned {resp.status_code} / looks gated")


def _playwright_html(url: str) -> str:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return ""
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(user_agent=UA)
        page.goto(url, wait_until="networkidle", timeout=60000)
        for _ in range(40):  # scroll to trigger lazy loading
            page.mouse.wheel(0, 4000)
            page.wait_for_timeout(150)
        html = page.content()
        browser.close()
    return html


def fetch_gallery_dl(url: str, out: Path, log) -> int:
    """Primary downloader: mikf/gallery-dl (GitHub) - handles WEBTOON, Tapas and many official sites.
    Runs without cookies or logins, so only free public chapters come down."""
    import subprocess
    import sys
    tmp = out.parent / (out.name + "_gdl")
    shutil.rmtree(tmp, ignore_errors=True)
    cmd = [sys.executable, "-m", "gallery_dl", "--no-mtime", "-D", str(tmp), "-f", "{num:>04}.{extension}", url]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        log.info(f"gallery-dl unavailable: {e}")
        return 0
    imgs = _local_images(tmp) if tmp.exists() else []
    if res.returncode != 0 or not imgs:
        log.info(f"gallery-dl got nothing ({res.stderr.strip()[-200:]}), falling back")
        shutil.rmtree(tmp, ignore_errors=True)
        return 0
    out.mkdir(parents=True, exist_ok=True)
    for i, p in enumerate(imgs, 1):
        shutil.move(str(p), out / f"{i:04d}{p.suffix.lower()}")
    shutil.rmtree(tmp, ignore_errors=True)
    return len(imgs)


def fetch_url(url: str, out: Path, log) -> int:
    n = fetch_gallery_dl(url, out, log)
    if n:
        return n
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": url, "Accept-Language": "en-US,en;q=0.9"})
    resp = s.get(url, timeout=30)
    _check_blocked(resp, resp.text)
    urls = _candidates_from_html(resp.text, url)
    if len(urls) < 3:
        log.info("few images in static HTML, trying a headless browser")
        html = _playwright_html(url)
        if html:
            _check_blocked(resp, html)
            urls = _candidates_from_html(html, url)
    if not urls:
        raise Blocked(f"no chapter images found on {url}")
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for u in urls:
        r = s.get(u, timeout=60, headers={"Referer": url})
        if r.status_code != 200 or len(r.content) < 8000:
            continue
        ctype = r.headers.get("content-type", "")
        if "image" not in ctype and not u.lower().split("?")[0].endswith(IMG_EXT):
            continue
        n += 1
        ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
        (out / f"{n:04d}{ext}").write_bytes(r.content)
        time.sleep(0.15)  # be polite
    if n == 0:
        raise Blocked(f"images on {url} could not be downloaded")
    return n


def find_local(prj: Project, ch: dict) -> Path | None:
    name = ch["name"]
    options = []
    if ch.get("dir"):
        options.append(prj.asset(ch["dir"]) if not Path(ch["dir"]).is_absolute() else Path(ch["dir"]))
    options.append(prj.dir / "input" / name)
    ds = prj.meta.get("kaggle_dataset")
    if ds:
        dsname = ds.split("/")[-1]
        options += [Path("/kaggle/input") / dsname / name, Path("/kaggle/input/datasets") / ds / name]
    for opt in options:
        if opt.exists() and _local_images(opt):
            return opt
    return None


def main(slug: str) -> None:
    prj = Project(slug)
    chapters = prj.meta.get("chapters", [])
    if not chapters:
        raise SystemExit("project.yaml has no chapters")
    for ch in chapters:
        out = prj.dir / "chapters" / ch["name"]
        if out.exists() and _local_images(out):
            prj.log.info(f"fetch: {ch['name']} already present, skipping")
            continue
        local = find_local(prj, ch)
        if local:
            out.mkdir(parents=True, exist_ok=True)
            for i, src in enumerate(_local_images(local), 1):
                shutil.copy(src, out / f"{i:04d}{src.suffix.lower()}")
            prj.log.info(f"fetch: {ch['name']} copied from {local}")
            continue
        if not ch.get("url"):
            raise SystemExit(f"{ch['name']}: no url and no local images")
        try:
            n = fetch_url(ch["url"], out, prj.log)
            prj.log.info(f"fetch: {ch['name']} downloaded {n} images")
        except Blocked as e:
            shutil.rmtree(out, ignore_errors=True)
            raise SystemExit(
                f"BLOCKED: {e}\nThis tool does not get around paywalls, logins or bot checks. "
                f"Put this chapter's images in projects/{slug}/input/{ch['name']}/ "
                f"(or a Kaggle dataset set as kaggle_dataset in project.yaml) and run again.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    main(ap.parse_args().project)
