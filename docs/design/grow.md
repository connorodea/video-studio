# Grow: an AI CMO for Your Channel (`UPS-689`)

- **Status:** Design specification (`UPS-689`). No code yet. Replaces the earlier multi-agent Grow spec on this branch (commit `6d926d5`, still in git history).
- **Target packages (planned):** `src/video_studio/grow/` (`plan.py` calendar, `ideas.py` idea intake, `tests.py` title and thumbnail experiments, `cadence.py` slot defaults, `report.py` weekly report) and `src/video_studio/grow/api.py` (mounted under `/v1/grow`). The CLI command is `video-studio grow`.
- **Existing modules Grow reuses (read on `origin/main`):**
  - Channel profile, cadence and spend limits: `src/video_studio/channels.py` (`class Cadence` at `:49`, `class SpendLimits` at `:71`, `class ChannelConfig` at `:89`, `def create` at `:179`).
  - Slot math and the approval state machine: `src/video_studio/publications.py` (`def next_slots` at `:98`, `def approve` at `:277`, `def create` at `:179`) and `src/video_studio/publication_api.py` (`POST /v1/publications` at `:166`).
  - Experiments and winners: `src/video_studio/experiments.py` (`def plan_variants` at `:41`, `def summarize` at `:88`, `MIN_IMPRESSIONS_FOR_DECISION = 100`, `SIGNIFICANCE = 0.05`) and `src/video_studio/recommend.py` (`def recommend` at `:73`, `CONFIDENCE_NONE`).
  - Title, tag and description checks: `src/video_studio/metadata.py` (`def check_llm_metadata` at `:400`) and `src/video_studio/research/cards.py` (`def description` at `:64`).
  - Evidence for claims: `src/video_studio/research/factsheet.py` (`class FactSheet` at `:81`) and `src/video_studio/research/rules.py`.
  - Weekly runs: `src/video_studio/agent/schedules.py` (`def parse_cron`, `def first_run` at `:93`, `def dispatch_due` at `:199`).
  - Agent tools and MCP: `src/video_studio/agent/tools.py`, `src/video_studio/mcp_server.py` (`def build_server` at `:35`).
- **Idea sources:** Site-to-Video (`docs/design/site-to-video.md`, `UPS-693`, spec only) and Scout (an idea feed; no module in this repo yet). Grow only reads a list of ideas through the intake in section 2.
- **Related specs:** `docs/design/site-to-video.md` (idea pipeline), `docs/PUBLICATIONS.md`, `docs/CHANNELS.md`.

---

## 0. Executive Summary

Grow is an AI CMO. A user with a YouTube channel types one sentence:

```
video-studio grow my channel
```

Grow then plans the next four weeks of videos from ideas the user already has, tests two titles and two thumbnails per video, posts on a sensible schedule after the user approves each video, and sends one plain-language report every week.

**Stupid simple, stupid powerful.** The user sets exactly one thing, the sentence "grow my channel". Every other choice has a default:

| Choice | Default | Changed by |
|---|---|---|
| Channel | The user's only channel; if none exists, Grow creates a faceless profile from the sentence | Nothing needed |
| Ideas | Scout and Site-to-Video ideas already in the account, else Grow proposes 10 from the channel's own past titles | Adding ideas (optional) |
| Posting days | Two days a week, 18:00 in the account's time zone, when `ChannelConfig.cadence` is empty | Editing the channel (optional) |
| Title and thumbnail tests | Two variants each, decided at 100 views with p < 0.05 (`experiments.py`) | Nothing |
| Approval | Every video waits for one "OK" before it goes out | Nothing in v1 |
| Weekly report | Mondays, email plus the app | Nothing |
| Spend | The existing `SpendLimits` defaults in `channels.py:71` | Editing the channel (optional) |

There is no settings page and no setup before the first video. The product test: **can a first-time user get a finished, approved video plan from one sentence?** If not, the design fails.

---

## 1. Where Grow Sits

```
 Scout ideas ─┐                       ┌─ Draft video (existing director pipeline)
 Site-to-Video┼─> Idea list ─> Plan ──┤
 past titles ─┘   (section 2)  (sec 3) └─ Titles + thumbnail tests (sec 4)
                                          │
                     Cadence slots (sec 5, publications.next_slots)
                                          │
                     Approval ("OK") -> publications.approve  (existing)
                                          │
                     Weekly report (sec 6, agent/schedules.dispatch_due)
```

Grow does not render video, upload to YouTube, or invent facts. It plans, orders, and reports. Rendering stays in the director pipeline, publishing stays in `publications.py`, and claims stay checked by `metadata.check_llm_metadata`.

---

## 2. Inputs

### 2.1 Idea Intake

Grow reads ideas from three places, in this order, and de-duplicates them by normalized title:

1. **Scout ideas.** A JSON list of `{title, angle, source}` objects. Scout is an external idea feed. This repo has no Scout module, so the first version reads a file the user exports or pastes.
2. **Site-to-Video ideas.** The evergreen idea backlog from `docs/design/site-to-video.md`. Those ideas are topics only; Site-to-Video never passes third-party wording to Grow.
3. **Past titles.** If the first two sources are empty, Grow proposes ten ideas by reading the channel's own past video titles and descriptions and asking for gaps.

Planned module: `src/video_studio/grow/ideas.py`. It returns a list of `Idea(title, angle, source)` and never stores third-party article text.

