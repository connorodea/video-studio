# Asset library

Editing assets (LUTs, overlays, transitions, music, fonts, title templates) live under one root,
indexed by `library.json` (SHA-256 dedupe). Root: `$AU_ASSETS`, else
`/Volumes/ToshibaODEA/AnimationUnlimited-assets`, else `/mnt/au-storage/assets` (render host).

    au assets scan [ROOT]                        # (re)index; unchanged files keep their hash
    au assets list --category lut --tag cinematic
    au assets show "Cinematic Tones 01"

Each entry: id (sha256), category, tags, duration, size, fps, has_alpha, rights, all duplicate paths.
`rights = "unlicensed"` (Spotify songs, "Take V1" covers) is never picked by `assets.pick`.

## In renders

A format's `assets` block names tags, never paths (`finish.py`):

    "assets": {"lut": ["cinematic"], "overlay": ["grain"], "overlay_opacity": 0.14,
               "overlay_mode": "screen", "transition": ["film-burn"], "music": ["bed", "ambient"]}

`au make|render|batch` grade the silent video (`lut3d`), screen-blend the looped overlay (library
overlays have no alpha), centre a transition clip on each beat boundary (cross-dissolve stays when no
clip matches) and, without `--music`, use the library's bed. Flags: `--lut`, `--overlay`, `--no-finish`.
The choice is seeded by the format name and written to `work/finish.json`.
Not applied on `--backend remote` (the mux runs on the host); only the music pick is.
