# Reference audio: voiceover and music bed

Measured from two reference videos. No audio is stored in this repo. Scripts and scratch files live in `/private/tmp/claude-501/ytref/audio_work/`.

- **Video A** = `ytref/v1` (609 s, full file).
- **Video B** = `ytref/v2` (first 1800 s of 8577 s).

Method notes are at the end.

## 1. Measurements

### Voiceover

| Metric | Video A | Video B |
|---|---|---|
| Words (de-duplicated VTT) | 1385 | 3901 |
| Speech-active share of time | 89.5% | 84.9% |
| Words per minute, overall | 136 | 130 |
| Words per minute, speech-active time | 152 | 153 |
| Typical word duration | 0.28 s | 0.24 s |
| Sentences | 88 | 201 |
| Pause at sentence end (median; IQR) | 0.92 s (0.72 to 1.00) | 1.28 s (1.08 to 1.44) |
| Pause at comma (median) | 0.68 s | 0.84 s |
| Audio-measured voice-band pauses >= 200 ms (median; p75; max) | 0.46 s; 0.60 s; 0.98 s | 0.30 s; 0.44 s; 1.02 s |
| Pitch median (pyin, voiced) | 148 Hz | 121 Hz |
| Pitch p10 to p90 | 132 to 199 Hz | 95 to 149 Hz |
| Pitch spread (semitone IQR) | 3.2 st | 4.4 st |
| Pitch median per 30 s chunk | 137 to 149 Hz | 82 to 101 Hz |
| Integrated loudness (EBU R128) | **-16.2 LUFS** | **-20.2 LUFS** |
| Loudness range (LRA) | 2.2 LU | 4.3 LU |
| True peak | -2.1 dBFS | -0.2 dBFS |
| Loudness, speech windows (voice + bed) | -16.2 LUFS | -20.1 LUFS |
| Loudness, bed-only windows | -32.8 LUFS | -38.1 LUFS |
| Voice-only estimate (bed power removed) | about -16.3 LUFS | about -20.1 LUFS |
| Bed level under voice (LUFS) | about 16.5 LU | about 18 LU |
| Unweighted RMS, speech vs bed | 12.4 vs 0.3 dBFS (-12 dB) | 6.5 vs -15.2 dBFS (-22 dB) |

Delivery read:

- **Video A:** male, light to mid register. Calm, even, close-mic. Very little pitch movement. Long, regular sentence pauses.
- **Video B:** male, deep register. Slow and reflective. Slightly more pitch movement than A. Longer sentence pauses.
- **AI TTS (guess, low to medium confidence):** Both sound probably synthetic. Pause spread is narrow, pitch per chunk is steady, and the pace is flat. Video A is the more uniform of the two.

### Music bed

| Metric | Video A | Video B |
|---|---|---|
| Bed present throughout | Yes, every minute | Yes, every minute |
| Bed RMS by minute (quiet frames) | +0.5 to +1.4 dBFS; short fade in final ~9 s (-2.8) | -11.7 to -20.5 dBFS; varies by section |
| Bed spectral centroid (median) | about 320 Hz | about 860 Hz |
| Bed bandwidth (median) | 780 Hz | 1105 Hz |
| Bed energy below 250 Hz | 98.6% | 38% |
| Bed energy 250 Hz to 1 kHz | 1.1% | 48% |
| Bed energy 1 to 4 kHz | 0.03% | 6% |
| Bed flatness (tonality) | about 1e-5 (pure tonal) | about 3e-4 (tonal) |
| Beat or pulse | None (autocorrelation clarity 0.07 at 56 BPM) | None (clarity 0.03 at 52 BPM) |
| Character | Dark sub-bass drone pad | Warm mid-register pad with sustained harmonics |
| Section changes | No clear chapter breaks; slow drift in centroid (245 to 367 Hz by minute) | Candidate level and tone changes near 480 to 540 s, 720 to 780 s, and 1140 to 1260 s |
| Caption `[music]` tags | 2 | 36 |
| Sound effects | None detected | Two whoosh-like events at 0.0 s and 2.2 s (intro). No risers. |

Sound-effect detection can miss effects under speech. Treat "none detected" as a finding about the gaps, not a proof of absence.

## 2. Replication recipe

### 2a. Voiceover

**Voice A (match Video A):**

- Voice: `ash` (alternatives: `echo`, `fable`, `verse`).
- Target loudness: **-16 LUFS** integrated.
- Pauses: sentence end about 0.9 s, comma about 0.7 s.
- `instructions` text for gpt-4o-mini-tts:

  > Male narrator, calm, even, and steady. Light to mid-range voice with very little pitch movement, warm but not dramatic. Unhurried pace of about 135 to 150 words per minute. Pause about 0.9 seconds at the end of each sentence and about 0.7 seconds at commas. Soft, close-microphone intimacy. No theatrical emphasis, no rising intonation at sentence ends.

