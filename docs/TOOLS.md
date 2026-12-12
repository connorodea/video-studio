# Media Tools

Single-purpose audio, video, and image tools sharing the `video_studio.tools.base.Tool` contract.

## Audio AI & Synthesis (`video_studio.tools.audio_ai`)

| Tool | Inputs | Description | Backend / License |
|---|---|---|---|
| `stem-split` | `audio` (`audio/*,video/*`) | Splits audio into 4 stems (`vocals`, `drums`, `bass`, `other`) or 2 stems (`vocals`, `no_vocals`) with configurable output format (`wav`, `mp3`, `flac`). | Demucs v4 (`MIT`) via Replicate, fal.ai, or optional local `demucs`. |
| `vocal-remove` | `audio` (`audio/*,video/*`) | Removes vocals in 2-stem mode to produce an `instrumental` track, with `keep_vocals=true` to also save the isolated voice track. | Demucs v4 (`MIT`) via Replicate, fal.ai, or optional local `demucs`. |
| `transcribe` | `audio` (`audio/*,video/*`) | Produces word-timed transcripts in `json`, `srt`, `vtt`, and `txt` with optional speaker diarization, wrapping existing `WhisperAligner` and `studio.transcript` formatters. | Deepgram Nova-3 (`VS_DEEPGRAM_API_KEY`) or local `faster-whisper` (`MIT`). |
| `tts` | none (`params.text`) | Synthesizes speech audio (`wav`, `mp3`, `m4a`) with speed and voice selection by wrapping Video Studio's configured TTS providers. | Deepgram Aura, Fish Audio, Kokoro (`Apache-2.0`), or local `espeak-ng` subprocess. |
| `voice-convert` | `source_audio`, `target_voice` | Converts speech to a consenting target speaker's voice (`needs_consent=True`); requires a structured `consent_attestation` (who, attested by, timestamp, scope, confirmation), writes `consent_attestation.json`, and embeds AI-generated disclosure metadata in the output container. | OpenVoice v2 (`MIT`) via Replicate, fal.ai, or optional local `openvoice`. |
| `sfx-generate` | none (`params.preset` or `params.prompt`) | Synthesizes deterministic, offline procedural sound effects (`whoosh`, `pop`, `hit`, `riser`, `typewriter`, `click`, `impact`, `swoosh`) with pitch, duration, direction, intensity, stereo, and seed controls; optionally calls hosted commercial text-to-SFX. | Procedural DSP (`MIT`, offline) or optional fal.ai ElevenLabs SFX v2 (paid commercial API). |
