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
The current director caps narration at 75 seconds; long-form template support and the
illustrated director integration must land before a multi-minute pilot is credible.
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