**Voice B (match Video B):**

- Voice: `onyx` (alternative: `echo`).
- Target loudness: **-20 LUFS** integrated.
- Pauses: sentence end about 1.3 s, comma about 0.8 s.
- `instructions` text for gpt-4o-mini-tts:

  > Deep, low male narrator with a slow, reflective pace of about 130 words per minute. Warm, rich, low-register voice with gentle pitch movement. Pause about 1.3 seconds at the end of each sentence and about 0.8 seconds at commas. Calm, slightly hushed, close and intimate. No shouting, no sudden emphasis, no upward inflection at sentence ends.

**Pause control.** The model does not hit exact pause lengths from text alone. For exact timing, synthesize one sentence per call. Then join the clips with silence of the measured length (0.92 s or 1.28 s in sentence gaps). Check the result by ear and by the pause metrics above.

### 2b. Music bed

**Bed A (match Video A):**

- Dark ambient drone. Sustained sub-bass pad, tonal, slowly evolving.
- No drums, no beat, no melody. Almost nothing above 1 kHz.
- Level: bed at **-17 dB relative to voice**. Gap level about -33 LUFS integrated.
- Ducking: an extra 3 to 5 dB during speech.
- Fade out in the final 8 to 10 s.

**Bed B (match Video B):**

- Warm ambient pad with sustained mid-register harmonies (possibly soft piano or strings; not confirmed by ear).
- No percussion and no beat. Energy mostly 250 Hz to 1 kHz.
- Level: bed at **-18 dB relative to voice**. Gap level about -38 LUFS integrated.
- Ducking: an extra 3 to 5 dB during speech.
- Allow section-level swings of about +/-4 dB.

### 2c. ffmpeg mix and ducking

Test status: this filtergraph ran on bounded synthetic test tones. It produced valid output at -16.0 LUFS. Tune the threshold by ear on the real voice.

```bash
ffmpeg -i voice.wav -i bed.wav -filter_complex \
"[1:a]volume=-17dB[b0];\
[0:a]asplit=2[vsc][vmix];\
[b0][vsc]sidechaincompress=threshold=0.02:ratio=2.5:attack=30:release=600:makeup=1[bed];\
[vmix][bed]amix=inputs=2:duration=first:weights=1 1,loudnorm=I=-16:TP=-1.5:LRA=7[out]" \
-map "[out]" mix.wav
```

Parameter notes:

- `threshold=0.02` is linear amplitude (about -34 dBFS on the voice sidechain).
- `ratio=2.5`, `attack=30` ms, `release=600` ms.
- For Bed B, use `volume=-18dB` and `loudnorm=I=-20`.
- `amix` halves both inputs equally. The ratio is kept. `loudnorm` sets the final level.

### 2d. Music search queries

Use these as a generation prompt or as a royalty-free library search. Check the licence for commercial use before publishing.

1. For Bed A, generation prompt or search: `dark ambient drone pad, sub-bass, slowly evolving, tonal, no drums, no beat, no melody, cinematic documentary underscore, 90 seconds, loopable`
2. For Bed B, generation prompt or search: `warm slow ambient pad, sustained mid-register harmonies, contemplative, no percussion, no beat, instrumental, understated, 2 minutes, loopable`
3. Library search (Pixabay Music, YouTube Audio Library, or Free Music Archive): `dark ambient pad no drums` and `cinematic drone underscore`

## 3. Method and limits

- **Speech timing:** from the YouTube auto-caption word timestamps (de-duplicated). Speech spans are padded by 0.15 s. Caption timing is approximate, so pause values are approximate.
- **Pauses:** sentence pause = gap between word starts minus typical word duration. Audio-based pauses use the 300 Hz to 3.4 kHz band, threshold 14 dB under the speech level.
- **Bed statistics:** taken from "quiet" frames (voice band 14 dB under speech level). That gives 154 s of bed in Video A and 339 s in Video B. Only 10 s and 9 s of truly voice-free gap exist, so transcript-only gap statistics were too thin to use.
- **Pitch:** librosa `pyin`, voiced frames with probability above 0.6. Bed bleed adds error. Treat pitch figures as +/-10 Hz. Gender and register come from pitch only.
- **Loudness:** ffmpeg `ebur128` (EBU R128 / BS.1770). Bed loudness is K-weighted, so it reads far lower than unweighted RMS. Use both measures when you mix.
- **Tempo:** librosa tempo estimates (123 to 129 BPM) came from onset noise and were rejected. No steady pulse was found in either bed.
- **Video B:** only the first 1800 s was analysed, as requested.
