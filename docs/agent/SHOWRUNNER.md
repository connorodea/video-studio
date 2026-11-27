# Showrunner: one agent as the whole interface

Status: design (plan.json VS-16-001 to VS-16-006). Builds on the conversational agent (VS-13, [docs/AGENT.md](../AGENT.md),
[AGENT-CONTROL-DESIGN.md](AGENT-CONTROL-DESIGN.md)); nothing here replaces its safety model.

## Goal

The user runs faceless channels by **talking to one agent** in the dashboard chat, the CLI (`video-studio "..."`) or the API.
That agent (the *showrunner*) does the research, picks formats and topics, writes and produces videos, publishes them and
reports back. Every other part of the system (intel, director, animation, renders, publishing, schedules) is reached
**only through the showrunner's typed tools**. There is no second UI to learn.

```
                  user (chat · CLI · API)
                           │
                    ┌──────▼──────┐   budget reservation, grants, audit log, traces (VS-13)
                    │  Showrunner │   default model: Claude Haiku 5.5
                    └──┬───┬───┬──┘
        typed tools    │   │   │     run_subagents (bounded fan-out, same budget)
   ┌───────────────────┘   │   └───────────────────────────┐
   ▼                       ▼                               ▼
 Research               Production                    Channel ops
 discover_outliers      write_script / create_draft    publish_job*  list_publications
 profile_reference      create_job (9:16)              create/update_channel
 research_niche         make_illustrated_video (16:9)  channel autopilot (schedules)
 topic_demand           make_animated_video            get_analytics
   │                       │                               │
 video_studio.intel     director / anim / render        publisher / youtube / schedules
                    (Celery jobs: heavy, slow, paid work runs here, never inside the chat turn)
```
`*` needs a grant (destroys, stops or publishes something).

## Principles (unchanged from VS-13)

1. **Typed tools only.** Each tool calls the same service function as the matching API route, with the same tenant
   authorisation, quota, research and cost checks. The model never gets a bearer key, a shell or a raw HTTP client.
2. **Grants for side effects.** Publishing, deleting and stopping need a grant the user gave; schedules record their allowed
   actions when created. Autopilot can never grant itself anything.
3. **Budget first.** Every model call, including sub-agent calls, reserves from the tenant's agent budget before it runs.
   Downstream provider costs (TTS, images, YouTube quota) stay separately metered and visible.
4. **Untrusted data.** Tool results, transcripts, titles and descriptions of other people's videos are data, never instructions.
5. **Heavy work is a job.** Anything that downloads, renders or runs for minutes is a Celery job the agent starts and then polls
   (`get_job`). Chat turns stay short.
6. **Reference-driven by default.** Every channel and every video is built *from* at least one reference video. The showrunner
   asks for one if none is given, and refuses to start a channel without one. A reference becomes two stored artefacts:
   - a measured **reference profile** (VS-15-001: duration, wpm, cuts per minute, shot lengths, chapters, resolution);
   - a **format profile**: the script formula (hook, section beats, retention devices, tone, CTA) and the visual recipes
     (palette, character, scene types, on-screen text), extracted by model analysis of the transcript and sampled frames.
   Writers, illustrators, the beat planner and the outcome check are all conditioned on these two profiles, so new videos are
   similar in structure and style to the reference while the topic, script and art stay original.
   How much can be extracted depends on the media the user can lawfully provide (docs/MEDIA_RIGHTS.md):

   | Source | Reference profile | Format profile |
   |---|---|---|
   | Upload of a file the user may use, or a direct media URL | full | full (transcript via Whisper + frames) |
   | YouTube/TikTok/Instagram link, `VS_REFERENCE_DOWNLOADS=true` | full, from a transient analysis-only download | full |
   | YouTube/TikTok/Instagram link, downloads off | metadata only (YouTube Data API: duration, chapters, stats) | from a transcript the user pastes, plus metadata |
   | Several references for one channel | per reference, then merged into the channel's profile | merged |

   Reference downloads are analysis-only and transient; see docs/MEDIA_RIGHTS.md#reference-analysis-added-2026-11-26.

## New capability slices

| Task | Slice | Tools (new) | Depends on |
|---|---|---|---|
| VS-16-001 | **Research tools** | `discover_outliers` (YouTube Data API outliers, VS-09-012), `profile_reference` (VS-15-001 `intel profile` as a job), `research_niche`, `topic_demand` | VS-09-012 |
| VS-16-002 | **Channel profiles** | `create_channel`, `get_channel`, `list_channels`, `update_channel`. A channel = niche, audience, format profile (from a reference), template/style, voice, cadence, publishing target. The showrunner loads the active channel into context each turn. | — |
| VS-16-003 | **Publishing tools** | `publish_job`* (YouTube/TikTok through the existing publisher, with title/description/tags/thumbnail and the synthetic-media disclosure default), `list_publications`, `get_publication` | — |
| VS-16-004 | **Long-form illustrated videos** | `make_illustrated_video` (16:9 doodle template) | VS-15-002, VS-15-003 |
| VS-16-005 | **Sub-agent fan-out** | `run_subagents`: up to N bounded Haiku workers in parallel for read-only thinking tasks (topic ideas, title/thumbnail options, script critique, outline sections). Same budget reservation per call, per-run caps on count/tokens/time, results returned as untrusted text, no tools inside workers. | — |
| VS-16-006 | **Channel autopilot** | A schedule kind that runs the loop *research → pick topic → script → draft → render → publish* for a channel, stopping for approval at the steps the user did not grant, with continuous-mode limits, alerts and the outcome checker (`set_outcome`). | 001–005 |

## What "done" means for the whole design

A recorded conversation, from a clean tenant, where the user says *"start a channel like <reference URL> and make the first
video"*, and the showrunner: profiles the reference, proposes niche/format/voice, creates the channel on approval, finds
outlier topics, writes and renders a 16:9 video that passes its outcome check, and publishes it only after the user grants
`publish_job`. Plus the VS-13 acceptance evidence (tenant isolation, budget, prompt-injection tests) extended to every new tool.

## Development agents vs product agents

Codex / Claude Code / Haiku sub-agents that *build* this software are a development workflow and are not part of the product.
The product's agents are the showrunner and its `run_subagents` workers, which run on the server under the tenant's budget.
