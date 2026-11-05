# OpenToonz in Docker (arm64) and the `remote` backend

AnimationUnlimited renders with OpenToonz. The macOS app is not available on a Linux server, so
`docker/opentoonz/Dockerfile` builds OpenToonz v1.8.0 from source into an arm64 image that also holds
`au`, ffmpeg and Xvfb. `au ... --backend remote` builds the storyboard and voice on your machine, sends the
job folder to a render host, runs this image there, and brings the MP4 back.

Everything below was run on 2026-11-05 on an Apple Silicon Mac (Docker Desktop 29.6.1, native arm64, 10 CPUs,
7.75 GB). No paid API was used.

## 1. Build the image

```
docker buildx build --platform linux/arm64 --load -f services/animation/docker/opentoonz/Dockerfile -t animationunlimited-render:0.3 .
```

Run it from the FilmFusion repo root (the build needs `src/video_studio/animation/`; `Dockerfile.dockerignore` keeps the
context small). Cold build: about 25 minutes (OpenToonz compile, `-j6`). Rebuild after a code change: seconds.

| Measure | Value |
|---|---|
| Platform | linux/arm64 (native, no emulation) |
| `docker image inspect` size | 365 MB |
| `docker images` disk use | 1.4 GB |
| `docker save \| gzip -1` (what goes over the wire) | 362 MB |

What the Dockerfile does, and the five things that did not work as the OpenToonz build guide says:

1. Stage `build`: Ubuntu 24.04 packages from `doc/how_to_build_linux.md`, clone tag `v1.8.0`, build
   `thirdparty/tiff-4.0.3`, `cmake ../sources`, `make`, `make install` to `/opt/opentoonz`.
2. **libtiff `configure` fails on aarch64** ("cannot guess build type"): the 2013 `config.guess`/`config.sub` are replaced
   by the ones from `automake`.
3. **CMake fails on Qt 5.15** (`Attempt to add a custom rule to output ... .lupdate/tnzcore.ts.stamp.rule`): the
   `qt5_create_translation` call (translator-only `lupdate` targets) is turned into a no-op with `sed`.
4. Stage `runtime`: runtime libraries only (list found with `ldd`), Xvfb with Mesa software OpenGL, ffmpeg,
   Liberation fonts, Python 3.12 venv with `au`. `/opt/opentoonz/lib/opentoonz` is on `LD_LIBRARY_PATH`.
