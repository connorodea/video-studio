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
