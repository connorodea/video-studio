# Grow: an AI CMO for Your Channel (`UPS-689`)

- **Status:** Design specification (`UPS-689`). No code yet. Every claim about existing code was checked against `origin/main`. `tests/test_grow_design.py` fails if a cited line or symbol moves.
- **Planned new code (not in repo):** `src/video_studio/grow/ideas.py`, `src/video_studio/grow/plan.py`, `src/video_studio/grow/cadence.py`, `src/video_studio/grow/tests.py`, `src/video_studio/grow/report.py`; REST under `/v1/grow`; CLI command `video-studio grow`; MCP tools.
- **Existing code Grow reuses (on `origin/main`):**
  - Channel settings: `src/video_studio/channels.py:49: Cadence`, `src/video_studio/channels.py:71: SpendLimits`, `src/video_studio/channels.py:80: Disclosures`, `src/video_studio/channels.py:89: ChannelConfig`, `src/video_studio/channels.py:179: create`, and `src/video_studio/channels.py:164: owned`.
  - Slots, approval and upload: `src/video_studio/publications.py:98: next_slots`, `src/video_studio/publications.py:179: create`, `src/video_studio/publications.py:277: approve`, `src/video_studio/publication_api.py:166: publications`.
  - Experiments and winners: `src/video_studio/experiments.py:41: plan_variants` (not used in v1, see section 4), `src/video_studio/experiments.py:88: summarize`, `src/video_studio/recommend.py:73: recommend` (not used in v1).
  - Metadata rules: `src/video_studio/metadata.py:400: check_llm_metadata`.
  - Weekly schedules: `src/video_studio/agent/schedules.py:51: parse_cron`, `src/video_studio/agent/schedules.py:93: first_run`, `src/video_studio/agent/schedules.py:199: dispatch_due`.
  - Untrusted-data wrapper for model prompts: `src/video_studio/agent/runner.py:31: untrusted_data`.
- **Idea sources:** the user's ideas file (new, section 2.1), Site-to-Video (`docs/design/site-to-video.md`, `UPS-693`, spec only, no code), and Scout (`src/video_studio/scout/niches.py:47: ScoutNiche`, a channel niche with evidence; not a video idea, section 2.1).
- **Related specs:** `docs/design/site-to-video.md`, `docs/PUBLICATIONS.md`, `docs/CHANNELS.md`.

---

## 0. Executive Summary

Grow is an AI CMO. A user with a YouTube channel types one sentence:

```
video-studio grow my channel
```

Grow then plans the next four videos from the ideas the user has, tests two titles per video, makes each finished video ready to post on a sensible schedule, and waits for the user's OK before anything goes to YouTube. Once a week it reports what happened in plain words.

**Stupid simple, stupid powerful.** The user sets exactly one thing, the sentence "grow my channel". Every other choice has a default:

| Choice | Default | Changed by |
|---|---|---|
| Channel | The account's channel profile if there is exactly one. If there is none, Grow creates a profile with no YouTube link (`src/video_studio/channels.py:183: check_channel_id`). Planning works without the link. | Nothing needed |
| Ideas | The user's ideas file if one exists. Otherwise Grow asks for one sentence about the channel and uses it as the first idea. | Adding ideas (optional) |
| Posting days | Tuesday and Thursday at 18:00 in the channel's timezone (`src/video_studio/channels.py:110: timezone`). On first run the timezone is set from this computer's clock, and the calendar shows it. | Editing the channel (optional) |
| Title tests | Two title variants per video, decided at 100 impressions per variant with p < 0.05 (`src/video_studio/experiments.py:15: MIN_IMPRESSIONS_FOR_DECISION`, `src/video_studio/experiments.py:16: SIGNIFICANCE`). | Nothing |
| Approval | One OK per finished video, before it goes to YouTube (`src/video_studio/publications.py:277: approve`). | Nothing in v1 |
| Weekly report | Mondays, shown in the app and CLI. | Nothing |
| Spend | A proposed default of USD 10 per month for new renders, set on the channel at first run (`src/video_studio/channels.py:76: per_period_usd`). Grow must enforce it (section 7). | Editing the channel (optional) |

