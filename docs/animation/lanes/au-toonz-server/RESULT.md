# au-toonz-server RESULT — 2026-11-05

PR: https://github.com/connorodea/AnimationUnlimited/pull/4 (open, NOT merged). Branch `feat/remote-opentoonz`, worktree
`/Volumes/ToshibaODEA/worktrees/AnimationUnlimited/feat-remote-opentoonz`.

| Step | Done? | Notes |
|---|---|---|
| 1. Dockerfile + arm64 build | DONE | OpenToonz v1.8.0 built from source, native arm64. Needed 2 fixes the guide does not mention (libtiff config.guess/sub, Qt5.15 `qt5_create_translation`). |
| 2. Prove OpenToonz backend locally | DONE | 2 beats rendered in the container. 2 real bugs fixed in render.py. Doc: `docs/OPENTOONZ_SERVER.md`. |
| 3. `--backend remote` + tests | DONE (mocked) | ssh/rsync mocked in `tests/test_remote.py`. Never run against HetznerVS. |
| 4. Commits, push, PR | DONE | 6 commits, author noreply form, PR #4 open. |
| 5. HETZNER_DRYRUN.md | DONE | `docs/HETZNER_DRYRUN.md`. Nothing was written to HetznerVS (only read-only ssh: docker info/ps/images/stats/network ls, df, free, uptime, ls -ld /srv). |
| 6. RESULT.md | DONE | this file |

## Numbers
- Image: 365 MB (`docker image inspect`), 1.4 GB on disk (`docker images`), 362 MB over the wire (`docker save | gzip -1`).
- Cold build ~25 min on 10 CPUs; rebuild after a code change seconds.
- Local OpenToonz render proof: **YES**. 2-beat job, `xvfb-run OpenToonz script.toonzscript` then `tcomposer`, then ffmpeg mux.
  Output: `/private/tmp/claude-501/-Users-connorodea-Developer-AnimationUnlimited/f54b10a0-418c-4db2-94d9-4440f6256d86/scratchpad/job3/test-render-two-beats.mp4`
  (H.264 1920x1080 24 fps, 188 frames, 7.83 s, 688,349 bytes; 3 sampled frames differ; dust particles and caption visible). 66 s on 2 CPUs / 3 GB / no network.
  (Scratchpad is temporary; regenerate with `python3 docker/opentoonz/make_test_job.py /tmp/au-test-job` + the docker run in docs.)
- Tests: **126 passed** (13 new: 12 in `tests/test_remote.py`, 1 in `tests/test_core.py`; existing level-name assertion updated).

## Bugs found by running OpenToonz (not by reading docs)
1. `Scene.newLevel` hangs forever on the second digit-ending name (`beat_01`, `beat_02`). Names are now `beat_NN_lv`.
2. `Level.save(png)` does not repoint the scene: tcomposer rendered 188 transparent frames (black video). Fixed with `lv.path = png`.

## Unverified / risks
- `--backend remote` has never touched HetznerVS: ssh quoting, rsync filters, `docker run` under root there, the `au-entry` chown. Only mocks.
- **Disk blocker for long videos**: tcomposer + OpenToonz write PNGs (~36 files per video second). Estimate ~90 MB/s of video at real
  painterly quality (NOT measured; test used flat gradients at ~30 KB per PNG). HetznerVS has 19 GB free => about 3 minutes max. Needs chunked render -> encode -> delete.
- Not run with real generated images, with real TTS, or with captions fonts compared to macOS look (Liberation fonts instead of Didot/Helvetica).
- The `.tnz` saved remotely holds absolute `/work/...` level paths; it is not re-openable elsewhere as is.
- macOS OpenToonz app path untouched by this change but not re-tested.
- Docker Desktop was started for this work (OrbStack is gone from this Mac). A private DOCKER_CONFIG in the scratchpad was used because the global
  `~/.docker/config.json` names a missing `docker-credential-osxkeychain`; the global config was not edited.
