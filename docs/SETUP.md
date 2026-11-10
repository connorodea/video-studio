# Setup: real voice and footage

A video needs two things from a real service: a voice to narrate it and footage behind it. Add the keys below to
`.env` and the server makes real videos. Nothing else is needed before the first video.

If a server has neither, a video is refused with this sentence: "Add a voice and footage key to make real videos: see docs/SETUP.md". The refusal exists so that no video ever comes out with the robot voice or on plain backgrounds.

## Which key does what

Each setting (`VS_SCRIPT_PROVIDER`, `VS_MEDIA_PROVIDER`, `VS_TTS_PROVIDER`) starts at `auto`. Auto picks the first
line that matches your keys. An explicit value always wins.

| What | Set this key | Used when | Explicit value |
|---|---|---|---|
| Script | `VS_OPENROUTER_API_KEY` | OpenRouter writes the script | `openrouter` |
| Script | `VS_LLM_BASE_URL` + `VS_LLM_MODEL` | any OpenAI-compatible writer | `openai_compatible` |
| Script (none of the above) | nothing | built-in script, no AI writing | `deterministic` |
| Footage | `VS_PIXABAY_API_KEY` | free stock footage (Pexels as backup) | `pixabay` |
| Footage | `VS_PEXELS_API_KEY` | free stock footage | `pexels` |
| Footage | `VS_REPLICATE_API_TOKEN` | AI images and clips | `replicate` |
| Footage | `VS_FAL_API_KEY` | AI images and clips (fal.ai) | `fal` |
| Voice | `VS_FISH_API_KEY` | Fish Audio narration | `fish_audio` |
| Voice | nothing (Kokoro files) | a natural neural voice, free, offline | `kokoro` |
| Voice | nothing | robot voice, for offline tests only | `espeak` |
| Footage | nothing | plain backgrounds, for offline tests only | `procedural` |

Stock footage is used before AI when both kinds of key are set: footage is the background, and AI is used only when no
stock key is set. Keep `VS_MEDIA_PROVIDER=pexels` or `procedural` when a pilot must not make paid calls.

## Voice files

Kokoro needs two files, `kokoro-v1.0.onnx` and `voices-v1.0.bin`. The Docker image downloads and checks them. For a
local run, download the same two files (the URLs and checksums are in the `Dockerfile`) into `var/models/`, or point
`VS_KOKORO_MODEL` and `VS_KOKORO_VOICES` at them. Without them, a server with no voice key refuses videos.

## Check the setup

```bash
video-studio doctor
```

The `voice used`, `footage used` and `script used` rows say what a video on this server will use, and whether the
voice or footage is a real one. The voice and footage rows FAIL when they would be the robot voice or blank
backgrounds, or when the voice files are missing. The command exits 1 when any row fails.

## When a provider fails

A provider that fails with a temporary error (a rate limit or an outage) is tried once more. If it still fails, the
job moves to the next real provider: Replicate, then fal, then Pexels for footage; Fish Audio, then Kokoro for the
voice. Never to the robot voice or the plain backgrounds.

## Offline tests

The test suite sets the offline settings explicitly (`VS_SCRIPT_PROVIDER=deterministic`, `VS_MEDIA_PROVIDER=procedural`,
`VS_TTS_PROVIDER=espeak`), so it needs no keys. Do not set those three on a server that makes videos for people.