### 2.2 Channel

Grow uses the channel that already exists in `channels.py` (`ChannelConfig`). If the account has no channel, Grow creates one with the sentence's words as the brief. No channel form is shown.

---

## 3. Content Calendar

- Grow takes the first four unused ideas and places them in the next four cadence slots from `publications.next_slots(config, after, count=4)` (`publications.py:98`).
- Each idea becomes one draft through the existing director pipeline (`src/video_studio/director/`). Grow passes the idea as the brief and nothing else.
- Before a draft is offered for approval, `metadata.check_llm_metadata` (`metadata.py:400`) checks the title and description against the channel's facts. Any number or claim without a source is removed, not guessed.
- The calendar is shown as one list: day, time, title, status. Example: `Tue 18:00 - "3 things to check before buying a used car" - waiting for your OK`.

---

## 4. Title and Thumbnail Tests

- Each video gets two title variants and two thumbnail variants. Pairs are planned with `experiments.plan_variants` (`experiments.py:41`).
- A winner is declared only by `experiments.summarize` (`experiments.py:88`) after at least `MIN_IMPRESSIONS_FOR_DECISION = 100` views per variant with `SIGNIFICANCE = 0.05`. Below that, the report says "Too early to tell" and does not pick a winner.
- Grow records results across videos with `recommend.recommend` (`recommend.py:73`). Until there is significant evidence it returns `CONFIDENCE_NONE`, and the report says so in plain words.
- **Platform limit:** the spec does not assume the video platform can swap a thumbnail or title for a test. If the platform API cannot do it, Grow shows the user the variant to set by hand, and the test is marked "manual".

---

## 5. Posting Cadence

- If `ChannelConfig.cadence` has days and times, Grow uses them unchanged.
- If it is empty, Grow fills the default before calling `next_slots`: Tuesday and Thursday at 18:00 in the account's time zone. This default is written to the channel so the user can see and change it later.
- Grow never posts more than the channel's cadence allows and never posts without approval (section 7).

---

## 6. The Weekly Report

One message each Monday, scheduled with `agent/schedules.py` (`parse_cron`, `first_run` at `:93`, `dispatch_due` at `:199`). Plain words only, computed from the channel's own numbers:

```
This week: 2 videos went out. "3 things to check before buying a used car" got 1,240 views.
Titles: too early to tell (needs 100 views per title).
Next week: 2 videos are waiting for your OK. Reply "OK" or open the list to change them.
```

Rules:

- Every number comes from the channel's own data. No projections, no made-up benchmarks.
- With no data yet, the report says: "Nothing has gone out yet. Your first video is waiting for your OK."
- A report never says "you should" without giving the one next step.

---

## 7. Guardrails

- **Nothing goes out without approval.** Each video is approved with `publications.approve` (`publications.py:277`), which pins the exact metadata version and file hash. Changing the video after approval voids the approval.
- **Spend caps** use the `SpendLimits` already on the channel (`channels.py:71`). Grow stops before going over and says so in one sentence.
- **Stop button:** "stop growing" pauses the weekly job and cancels unapproved drafts. Approved, already-scheduled videos still go out unless the user cancels them.
- **No fake engagement, no fake claims.** Grow never buys views, likes, or followers, and never states a number it did not read from the channel.
- **Disclosures** come from the channel's `Disclosures` (`channels.py:80`). Grow does not turn them off.
- **Idea text stays topic-level.** Scout and Site-to-Video ideas are used as topics. Grow never copies wording from a third-party page.

---

## 8. First-Run Experience

1. The user runs `video-studio grow my channel`.
2. Grow prints one sentence: "I'll plan your next four videos. This takes about a minute."
3. Grow shows the calendar (section 3) and asks for one answer: "Approve the first video?"
4. Progress and errors are one plain sentence each, with the next step. Example error: "I couldn't reach the video maker. Try again in a minute, or type `video-studio grow my channel` again."
5. No accounts, keys, or settings are asked for before the first video. A missing platform connection is asked for only at the moment it is needed, in one sentence.

**Words:** use video, make, download, share, post, approve. Never use job, render, tenant, API key, or pipeline in user-facing text.

---

## 9. Rollout and Acceptance Tests

**Slice 1: one sentence to a calendar.** Planned: `grow/ideas.py`, `grow/plan.py`, `grow/cadence.py`, and the `video-studio grow` CLI command.
- Given an account with no channel, one run creates a channel and four planned drafts in the next four cadence slots.
- Given empty ideas and no past titles, Grow says "I need one idea to start. Type one sentence about your channel." and creates nothing.

**Slice 2: approval and posting.** Planned: `grow/plan.py` calls `publications.create` and `publications.approve`.
- A draft with no approval never reaches a scheduled state.
- Editing a draft after approval removes its approval.
- A channel at its spend cap creates no new drafts and says why in one sentence.

**Slice 3: tests and the weekly report.** Planned: `grow/tests.py`, `grow/report.py`, and a weekly job via `agent/schedules.py`.
- Two variants per title and thumbnail, and no winner under 100 views.
- The report with no data says "Nothing has gone out yet" and makes no numeric claim.
- The report's numbers match the channel's own stored counts in a test fixture.

**Surface order:** CLI first (`video-studio grow`), then REST (`/v1/grow`) and MCP tools (`src/video_studio/agent/tools.py`), then the web app. Every surface uses the same sentence and the same defaults.
