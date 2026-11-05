# au-assets — RESULT (2026-11-05)

**Status: asset library + finishing step merged (PR #9, merge fd28e7106bd0ebd563427beef9c0a46658a9c91a). Drive sweep and Storage Box sync are PARTIAL — see "Unverified".**

## Counts per category (files on disk -> distinct by SHA-256)
Library: 4,847 files -> 2,864 distinct (before this lane: 4,064 manifest records; the extra files are the `_unzipped` copy, 3 new assets, 95+6 fonts and the concurrent EDITING_PACK lane's download).

| category | files | distinct |
|---|---|---|
| font | 443 | 191 |
| footage | 439 | 346 |
| image | 2681 | 1185 |
| lut | 57 | 57 |
| lut_preview (thumbnails) | 360 | 360 |
| music | 21 | 17 |
| other (scripts, .moti/.moef, txt) | 527 | 428 |
| overlay | 29 | 18 |
| title_template | 244 | 235 |
| transition | 41 | 24 |
| sfx | 3 | 1 |
| voiceover | 1 | 1 |
| project_template | 1 | 1 |

## Newly found in Drive and downloaded
- `FINAL_ANIMATED_VINTAGE_GRAIN_OVERLAY.mp4` (Drive root, 33 MB) — grain overlay.
- `BUSINESS/Youtube - A.S/template1.mp4` (28 MB), `.../Dark Ambient Hour Meditations ... 192k.mp3` (86 MB; same audio length as the known bed).
- 95 fonts from `MacMini-Backup-2026-10-20/Downloads`, 6 fonts from `ODEA/Upscaled/Backup from MacBookAir`, 6 Pexels stock clips from `ODEA/BRC x CPO/YT Automation [Alan Watts]/.../Visuals` (157 MB).
- 24 fonts are named Trial / Demo / PersonalUse -> `rights="unlicensed"` (indexed, never picked).

## Skipped (listed, not downloaded)
- Not editing assets: WhatsApp message media (~350 files), Alan Watts lecture mp3s (someone else's talks), `WIENGARDENpromo[4kUHD].mp4` (5.4 GB client video), client/personal videos (BoeBoe, Doctorarash, yes_dental, IG story ads, screen recordings), Upscaled inventory .MOV files, Sony A7II camera roll (5.6 GB), product photos.
- Too big to decide alone: `ODEA/Personal/Misc./GO THROUGH AND SORT/JUNK/Youtube/104 432 Hz/*.wav` (~90 GB of long audio, unsorted). Say the word if you want them.
- Never listed/downloaded (off-limits): folders matching QuickLotz/QuickBidz/BuyLotz/QLEVIDENCE, AIWHOLESAIL, Upscaled2026*, MedicalRxLab, JURICRATIC*, "ImageMicro | Quicklotz | ...", `Webshare 1 proxy.txt`. Indexer also refuses any `*proxy*`/`*webshare*` file name.
- `Davinci/` not re-listed (rclone listing hung; Connor's brief says its folders are empty).

## Top picks per format (chosen by tag, seeded by format name)
| format | LUT | overlay | transition | music |
|---|---|---|---|---|
| short_reflection | PGS _ Cinematic Tones 08 | 16mm FILM GRAIN (opacity 0.14, screen) | none (cross-dissolve kept) | dark_meditations.mp3 (1 h ambient bed) |
| long_listicle | PGS _ Cinematic Tones 01 | 16mm FILM GRAIN (0.10, screen) | Film Burn Transition 2 (1.3 s) on beat boundaries | dark_meditations.mp3 |

Rights: 15 music files (Spotify songs + "Take V1/V2" covers) are `unlicensed` and never auto-picked; "Lost in the Echo - Connor O'Dea" is `own`.

## Proof
- `/Volumes/ToshibaODEA/lanes/au-assets/proof.mp4` — 9.96 s, two library images, Cinematic Tones 01 + 16mm grain + Film Burn at the cut (long_listicle assets).
- `/Volumes/ToshibaODEA/lanes/au-assets/proof.jpg` — before (top) / after (bottom) frames at 1 s, 4 s, 5.1 s, 8 s. The grade is clearly visible; grain is subtle at 0.10; the burn at the cut was not visible in the sampled frame.

## Code / PR
- PR #9 `feat/asset-library` -> main, merged as fd28e71. New: `animationunlimited/assets.py` (`au assets scan|list|show`), `animationunlimited/finish.py`, `docs/ASSETS.md`, format `assets` blocks, `--lut/--overlay/--no-finish`, `tests/test_assets.py` (12 tests). Thin hooks in `cli.py`; render.py, motion.py, layers.py, animate.py, docker/ untouched.
- A rebase would have rewritten pushed commits, so origin/main was merged into the branch instead (no force-push).

## Tests
`pytest` excluding `tests/test_planner_registry.py` and `tests/test_planner_session.py` (both fail to import `httpx2`, not installed in this env; unrelated): **168 passed, 1 skipped** on the merge commit. 12 asset tests re-run green at head after the font-rights change.

## Unverified / open
1. **Drive sweep incomplete.** Not listed when this was written: `ODEA-MacMiniM1`, `Upscaled` (inventory, unlikely to hold editing assets). The first whole-Drive recursive listing hit Google's per-minute quota; I re-ran folder by folder, throttled.
2. **Storage Box sync not confirmed.** Pass 1 copied ~19 GB / 4,599 files to `HetznerVS:/mnt/au-storage/assets/` (an earlier upload had already run; no second copy was started while it was alive). Pass 2 (new fonts, stock clips, final `library.json`) was still running at write time; remote `library.json` md5 did not yet match local. The receiver cannot chown (harmless warnings).
3. **Concurrent lane:** another `claude -p` lane is copying Drive folder `1uQamwSYcg0bS...` ("EDITING_PACK", ~2.9 GB so far) into `raw/EDITING_PACK`; my last scan indexed part of it. Re-run `au assets scan` when it finishes.
4. `--backend remote` renders get only the library music pick; LUT/overlay/transition run on local backends only (mux happens on the host).
5. Tags come from file and folder names; no one has judged looks by eye beyond the proof frame. Library overlays have no alpha, so they are blended, not composited.
