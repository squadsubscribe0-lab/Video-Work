# Manhwa Recap Studio

Official free chapters → panels → script → expressive AI voice → edited recap video (60 s Short or ~1 hour), fully online on **GitHub Actions** (samples/Shorts) and **Kaggle T4 GPU** (long videos). Output goes to a GitHub artifact and, optionally, your Google Drive.

Built on open-source tools: gallery-dl (download), OpenCV (panel cutting), EasyOCR (dialogue), Chatterbox / Kokoro / edge-tts (voice), faster-whisper (word timing), ffmpeg (edit/encode). MMAudio SFX is optional and **off by default** (its weights are non-commercial).

## How a video is made

1. `projects/<slug>/project.yaml` lists the series and the episode links (official, free).
2. **prepare** run → panels + OCR text + ~30 keyframes (artifact `prepare-<slug>`).
3. Claude reads `brief.txt` + keyframes and writes `projects/<slug>/script.json`.
4. **render** run → voice, music, edit, upload kit, QA (artifact `video-<slug>`, plus Drive).

Run a step: **Actions → Recap video → Run workflow** → project, phase, runner.

## One-time setup

| Secret (repo → Settings → Secrets and variables → Actions) | What it is | Needed for |
|---|---|---|
| `KAGGLE_USERNAME` + `KAGGLE_API_TOKEN` (or legacy `KAGGLE_KEY`) | kaggle.com → Settings → API → *Generate New Token* (or *Create Legacy API Key*, which downloads kaggle.json with username + key). The Kaggle account must be phone-verified for GPU + internet. | 1-hour videos on GPU |
| `RCLONE_CONF` | On your PC: install rclone, run `rclone config` → new remote named **gdrive** → type *drive* → finish login in the browser. Then copy the whole text of `rclone config file`'s file into the secret. | Auto-copy to Google Drive |

Never paste these keys into a chat.

## Local (optional, Windows)

```
setup.bat
python -m recap.selftest
python -m recap.run --project barbarian-sample --phase all
```

## script.json format

```json
{
  "title": "...", "hook_title": "HE WOKE UP INSIDE THE GAME",
  "titles": ["option 1", "option 2", "option 3"],
  "description": "...", "tags": ["manhwa recap", "..."],
  "thumbnail": {"prompt": "...", "left_text": "LVL 1", "right_text": "BARBARIAN KING", "tag": "#FULL"},
  "chapters": [{"line": 40, "title": "The First Dungeon"}],
  "lines": [{"line": "...", "panel_ids": [12, 13], "emphasis_word": "inside", "sfx": "impact", "emotion": 0.8}]
}
```

## Channel safety

- Use official free chapters only. The fetcher never gets around paywalls, logins or bot checks; if a page is gated it stops and asks for images in `projects/<slug>/input/<chapter>/` or a Kaggle dataset.
- Credit the series, author and platform in every video (done automatically in the credit line + description).
- Copyrighted panels can still get claims. Real commentary and editing lower the risk but don't remove it.
- Mass-produced, template-like uploads can be demonetised under YouTube's reused/inauthentic content rules; keep real narration and vary hooks and structure.
