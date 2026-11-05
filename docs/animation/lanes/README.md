# Lane records

Prompts and results of the detached build runs that produced this repo (Nov 2026).
Raw run logs stay on the build disk (`/Volumes/ToshibaODEA/lanes/`) and are not committed.

| Lane | What it did |
|---|---|
| animationunlimited | Repeatable formats: presets, phrase captions, quote/chapter cards, particles, music, batch + ideas (PR #1) |
| au-toonz-server | OpenToonz arm64 Docker image, real OpenToonz render, `--backend remote` (PR #4) |
| au-openai | OpenAI provider for director + images, first paid test video (PR #5) |
| au-run2 | Storage Box wiring, beat-length fix, AI-chosen topic rendered on HetznerVS (in progress) |
| au-watch | 30-minute local watcher with Mac notifications |

Server state (HetznerVS, 2026-11-05): image `animationunlimited-render:0.1`; jobs on 100 GB volume
`au-scratch` (/mnt/au-scratch); Storage Box BX11 `u710657` mounted at /mnt/au-storage (assets/, videos/).