There is no settings page and no setup before the first video. The product test: **can a first-time user get a finished, approved video plan from one sentence?** If not, the design fails.

---

## 1. Where Grow Sits

```
 Ideas file ───────┐
 Site-to-Video ────┼─> Ideas (section 2) ─> Drafts (section 3)
 (topics only)     │                             │
                   │          render (existing job path, charged then)
                   │                             │
                   │     Publication: create -> submit -> approve (section 7)
                   │                             │
                   │          publish_due (existing worker, uploads at the slot)
                   └────────── Weekly report (section 6, agent schedule)
```

Grow does not render video, upload to YouTube, or invent facts. It plans, orders, and reports. Rendering stays in the existing job path, publishing stays in the publications module (`src/video_studio/publications.py:277: approve`), and claims stay checked by `src/video_studio/metadata.py:400: check_llm_metadata`.

---

## 2. Inputs

### 2.1 Idea Intake

Version 1 reads ideas from two sources, in this order, and de-duplicates them by normalized title (lowercase, single spaces):

1. **The user's ideas file.** A JSON list of `{title, angle, source}` objects, written by the user. Scout's output is a different shape (section 2.1.2), so it is not read as this file.
2. **Site-to-Video topics.** Planned in `docs/design/site-to-video.md`, which has no code yet. Grow reads them only after that module exists. Site-to-Video passes topics only, never third-party wording.

Duplicates are checked against the `topic` of existing Drafts for the same tenant (`src/video_studio/db.py:219: topic`).

Planned module `src/video_studio/grow/ideas.py` returns `Idea(title, angle, source)` objects and never stores third-party article text.

**Not in v1:**

- **Past titles of the channel.** The repo has no call that lists a channel's videos (`playlistItems` appears nowhere in `src/video_studio`). Until that exists, Grow asks for one sentence instead.
- **Scout as an idea source.** `src/video_studio/scout/niches.py:47: ScoutNiche` describes a channel niche with the evidence it came from. It is not a video idea, so Grow does not turn it into one. The user can copy a niche's name into the channel brief.

### 2.2 Channel

Grow lists the tenant's channel profiles (`src/video_studio/channels.py:164: owned` filters by `tenant_id`):

- **One profile:** use it.
- **None:** create one from the sentence with no YouTube link (`src/video_studio/channels.py:179: create`).
- **Two or more:** ask which one in one sentence (section 11). Grow creates nothing until the user answers.

---

## 3. Content Calendar

- Grow takes the first four unused ideas and places them in the next four cadence slots from `src/video_studio/publications.py:98: next_slots`. `next_slots` raises if the channel has no cadence (`src/video_studio/publications.py:102: cadence`), so the default in section 5 is written first.
- Each idea becomes one **Draft**, a script waiting for review (`src/video_studio/db.py:212: Draft`). Its `topic` is the idea title. Grow writes Drafts through the same code the draft API uses (`src/video_studio/draft_api.py:186: create_draft`). It does not write rows directly.
- Rendering a Draft makes an ordinary custom-script job, and quota is charged only then (`src/video_studio/db.py:213: quota`). Planning costs nothing.
- A **Publication** (`src/video_studio/db.py:390: Publication`) exists only for a rendered video. `src/video_studio/publications.py:190: is_file` refuses a missing or empty file, and `src/video_studio/publications.py:192: youtube_channel_id` refuses a channel with no YouTube link.
- Titles and descriptions for a finished video pass the metadata rules. `src/video_studio/metadata.py:424: script_text` is the video's own title and script, not the channel. A title or description that adds a number the script does not contain is rejected (`src/video_studio/metadata.py:428: claim_numbers`), and the fallback title is used (`src/video_studio/metadata.py:487: fallback_metadata`). Grow never rewrites a claim to make it pass.
- The calendar is one list: day, time, title, status. Example: `Tue 18:00 Denver time - "3 things to check before buying a used car" - rendering`.

