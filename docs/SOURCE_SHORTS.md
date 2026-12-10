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
fair to the passage: read `manifest.json` before publishing. Nothing here publishes anything.

## Outputs

- `<out>/<channel>/<slug>.txt`: one accepted short in script markup (docs/API.md, "Script markup"), one scene per
  beat, the beat's stock-footage query as the scene `[note]`. Render it with `make --script-file` or the API.
- `<out>/manifest.json`: every short, accepted or not, with its title, channel, word count, source quote,
  problems, script path, and the run's `cost_usd` on stdout.

## Rights

Narration is a paraphrase with a cited passage, and footage comes from the stock providers (docs/MEDIA_RIGHTS.md).
Footage queries never name a real person. Do not clip the source's own recordings.
