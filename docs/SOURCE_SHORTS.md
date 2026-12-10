# Source shorts (VS-17-001)

One long public document becomes a batch of short scripts, each sent to the channel whose topic it fits. Code:
`src/video_studio/sourcecast.py`. Tests: `tests/test_sourcecast.py`.

```bash
video-studio source-shorts letters/1989.html \
  --network examples/source-shorts/network.json \
  --out var/source-shorts/1989 --count 8
video-studio make "Why selling every year costs you" \
  --script-file var/source-shorts/1989/investing/why-selling-every-year-costs-you.txt
```

Exit code 0 means at least one short was accepted; 1 means none was.

## Inputs

- **Source**: a UTF-8 text or HTML file. Markup, scripts and styles are removed. Only the first 150,000
  characters are read (a warning says so).
- **Network** (`Network`): `subject` (who or what the document is by or about) and 1-12 `channels`, each an `id`
  (lower-case slug) and a `topic`. Unknown keys are refused. The network belongs to the run: nothing about a
  subject or a channel is built in.

## What is checked

A model (OpenRouter; `--model`, else `VS_RESEARCH_MODEL`, else `VS_OPENROUTER_MODEL`) proposes the shorts under
the research cost and time caps. Each proposal is then checked with no model involved. A short is rejected when:

| Check | Rule |
|---|---|
| Source quote | every part of `source_quote` is in the document word for word (parts joined by `...`; case, punctuation and line breaks are ignored) |
| Numbers | every number in the title and narration is a number written in the document, so a sum or difference the model worked out is refused |
| Amounts in words | "six hundred thousand dollars" is refused: it cannot be matched against the document |
| Length | 65-90 words in 4-7 beats (25-35 s spoken) |
| Channel | the channel id is in the network |
| Markup | the script parses as Studio script markup |

These checks prove that the cited passage and the numbers are real. They do not prove that the paraphrase is
fair to the passage: read `manifest.json` before publishing. `source-shorts` itself publishes nothing.

## Outputs

- `<out>/<channel>/<slug>.txt`: one accepted short in script markup (docs/API.md, "Script markup"), one scene per
  beat, the beat's stock-footage query as the scene `[note]`. Render it with `make --script-file` or the API.
- `<out>/manifest.json`: every short, accepted or not, with its title, channel, word count, source quote,
  problems, script path, and the run's `cost_usd` on stdout.

## Publishing

```bash
video-studio source-shorts-publish --queue var/source-shorts --work var/source-shorts-jobs \
  --privacy private --limit 1
```

Renders the next accepted script under `--queue` (every `manifest.json` below it, oldest run first) with the
configured voice and visuals (`VS_TTS_PROVIDER`, `VS_MEDIA_PROVIDER`), checks that the file is a Short (taller
than wide, at most 180 s), and uploads it to the channel of the token (`--token`, default: the file
`video-studio youtube login` saves). Needs the `publish` extra. Code: `src/video_studio/sourcecast_publish.py`.

- `--privacy` defaults to `private`. A person reads the paraphrase before a video goes public, unless the
  operator chooses `public`.
- `<queue>/published.json` is the ledger, keyed by the hash of the script text. A script is uploaded once. The
  same script in two runs is one short.
- The ledger entry is written as `uploading` before the upload starts. If the process dies or YouTube's answer is
  lost, the entry stays `uploading`, the script is not retried, the command lists it under `outcome_unknown` and
  exits 1: check the channel, then set the entry to `uploaded` or delete it.
- `--channel ID` takes only scripts for one network channel, so one queue can feed several YouTube channels, each
  with its own token.
- The description quotes the source passage and says that the narration is a paraphrase.

Scheduling is outside the package: run the command from cron, launchd or a systemd timer.

## Rights

Narration is a paraphrase with a cited passage, and footage comes from the stock providers (docs/MEDIA_RIGHTS.md).
Footage queries never name a real person. Do not clip the source's own recordings.