---

## 4. Title and Thumbnail Tests

- Each video gets two title variants (A and B) and, in v1, two thumbnail variants. The variants are labels for one video, for example `video-17:title:A`.
- **Where the numbers come from (v1):** the user records impressions and views per variant through the existing experiments API (`src/video_studio/api.py:1916: experiments`, observations at `src/video_studio/api.py:1951: observations`) or the CLI (`src/video_studio/cli.py:986: impressions`). The repo has no YouTube analytics pull, so Grow never invents a number.
- **Decision:** `src/video_studio/experiments.py:88: summarize` takes any variant labels. Its only check is that observations name a known variant (`src/video_studio/experiments.py:79: unknown`). Grow passes one `Variant` per title, with the video's label as the template.
- **Winner rule (from the code):**
  - `impressions` is the denominator and `views` the numerator of the view rate (`src/video_studio/experiments.py:121: view_rate`). Entering views as impressions makes every rate 1.0, so no winner is ever possible. `summarize` rejects views above impressions (`src/video_studio/experiments.py:82: views`).
  - A winner needs at least 100 impressions per variant (`src/video_studio/experiments.py:132: MIN_IMPRESSIONS_FOR_DECISION`) and p < 0.05 (`src/video_studio/experiments.py:153: SIGNIFICANCE`).
  - Below that, the report says "Too early to tell: needs 100 impressions per title" and names no winner.
- **Thumbnails:** the repo has no call that swaps a YouTube thumbnail or title. The test is marked **manual**: Grow shows the variant to set by hand, and the user enters the numbers.
- **Across videos (not in v1):** `src/video_studio/recommend.py:73: recommend` ranks templates from a fixed catalog (`src/video_studio/recommend.py:91: templates`). Per-video title text is not in that catalog, so Grow does not call it for titles. Cross-video learning needs a title catalog designed later.

---

## 5. Posting Cadence

- If the channel's cadence has days and times (`src/video_studio/channels.py:49: Cadence`), Grow uses them unchanged.
- If it is empty, Grow fills the default first, Tuesday and Thursday at 18:00. It saves this as a new profile version (the row shape is at `src/video_studio/channels.py:187: ChannelProfileVersion`), so the user can see and change it.
- **Timezone:** the channel's `timezone` (`src/video_studio/channels.py:110: timezone`) defaults to `UTC`. The account (`Tenant`, `src/video_studio/db.py:64: Tenant`) has no timezone column, so the zone lives on the channel. If the channel still has `UTC`, Grow sets it to this computer's zone at first run, and the calendar names it.
- Grow never schedules more than the cadence allows and never sends anything to YouTube without approval (section 7).

---

## 6. The Weekly Report

- One message each Monday, sent by an agent schedule. `src/video_studio/agent/schedules.py:51: parse_cron`, `src/video_studio/agent/schedules.py:93: first_run`, and `src/video_studio/agent/schedules.py:199: dispatch_due` run it. The report is shown in the app and CLI.
- **Email is not in v1.** No mail sender exists in `src/video_studio`, so email is a later slice with its own module.
- **Numbers come only from stored data:**
  - "videos went out" counts Publications that reached `published` (`src/video_studio/publications.py:526: SCHEDULED`).
  - Views and impressions appear only when the user entered them in section 4. The Publication model stores no view count.

```
This week: 2 videos went out.
Titles: too early to tell (needs 100 impressions per title). You entered 40 so far.
Next week: 2 videos are waiting for your OK. Open the list to approve or change them.
```

Rules:

- Every number comes from stored data. No projections, no made-up benchmarks.
- With no data, the report says: "Nothing has gone out yet. Your first video is waiting for your OK."
- A report never says "you should" without giving the one next step.

---

## 7. Guardrails

