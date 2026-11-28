# Offline director release pilot

On the exact combined candidate (#341), with the repository dependencies already installed:

```bash
uv run --offline python scripts/director_offline_pilot.py var/director-pilot-01
uv run --offline pytest tests/test_director_offline_pilot.py -q
VS_GATE_REMOTE=0 scripts/gate.sh
```

The first command runs only the existing real-FFmpeg director fixture test with scripted
model replies, generated stock images and tone audio. It requires a fresh output directory.
It retains the fixture job, JUnit report, measured ffprobe data, strict video/audio decode
result and export hashes in `evidence.json`, but only if the test passed (not skipped) and
all 15 stages and all six canonical export attestations agree. No API keys, paid calls,
remote gate or publication are needed. The test uses synthetic media, not spoken narration.

This is a short portrait director integration proof, not a multi-minute 16:9 VS-15
benchmark, actual fact verification, human quality approval, or production readiness.
The default short templates still cap narration at 75 seconds. The candidate now supports
an opt-in `Template.director_max_narration_s` (75–180 seconds) at the brief/outline stages,
only when an explicit existing plan budget is supplied. The tail and potential four-second
sources card are reserved before planning. No built-in template opts in yet. This is not
full long-form support: script/shot prompts, illustrated media integration, render evidence,
plan entitlement and quota verification remain required before a multi-minute pilot is credible.
Do not post a local-gate status on the strength of this command alone.

## Verification of the collector (not the director)

On code commit `5454301d93968395a2272c43abb9dad4c5ef1950`, the two
GitHub-readback Python files matched Git blob hashes
`813bf32dbe9e3a9cd8a7e459734a5acfc5137afb` and
`590c975fd0d87ef50c860e70b9e6f017da33cf57`. Standalone pytest without the
repository conftest: 9 passed in 0.04s. The collector also probed and strictly decoded
an actual synthetic MP4 (not produced by the director), with simulated stage and hash
metadata; changing a caption after binding was rejected. Reproduce the synthetic media:

```bash
ffmpeg -hide_banner -loglevel error -y -f lavfi -i color=c=blue:size=1080x1920:rate=30 \\
  -f lavfi -i sine=frequency=440:sample_rate=48000 -t 10 -c:v libx264 \\
  -preset ultrafast -threads 2 -pix_fmt yuv420p -c:a aac fixture.mp4
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,duration,r_frame_rate:format=duration \\
  -of json fixture.mp4
ffmpeg -v error -xerror -i fixture.mp4 -map 0:v:0 -map 0:a:0 -f null -
```

Measured: 1080×1920, H.264/AAC, 30 fps, both streams and container 10.000 s;
SHA-256 `c8570f467b8658419a68eb34b25a4fe654188029978e933289f7299833f73440`.
This is not a passing full fixture report. The complete test and local gate are still
unexecuted because the isolated environment cannot resolve github.com for checkout.


## Duration planning verification (not an extended video render)

At candidate code head `5710d0ff82e50d00258085d9122bad63a0f4bb3b`, standalone pytest of the exact
GitHub-readback `duration.py` and `test_director_duration.py` passed 15 tests in 0.06 s
(blob SHAs `915a6203d9cf6f700ad0e64b1680c05920cdfb46` and
`749278dd7ebf55760857ce2c3f7362911c6e8a0d`). The tests include 5,310
budget/template combinations (including infeasible budgets), short prompt preservation,
and feasible extended beat counts. No provider calls or render were made in this iteration.
The two added repository gate tests and updated ten-second runner fixture remain unexecuted.

Reproduce on the checkout with installed dependencies:

```bash
uv run --offline pytest tests/test_director_duration.py tests/test_director_gates.py tests/test_director_runner.py -q
```

The full repository gate and offline director pilot remain blocked in the isolated
environment. The extended ceiling is a bounded planning capability, not a commercial
plan change or permission to run a longer production job.

## Extended narration-to-shot feasibility

For an opt-in brief over 75 seconds, the script and verified-script gates reject a line
that cannot fit the existing 1.2–5 second estimated shot limits, or a script requiring
more than the existing 60-shot schema. The shot writer receives the feasible per-line
count ranges and total cap; estimated durations use spoken rather than caption words.
The default short prompts and estimate path are unchanged. This is a planning constraint,
not a reference-profile pace target, an entitlement change, or evidence of a long-form render.

```bash
uv run --offline pytest tests/test_director_pacing.py tests/test_director_gates.py -q
```

The actual timing stage still checks measured voice and shot timings. VS-15 illustration
integration, reference-profile-driven pacing and end-to-end render verification remain open.

Standalone verification at code head `df4c2883044751ebf25ecf83890d7fd8bce77d00`:
12 tests passed in 0.07 s on Python 3.13.5, using exact GitHub-readback blobs
`cc11d3e788054e59cd0e19996cb187637ef67c26` and `61c949b9316034c25a1fb3df96686cb5ec844862`
without repository conftest. The tests compare 6,000 word/shot-count combinations and
check a feasible 450-word, nominal 180-second script budget. No director job or media
was rendered. The three added repository seam tests and full gate remain unexecuted:
direct GitHub checkout again failed DNS; Docker and Celery are not installed here.

## Sparse ASR caption boundary regression

Code head `ee24e5e58bbcf1514a25d7aceec2190c23639e94` preserves all display
phrases and their order when rounded word indices produce the same timestamp or
insufficient display time. The estimated-caption path is unchanged; the existing
timing gate still rejects genuinely too-short cues. This prevents a false overlap
at a collapsed boundary but does not prove the recognized words, caption
legibility, or narration quality.

Standalone pytest (Python 3.13.5, no repository conftest): 8 passed in 0.06 s,
including 2,002 ordered timestamp combinations. The two exact GitHub-readback
blobs matched `git hash-object`:
`a135b61d590c3f6b6f9bd276fd5ec7b4e6a6b3d1` (helper) and
`2611d30a222b472391ef9e3b2a22458c9110e7f1` (tests).
The new actual timing-module seam regression has not run. No new render was
produced. Checkout remains blocked by GitHub DNS resolution; Celery, Docker and
Ruff are unavailable. On the full dependency-installed candidate:

```bash
uv run --offline pytest tests/test_director_caption_schedule.py tests/test_director_gates.py -q
uv run --offline python scripts/director_offline_pilot.py var/director-pilot-01
VS_GATE_REMOTE=0 scripts/gate.sh
```
