# Decisions

| Date | Decision | Why |
|---|---|---|
| 2026-10-21 | Private repo `connorodea/video-studio`; GitHub Actions disabled; `scripts/gate.sh` is the merge bar | `connorodea/FilmFusion` is an unrelated public repo; Actions cost |
| 2026-10-21 | GPL components (FFmpeg, eSpeak NG, Kokoro/phonemizer) run only as separate processes | Keep `video_studio` under its own license |
| 2026-10-21 | Tracking in `tracker/status.json`; Linear sync on hold | Only Linear team (UPS) feeds the Juricratic sheet |
| 2026-10-22 | Billing: Stripe **test mode** in a **new dedicated Video Studio Stripe account**, driven by the Stripe CLI | Keep AIWholesail's Stripe data separate; CLI-first |
| 2026-10-22 | Publishing: **YouTube Shorts and regular YouTube videos** first, via the official Data API v3 | Shorts = vertical <=180 s; landscape exports = regular videos |
| 2026-10-22 | YouTube OAuth client lives in existing GCP project `ai-youtube-441617` | New project blocked by the 25-project quota |
| 2026-10-22 | YouTube tokens stay on the user's machine (`~/.config/video-studio/youtube_token.json`, 0600); publishing runs from the CLI | No Google tokens stored server-side |
| 2026-10-22 | Plan prices (Stripe test mode): **Pro $29/month, Business $99/month** (`scripts/stripe_setup.sh --pro-cents 2900 --business-cents 9900`) | Connor chose the recommended entry/team spread; changeable by creating new prices under the same lookup keys |
| 2026-11-26 | Long-form 16:9 (VS-15-002/003) is available on **Pro and Business only**; Free stays 9:16 shorts | Free's whole month is 300 s, less than one long-form video. Decided by Claude at Connor's request; changeable |
| 2026-11-26 | Long-form max length: **Pro 720 s (12 min), Business 1200 s (20 min)**. 9:16 limits (60 / 180 / 600 s) are unchanged | Faceless explainer references run 9 to 20 min (the reference behind VS-15 is 19:55), and 8+ min unlocks mid-roll ads. Pro's 6,000 s/month still allows about 8 long videos for $29. Decided by Claude at Connor's request |
| 2026-11-26 | Long-form renders count **1x their output seconds** against `monthly_render_seconds`, like every other job | One rule users can predict. Long-form cost is mostly model/TTS spend, which the per-job cap below controls, not render time. Decided by Claude at Connor's request |
| 2026-11-26 | **Per-job cost cap** on variable provider spend (script + illustration model calls + TTS + images): **$2.00 default**, **$8.00 when paid image providers are opted in (Business only)**; operator-configurable. The job reserves its estimate before starting, fails closed with a user-facing reason if the estimate is over the cap, and stops if actual spend reaches it | Pro earns about $3.60 per long video ($29 / ~8). The free doodle style costs about $0.30 of Haiku calls per 10-min video, so $2 leaves headroom without risking margin. Decided by Claude at Connor's request |
| 2026-11-26 | The illustrated-explainer template declares its own duration range (60 to 1200 s), superseding the anim `FORMAT` 90 to 240 s for that template only; long-form render timeout = min(3600 s, 900 s + 2 x video seconds) | Keeps the animation pipeline's limits untouched while letting 20-min jobs finish. Decided by Claude at Connor's request |