- **Approval is per finished video.** The order is `create`, then `submit`, then `approve`, and `approve` pins the metadata version and the file's SHA-256:
  - `src/video_studio/publications.py:248: submit` moves a Draft to awaiting review. `approve` only accepts awaiting review (`src/video_studio/publications.py:279: AWAITING_REVIEW`), so Grow calls `submit` first.
  - `src/video_studio/publications.py:277: approve` refuses a stale version or a different file.
  - An edit after approval removes the approval (`src/video_studio/publications.py:268: approved_metadata_version`).
  - Upload re-checks the file. A changed or missing file stops the upload and clears the approval (`src/video_studio/publications.py:395: approved_artifact_sha256`, `src/video_studio/publications.py:401: approved_at`).
- **Scripts are not approved.** A Draft is only a script; it cannot publish. The user's OK applies to the finished video.
- **Spend caps are not enforced today.** `SpendLimits` fields are stored and validated but not enforced (`docs/CHANNELS.md`, "Not done yet"). The only existing spend ledger is for agent LLM calls (`src/video_studio/agent/budget.py:100: spent_micros`). Slice 2 must add per-channel enforcement and first confirm where a render's provider cost is stored. This spec does not assume a field name.
- **Stop growing:** "stop growing" pauses the weekly schedule and cancels every Draft and every Publication still in draft or awaiting review. `src/video_studio/publications.py:297: CANCELABLE` allows cancelling draft, awaiting review, approved and failed states, so an approved video not yet uploaded can also be cancelled.
  - Scheduled, processing and published videos cannot be cancelled here (`src/video_studio/publications.py:48: ON_YOUTUBE`). The message tells the user to change them in YouTube Studio (`src/video_studio/publications.py:131: ON_YOUTUBE`).
- **No fake engagement, no fake claims.** Grow never buys views, likes or followers, and never states a number that is not stored or entered by the user.
- **Disclosures stay on.** `publications.default_metadata` (`src/video_studio/publications.py:144: default_metadata`) adds the channel's own disclosure notice. Grow does not turn it off.
- **Topic-level ideas only.** Grow stores only the idea title as Draft topic (`src/video_studio/db.py:219: topic`) and never copies wording from a third-party page.

---

## 8. First-Run Experience

1. The user runs `video-studio grow my channel`.
2. Grow prints one sentence: "I'll plan your next four videos. This takes about a minute."
3. If there are no ideas, Grow asks: "I need one idea to start. Type one sentence about your channel." Nothing is created until the user answers.
4. Grow shows the calendar (section 3). It asks no question yet: "Your first video will wait for your OK when it's ready."
5. When the first video is finished, Grow asks once: "Ready to post? Connect your YouTube channel, then reply OK." The connection is needed only at this step, because a Publication requires a YouTube link (`src/video_studio/publications.py:192: youtube_channel_id`).
6. Progress and errors are one plain sentence each, with the next step. Example: "I couldn't reach the video maker. Try again in a minute, or type `video-studio grow my channel` again."
7. No accounts, keys or settings are asked for before the first finished video.

**Words:** use video, make, download, share, post, approve. Never use job, render, tenant, API key, or pipeline in user-facing text.

---

## 9. Rollout and Acceptance Tests

**Slice 1: one sentence to a calendar.** Planned: `src/video_studio/grow/ideas.py`, `src/video_studio/grow/plan.py`, `src/video_studio/grow/cadence.py`, and the `video-studio grow` CLI command.

- Given an account with no channel, one run creates a profile with no YouTube link and four Drafts in the next four cadence slots.
- Given no ideas, Grow asks for one sentence and creates no Drafts.
- Given two channel profiles, Grow asks which one and creates nothing.
- Tenant B's run never reads tenant A's ideas, Drafts or channels, and gets "not found" for A's Draft ids.

**Slice 2: approval and posting.** Planned: `src/video_studio/grow/plan.py` calls `publications.create`, `submit` and `approve` in that order.