5. The "stuff" directory (OpenToonz's data root) is copied to `/root/.config/OpenToonz/stuff` with a `SystemVar.ini`,
   and OpenToonz is run once under `xvfb-run` so it creates the `sandbox` project. That first run exits with code 1 even
   though the script ran; `render.py` therefore checks for the saved `.tnz`, not the exit code.

Environment in the image: `OPENTOONZ_BIN`, `OPENTOONZ_TCOMPOSER`, `OPENTOONZ_STUFF` (read by `render.py`).
`ENTRYPOINT au-entry` runs the command and then `chown -R`s `/work` to the owner of the mounted folder, so the host user
can read and delete the job (the container itself runs as root).

## 2. Prove it: end to end, 2 beats, no paid API

```
python3 docker/opentoonz/make_test_job.py /tmp/au-test-job     # 2 generated PNGs, 2 sine-tone voice clips, a storyboard
docker run --rm --cpus 2 --memory 3g --network none -v /tmp/au-test-job:/work animationunlimited-render:0.2 au render /work --backend opentoonz
```

Output:

```
[2/4] voiceover: 0.1 min (0 cards)
[3/4] animating with opentoonz
   OpenToonz: building 188 frames from 2 images
   tcomposer: rendering scene
[4/4] done: /work/test-render-two-beats.mp4
      thumbnail: /work/thumbnail.png
      upload metadata: /work/youtube.json
real 1m06s   (2 CPUs, 3 GB cap, no network)
```

Checks on the result:

```
$ ffprobe ... test-render-two-beats.mp4
h264  1920x1080  24 fps  188 frames  7.83 s     aac 48 kHz     688349 bytes
$ ls toonz/render | wc -l        -> 188 frames written by tcomposer
```

Frames of `silent.mp4` at 0.5 s, 3.5 s and 5.5 s are three different pictures (camera moves, beat 2 is a different image),
dust particles are visible, and the caption overlay is on the final MP4. `storyboard.json` in this test names images by an
absolute path that does not exist in the container; `cli.localize()` finds them in `work/images/`.

## 3. What was wrong with `render.py` (found only by running OpenToonz)

| # | Symptom | Cause | Fix |
|---|---|---|---|
| 1 | OpenToonz ran at 100 % CPU for 10+ minutes and never saved the scene | `Scene.newLevel` hangs on the second of two names that end in digits (`beat_01`, `beat_02`; `one`/`two`, `beat_01x` work) | level names are `beat_01_lv`, `beat_02_lv` |
| 2 | The video was black (`tcomposer` wrote 188 fully transparent PNGs) | `Level.save(png)` writes the drawings but the scene still points at the default, never-saved `+extras/<name>..tif` | `lv.path = png` after `lv.save(png)` |
| 3 | No Linux binary paths | `render.py` only knew `/Applications/OpenToonz.app/Contents/MacOS/...` | `OPENTOONZ_BIN`, `OPENTOONZ_TCOMPOSER`, `OPENTOONZ_STUFF`; on Linux with no `DISPLAY` both programs run under `xvfb-run -a` |
| 4 | Linux has no macOS fonts | captions and cards listed only `/System/Library/Fonts/...` | Liberation fonts appended to each list |

Things that did work as written: `ImageBuilder` + `Transform`, `Image.load`, particle sprites (`ImageBuilder.add` with small
images), `Scene.setCell`, `Level.setFrame`, `tcomposer scene -o f.png -range 1 N` (names frames `f.0001.png`...).
The `.tnz` now holds absolute level paths (`/work/toonz/levels/...` in the container), so a scene rendered remotely is not
re-openable on another machine as is; the finished video, thumbnail, captions and `youtube.json` are what comes back.

## 4. `--backend remote`

```
au make "topic" --backend remote
au render out/<slug> --backend remote
```

1. Local: director, images, voice, `storyboard.json` (as for any backend). `format.json` is written into the job folder.
2. `ssh HOST mkdir -p $AU_REMOTE_ROOT/<slug>`
3. `rsync -az` the job folder to `HOST:$AU_REMOTE_ROOT/<slug>/` (skips `toonz/`, `*.mp4`, `mix.wav`, `frames.txt`; no `--delete`).
4. `ssh HOST docker run --rm --pull never --name au-render-<slug> --cpus 2 --cpu-shares 256 --memory 3g --pids-limit 512 --network none -v $AU_REMOTE_ROOT/<slug>:/work animationunlimited-render:0.2 au render /work --backend opentoonz --format /work/format.json ...`
5. `rsync -az` back only `*.mp4` (not `silent.mp4`), `thumbnail.png`, `youtube.json`, `captions.srt`; `youtube.json` is rewritten to local paths.

| Variable | Default |
|---|---|
| `AU_REMOTE_HOST` | `HetznerVS` |
| `AU_REMOTE_ROOT` | `/srv/animationunlimited/jobs` |
| `AU_REMOTE_IMAGE` | `animationunlimited-render:0.2` |
| `AU_REMOTE_CPUS` / `AU_REMOTE_MEMORY` | `2` / `3g` |

Why these limits: the host also runs video-studio (4 CPUs, 7.5 GB). `--cpus 2` caps the render at half the CPUs,
`--cpu-shares 256` gives it a quarter of the normal CPU weight so video-studio wins any contention, `--memory 3g` caps
memory (one sample during the 2-beat test showed 0.6 GB), `--network none` means the container joins no Docker network.

Tests: `tests/test_remote.py` (ssh/rsync mocked: order of calls, docker flags, excludes, music, failure, missing file),
`tests/test_core.py` (level names, `lv.path`), `cli.localize`.

## 5. Not solved: disk space for long videos

`tcomposer` writes every frame as a PNG (24 per second) and OpenToonz saves 12 drawings per second as PNG levels. The
test above used flat gradients (about 30 KB per PNG). Real painterly 1080p PNGs are typically 2-3 MB (an estimate, not
measured on a real storyboard), which is roughly 90 MB per second of video: about 11 GB for 2 minutes, about 54 GB for
10 minutes. HetznerVS has 19 GB free. Until frames are rendered and encoded in chunks (render a range, encode it, delete
the PNGs), use the remote backend for videos of about 3 minutes or less on that host.
