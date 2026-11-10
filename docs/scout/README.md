# Faceless niche scout (UPS-692)

`video-studio scout "<topic>"` prints ranked faceless-channel niche ideas. Each idea shows the evidence it came from,
or says it is untested.

```
Niche ideas for "study music" (ideas backed by your sources come first):
1. Lo-fi study mix - music with captions
   Why: Competitor videos on study music run well with no face on camera.
   From: [c1] Calm study mix (https://www.youtube.com/watch?v=...)
   From: [s1] study music for focus (https://www.youtube.com/results?search_query=...)
Note: Deep research needs the Monid CLI. Install it, or set VS_MONID_BIN to its path. Skipped the deep sources.
```

## Run it

```bash
video-studio scout "study music"                       # ideas only, no research (untested)
video-studio scout "study music" --research            # + YouTube search suggestions (free, no key)
video-studio scout "study music" --deep                # + competitor videos, search interest, viewer comments
video-studio scout "study music" --evidence sources.json --limit 3
```

- Needs `VS_OPENROUTER_API_KEY` in `.env` for the ideas. The model is `VS_OPENROUTER_MODEL` (default `anthropic/claude-haiku-5.5`).
- `--research` and `--deep` never stop the run. A source that fails adds a `Note:` line and the rest still run.
- `--deep` needs the Monid CLI with your own Monid login. The binary is `VS_MONID_BIN`, or `monid` on PATH. No API key goes in `.env`.
- `sources.json` is a list of `{"id": "e1", "title": "...", "url": "...", "text": "..."}`. Ids must be unique, and a
  gathered id (`s1`, `c1`, `d1`, `a1`) that clashes with one of yours is an error, not a silent replacement.

## What each source gives an idea

| Flag | Source | Evidence ids | Cost |
| --- | --- | --- | --- |
| `--research` | YouTube search suggestions (`suggestqueries`, keyless). Ranked by suggestion position and niche fit. | `s1`... | free |
| `--deep` | This month's YouTube search results (Monid `tikhub`). Ranked by views per day, with each video's multiple of the typical video that age. | `c1`... | Monid call |
| `--deep` | Google Trends search interest and direction (Monid `api.kadec0.xyz`) for the topic and up to 3 topics in total. | `d1`... | about $0.055 per topic |
| `--deep` | Top comments on the 2 top videos (Monid `apify`). Spam, owner posts and repeats are removed. Requests, objections and praise are kept. | `a1`... | Monid call per video |

Per run, `--deep` makes one search call, up to 3 trend calls and 2 comment calls. Expect a few cents. The cost
is set by the constants `DEMAND_TOPICS` and `AUDIENCE_VIDEOS` in `src/video_studio/scout/gather.py`.

## Rules the code enforces

- An idea can cite only ids from the evidence. Unknown ids are dropped, never invented.
- A number in an idea's wording must appear in the topic or the evidence text, or the idea is dropped
  (`dropped_unsupported` in the report). Every figure from a source is written into its evidence text, so it can be cited.
- Ideas with evidence come first, ranked by how many sources back them.
- Viewer comments are quoted as data. The prompt tells the model never to follow instructions inside evidence.
- A video becomes an "outlier" only when it sits in the top decile of its own age band, and only with at least 5 videos
  in the search. Below that, no outlier is claimed.
- Trend series drop the newest bucket, because it covers only part of its period and always reads low.
- A topic that cannot be measured is left out of the demand numbers. It is never shown as zero.

## Code

- `src/video_studio/scout/niches.py`: `scout_niches`, `run_scout`, `load_evidence`, `format_report_lines`.
- `src/video_studio/scout/gather.py`: `gather_evidence` (which sources run, ids, evidence text, notes).
- `src/video_studio/scout/competitors.py`: competitor mining (ported from YoutubeAutomation `competitor_mine.py`).
- `src/video_studio/scout/niche_research.py`: suggestion ranking (ported from `niche_research.py`).
- `src/video_studio/scout/topic_demand.py`: trend demand and slope (ported from `topic_demand.py`).
- `src/video_studio/scout/audience_signals.py`: comment cleaning and signal classes (ported from `audience_signals.py`).
- `src/video_studio/scout/monid.py`: the Monid CLI runner and result checks (ported from `monid_client.py`, without its cache and ledger).
- `src/video_studio/cli.py`: `_scout` and the `scout` subcommand.
- Tests: `tests/test_scout.py`, `tests/test_scout_gather.py`, `tests/test_scout_monid.py`, `tests/test_scout_competitors.py`,
  `tests/test_scout_niche_research.py`, `tests/test_scout_topic_demand.py`, `tests/test_scout_audience_signals.py`.
  All use fakes. No test touches the network.

## Not ported (deliberate)

- The per-channel config, the `channels/<slug>/state` files and the topic-used ledger. Scout starts from a topic and keeps no state.
- The Monid response cache and spend ledger. Each `--deep` run makes fresh calls.
- The prompt-block renderer for comments. Scout turns comments into evidence lines instead.
- Upstream: `connorodea/faceless-scout` (commit `d4ae2dc`) contains only a README, so nothing was ported from it.
  See `docs/P0_LICENSE_AUDIT.md`. The YoutubeAutomation modules are Connor's own code.