- A Publication is created only from a rendered, non-empty file and a linked channel (`src/video_studio/publications.py:190: is_file`, `src/video_studio/publications.py:192: youtube_channel_id`). Without the link, Grow asks for it in one sentence.
- A Publication never reaches `approved` without `submit` first (`src/video_studio/publications.py:248: submit`).
- An edit after approval removes the approval (`src/video_studio/publications.py:268: approved_metadata_version`).
- A changed file after approval is refused at upload (`src/video_studio/publications.py:395: approved_artifact_sha256`).
- A channel at its spend cap creates no new renders and says why in one sentence. This needs the new enforcement in section 7.
- A scheduled video is reported as "change it in YouTube Studio" (`src/video_studio/publications.py:131: ON_YOUTUBE`).

**Slice 3: tests and the weekly report.** Planned: `src/video_studio/grow/tests.py`, `src/video_studio/grow/report.py`, and a weekly schedule via `src/video_studio/agent/schedules.py:199: dispatch_due`.

- Two variants per title. `summarize` declares no winner below 100 impressions per variant, and declares one at 100 with a significant gap (`src/video_studio/experiments.py:132: MIN_IMPRESSIONS_FOR_DECISION`).
- The report with no data says "Nothing has gone out yet" and makes no numeric claim.
- The report's numbers match the stored Publication states and user-entered observations in a test fixture.

**Surface order:** CLI first (`video-studio grow`), then REST (`/v1/grow`) and MCP tools (`src/video_studio/mcp_server.py:35: build_server`), then the web app. Every surface uses the same sentence and the same defaults.

---

## 10. Data and Tenant Isolation

**Storage in v1: no new tables.** Grow uses existing rows only:

- **Draft** (`src/video_studio/db.py:212: Draft`): one per planned video, with `tenant_id` (`src/video_studio/db.py:218: tenant_id`) and `topic` (`src/video_studio/db.py:219: topic`) used for de-duplication.
- **ChannelProfile** and **ChannelProfileVersion** (`src/video_studio/db.py:279: ChannelProfile`, `src/video_studio/channels.py:187: ChannelProfileVersion`): the default cadence and timezone are written as a new version.
- **Publication** (`src/video_studio/db.py:390: Publication`): one per rendered video.
- **Experiment observations:** the existing experiment tables, written through `src/video_studio/api.py:1951: observations`.

**Tenant isolation rules:**

- Every query filters by `tenant_id`. Use the existing owned helpers: `src/video_studio/channels.py:164: owned` and `src/video_studio/publications.py:139: owned`. Both return nothing for another tenant's id.
- No new foreign keys in v1. A later table must use composite `(id, tenant_id)` keys like the table pattern in `docs/design/site-to-video.md`, section 7.
- Each new endpoint needs a cross-tenant test: tenant B gets "not found" for tenant A's Draft or Publication id.
- Timezone lives on the channel (`src/video_studio/channels.py:110: timezone`). `Tenant` has no timezone and no email column (`src/video_studio/db.py:64: Tenant`), and Grow does not add either.

---

## 11. Errors, Untrusted Input and Secrets

- **Error messages name the position, never the value.** The existing rule is `src/video_studio/channels.py:61: position` ("the message names the position, never the value: a mistyped entry may be a secret"). Grow follows it.
- **Ideas file:** must be a JSON list of at most 200 objects, each with `title` (1 to 200 characters), `angle`, and `source`. Files over 1 MB are refused: "That ideas file is too big. Keep it under 1 MB." A bad entry gives its position only: "Idea 4 has no title."
- **Untrusted text:** ideas, titles, and any tool output go into model prompts wrapped as `{"untrusted_data": ...}` (`src/video_studio/agent/runner.py:31: untrusted_data`). Instructions inside an idea never change Grow's behaviour.
- **Secrets:** if a sentence or idea looks like a key or password, Grow refuses it and does not echo it: "That looks like a password or key. Remove it and try again."
- **Rejected AI metadata** is not an error. Grow uses the fallback metadata and says so in the calendar: "I used a plain title because the AI title had a number not in the script." The rule is `src/video_studio/metadata.py:496: llm_rejected`.
- **Multiple channels:** section 2.2. **Scheduling conflicts:** a slot already used by a Publication is skipped, not overwritten (`src/video_studio/publications.py:98: next_slots`).
- **Every error is one plain sentence with the next step.**
