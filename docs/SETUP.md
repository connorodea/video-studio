# Setup: real voice and footage

A video needs two things from a real service: a voice to narrate it and footage behind it. Add the keys below to
`.env` and the server makes real videos. Nothing else is needed before the first video.

If a server has no voice key, or no footage key, a video is refused with this sentence: "Add a Fish Audio or Deepgram voice key and a footage key to make real videos: see docs/SETUP.md". The refusal exists so that no video ever comes out with the robot voice or on plain backgrounds.

## Which key does what

Each setting (`VS_SCRIPT_PROVIDER`, `VS_MEDIA_PROVIDER`, `VS_TTS_PROVIDER`) starts at `auto`. Auto picks the first
line that matches your keys. An explicit value always wins.

| What | Set this key | Used when | Explicit value |
|---|---|---|---|
| Script | `VS_OPENROUTER_API_KEY` | OpenRouter writes the script | `openrouter` |
| Script | `VS_LLM_BASE_URL` + `VS_LLM_MODEL` | any OpenAI-compatible writer | `openai_compatible` |
| Script (none of the above) | nothing | built-in script, no AI writing | `deterministic` |
| Voice | `VS_FISH_API_KEY` | Fish Audio narration, first choice | `fish_audio` |
| Voice | `VS_DEEPGRAM_API_KEY` | Deepgram narration, used when there is no Fish key; also Fish's backup | `deepgram` |
| Footage | `VS_REPLICATE_API_TOKEN` | AI images first (Replicate, then fal) | `replicate` |
| Footage | `VS_FAL_API_KEY` | AI images first (fal.ai, after Replicate) | `fal` |
| Footage | `VS_PIXABAY_API_KEY` | free stock footage, the fallback behind AI (Pexels as backup) | `pixabay` |
| Footage | `VS_PEXELS_API_KEY` | free stock footage, the fallback behind AI | `pexels` |
| Voice | nothing (Kokoro files) | a natural neural voice, free, offline; never automatic | `kokoro` |
| Voice | nothing | robot voice, for offline tests only; never automatic | `espeak` |
| Footage | nothing | plain backgrounds, for offline tests only; never automatic | `procedural` |

The order is set by DEC-0003: voice is Fish Audio, then Deepgram; footage is AI images first (Replicate, then fal),
with free stock (Pixabay, then Pexels) as the fallback. Stock alone is used when no AI key is set. Keep
`VS_MEDIA_PROVIDER=pixabay`, `pexels` or `procedural` when a pilot must not make paid AI calls.

## Voice files

Kokoro is never chosen automatically. Set `VS_TTS_PROVIDER=kokoro` to use it. It needs two files,
`kokoro-v1.0.onnx` and `voices-v1.0.bin`. The Docker image downloads and checks them. For a local run, download the same
two files (the URLs and checksums are in the `Dockerfile`) into `var/models/`, or point `VS_KOKORO_MODEL` and
`VS_KOKORO_VOICES` at them.

## Check the setup

```bash
video-studio doctor
```

The `voice used`, `footage used` and `script used` rows say what a video on this server will use, and whether the
voice or footage is a real one. The voice and footage rows FAIL when they would be the robot voice or blank
backgrounds, when no voice key is set, or when the voice files are missing for an explicit Kokoro. The command exits 1
when any row fails.

## When a provider fails

A provider that fails with a temporary error (a rate limit or an outage) is tried once more. If it still fails, the
job moves to the next real provider: Replicate, then fal, then free stock for footage; Fish Audio, then Deepgram for
the voice. Never to the robot voice or the plain backgrounds.

## Offline tests

The test suite sets the offline settings explicitly (`VS_SCRIPT_PROVIDER=deterministic`, `VS_MEDIA_PROVIDER=procedural`,
`VS_TTS_PROVIDER=espeak`), so it needs no keys. Do not set those three on a server that makes videos for people.
