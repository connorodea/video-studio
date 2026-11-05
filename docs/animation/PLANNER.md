# Content-planning assistant (`au plan`)

`au plan` starts one session on an OpenAI Agents API agent, "Faceless YouTube Content Planning
Assistant", streams the session to the terminal, and saves the agent's final JSON plan to
`out/plans/<slug>.json`. The agent can call one function tool, `faceless_youtube_video_automation`,
which runs this project's real pipeline only when you pass `--execute-tools`.

## Setup

```
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e . pytest
export OPENAI_API_KEY=...            # never commit it; the planner reads it from the environment
```

Do not set `ANTHROPIC_*` or `OPENAI_BASE_URL` for this command. The planner creates its
`AsyncOpenAI` client with `project="proj_g5Rl9ogUI9VziduOr2slLeDg"`.

## Run

```
au plan                                             # default message, dry-run tool
au plan "Plan a 5-minute explainer about compound interest"
au plan "..." --execute-tools                       # the agent's tool runs the real pipeline (costs money)
au plan --help
```

Without `--execute-tools`, the function tool only reports what it would run. It makes no
pipeline call and writes nothing under `out/`.

## Files

| Path | What |
|---|---|
| `animationunlimited/planner/agent_definition.json` | The agent definition, copied byte-for-byte from the lane file. Edit this to change the agent. |
| `~/.config/animationunlimited/planner_agent.json` | Agent-ID cache, keyed by the SHA-256 of the definition (canonical JSON, key order ignored). Unchanged definition: the cached agent is reused, after a `retrieve` check. Changed definition: a new agent is created and the earlier entry is kept. |
| `out/plans/<slug>.json` | The agent's final structured JSON (`text.format` `json_schema` from the definition). A second plan with the same title gets `-2`, `-3`. |
| `out/<topic-slug>/planner_script-<UTC time>.txt` | The narration the agent sent to the pipeline, when `--execute-tools` runs the pipeline. Kept as a record. |

The Agents API has no version resource. A changed definition therefore gets a new agent ID, and
the earlier agent is left as it was.

## Environment and runtime choice

- **Environment: `{"type": "none"}`.** The Agents API docs say `none` fits agents that do not run
  commands or touch local files. This agent only calls our function tool, which runs in our own
  Python process, and uses hosted web search. A sandbox would add cost and a self-hosted executor
  for no benefit. If the agent later needs to run code or read files, switch to `openai_hosted`
  (or a self-hosted executor, which needs `codex exec-server`; see the Agents API docs).
- **Agent: reusable**, created with `client.beta.agents.create(...)`, referenced by
  `agent_id` at session creation.
- **Model check:** before use, `client.models.list()` must list `gpt-6-luna`. If it does not, the
  planner prints the available gpt models and stops. Set `AU_PLANNER_MODEL=<one of them>` to run
  with that model. The override is printed as a WARNING. Nothing is swapped silently.

## SDK surface used (openai 3.46.0)

| Call | Purpose |
|---|---|
| `AsyncOpenAI(api_key, project, max_retries=3)` | Client. The SDK retries 408/409/429/5xx and connection errors. |
| `client.models.list()` | Model check. |
| `client.beta.agents.retrieve(id)` / `client.beta.agents.create(**definition)` | Reuse or create the agent. |
| `client.beta.agents.sessions.create(agent_id=, environment={"type":"none"}, input=, stream=True, tool_handlers={...})` | Start the session and stream it. `tool_handlers` makes the SDK run the function tool and submit its result. |
| `stream.with_result_collection()` / `await stream.get_final_result()` | Final answer text after the stream ends. |

Events printed: `agent.session.created`, `agent.session.environment.*`,
`agent.session.turn.created`, `agent.session.turn.reasoning_summary_text.delta` / `.done`,
`agent.session.turn.output_text.delta` / `.done`, `agent.session.turn.item.added` / `.done`
(function calls, `web_search_call`, `function_call_output`), `agent.session.requires_action`,
`agent.session.idle`, `error`, `agent.session.turn.failed` / `.cancelled`, `agent.session.failed`.

## Errors

Each error prints one actionable line and exits 1 (2 when `OPENAI_API_KEY` is unset):
auth (401), permission (403), not found (404), rate limit (429, after SDK retries), invalid model
(400), network drop or timeout, server error (5xx), and a turn that failed or was cancelled. A
connection drop during a turn is not retried, because it could run the turn twice.

## The function tool

`faceless_youtube_video_automation` has the schema in `agent_definition.json`. Arguments are
checked against that schema: required keys, types, no extra keys, non-empty `video_topic`.

- `script` becomes `--script <file>`. Empty means the director writes the narration.
- `background_music` becomes `--music` only when it is a local file that exists.
- `voice_over`, `visual_assets` and `upload_channel` are reported in `notes` as ignored. This
  pipeline makes its own narration and images, and has no upload.
- Execute mode calls `animationunlimited.cli.main(["make", topic, "--script", file, "--backend",
  "preview", "--max-images", "8", ...])` in a worker thread. `--max-images 8` is a cost cap.
- **Upload is not implemented.** Every result has `"uploaded": false, "reason": "upload not
  implemented"`, in dry-run and execute mode alike.

## Costs

- **Agent session:** billed at the selected model's API rates, plus standard rates for hosted tools
  such as web search (Agents API docs, "Pricing"). The per-token price of `gpt-6-luna` was not
  checked, so the cost of a session is unverified.
- **Pipeline (`--execute-tools` only):** the OpenRouter director and image calls. The README gives
  about $0.08 per image. `--max-images 8` caps images at about $0.64, plus director and TTS calls.
  Dry run costs nothing beyond the agent session.
- **Data:** the Agents API docs say it does not support Zero Data Retention. Prompts and plans go to
  OpenAI. Do not send private material.

## Tests

`tests/test_planner_*.py` mock the OpenAI client and the pipeline. No test touches the network or
renders video.

```
.venv/bin/python -m pytest -q tests/test_planner_registry.py tests/test_planner_tools.py tests/test_planner_session.py
```

## Live run

Run on 2026-11-04 (MST), one session, default message, no `--execute-tools`. Command:

```
au plan
```

First 40 lines of streamed output, verbatim (the `[session] created` line was blank in this run; the session-ID fix is below):

```text
[model] gpt-6-luna is available to this project
[agent] created agent_43c415363fb74941b49480e0fc4af4ae10066ee4959a498683 (definition b5a4eb8f7c33), cached in /Users/connorodea/.config/animationunlimited/planner_agent.json
[tools] faceless_youtube_video_automation: dry run (no pipeline)
[session] starting on agent_43c415363fb74941b49480e0fc4af4ae10066ee4959a498683, message: 'Plan a 10-minute short_reflection video about letting go of control.'
[session] created 
[turn] started
[reasoning]
**Planning video script**

I need to keep a word budget in mind and ensure the response is in the exact JSON schema with the specific fields. The script should be around 1000 to 1100 words, ideally, and I could create visuals to map out the segments. I shouldn't expose the reasoning behind this choice. For the 10-minute video, I’ll aim for concise content that promotes retention while considering that 10 minutes of narration might be around 1000 words, taking longer pauses into account. So, let’s draft the script to be about 950 words.
[reasoning]
**Planning a video script**

I'm thinking of formulating a 10-minute script, aiming for around 1020 words. It seems important to include visual instructions that align with each section of the script. I'll keep it simple, using objects, landscapes, and shadows instead of faces or people. Plus, I want to present everything in the first person without being on-camera. It feels like a good approach for engaging the audience!
[answer]
{
  "background_music": "Gentle ambient piano with soft, warm pad",
  "editing_notes": "Target a 10-minute runtime with a calm narration pace of about 105–115 words per minute and brief pauses between sections. Use slow dissolves, subtle camera movement across still images, and restrained on-screen text for key phrases. Keep the mix spacious, with music low beneath the narration. All visuals should remain faceless.",
  "video_script": "[0:00–0:50 | Opening]\nThere is a quiet kind of exhaustion that comes from trying to hold everything in place. The plan. The timing. The way someone responds. The outcome you hope for. You may tell yourself that if you think far enough ahead, prepare carefully enough, or stay alert enough, nothing will go wrong.\n\nBut life does not become predictable just because we are tired. And sometimes, the effort to control every detail takes us away from the one thing we can meet directly: this moment.\n\nThis is a reflection on letting go of control—not giving up, and not pretending that nothing matters. Just noticing what is yours to carry, and what was never yours to hold.\n\n[0:50–2:05 | The grip]\nControl often begins with a reasonable wish. We want to feel safe. We want to avoid hurting someone or being hurt. We want our work to go well, our choices to make sense, and the people we love to be okay.\n\nSo we begin preparing for every possibility. We replay a conversation, searching for the perfect thing we should have said. We imagine how a decision might unfold, then try to solve each version before it happens. We look for certainty in places where there can only be a little more information, and then a choice.\n\nFor a while, this can feel like care. It can feel like responsibility. But notice the cost when the mind never gets to put the problem down. The body stays braced. The present becomes a waiting room for a future that may not arrive as imagined.\n\nYou do not have to judge yourself for gripping tightly. The grip may have been an attempt to protect something tender. You can thank that part of you for trying—and still consider whether it is time to loosen your hand.\n\n[2:05–3:20 | What is yours]\nLetting go does not mean doing nothing. There are choices you can make, words you can offer, boundaries you can set, and care you can give. Your effort matters. Your attention matters.\n\nBut there is a difference between taking responsibility for your part and trying to control the whole story. You can prepare for a conversation; you cannot script another person’s response. You can make a thoughtful decision; you cannot guarantee every consequence. You can show up with honesty; you cannot make everyone understand you.\n\nTry asking yourself: What is actually mine to do here? Perhaps it is to send the message, ask the question, finish the task, or rest before deciding. Then ask: What am I trying to make happen that is outside my reach?\n\nThe first question points toward action. The second can reveal where effort has turned into struggle. You can take the action that belongs to you without demanding that it control everything that follows.\n\n[3:20–4:45 | The space between effort and outcome]\nPicture a seed placed in good soil. You can water it. You can make room for light. You can protect it from what is within your control. But you cannot open the seed and command it to grow by morning.\n\nMany parts of life are like that. We offer effort, then wait. We speak, then allow words to land. We begin, then give the work time to become what it can become. The waiting may feel uncomfortable because it asks us to remain present without receiving a guarantee.\n\nIn that space, the mind may return to its familiar task: checking, predicting, revising. When you notice it, you do not need to force every thought away. You might simply name what is happening: “I am trying to secure an outcome.” Then take one slow breath and come back to what is here—the chair beneath you, the quiet in the room, the next small thing you can do.\n\nThe outcome still matters. You are simply making room for the fact that it is not fully yours to command.\n\n[4:45–6:05 | Letting uncertainty be present]\nUncertainty is not always a sign that you have missed something. Sometimes it is the honest shape of a situation that has not yet unfolded.\n\nWe can make uncertainty harder by treating it as an emergency. Every unanswered message becomes a verdict. Every delay becomes a warning. Every open possibility becomes a problem that must be closed immediately.\n\nWhen you can, pause before deciding what uncertainty means. There may be more than one explanation. There may not be enough information yet. You may be able to wait until you are rested, or until a real next step becomes clear.\n\nWaiting is not always passive. It can be a deliberate choice to avoid acting from panic. It can be a way to let the facts arrive before the story grows around them.\n\nYou might tell yourself: “I can meet the next part when it comes.” Not because you know exactly what will happen, but because you can return to the present and respond one step at a time.\n\n[6:05–7:25 | A small practice]\nIf it feels comfortable, take a moment now. Let your shoulders drop a little. Let your hands rest without making them hold anything.\n\nThink of one situation that has been occupying your mind. Name it in a few words. Now ask: What part of this is mine to do today?\n\nLet the answer be small and specific. Make the call. Write down the question. Take a break. Ask for help. Or perhaps the next step is to wait, because there is nothing useful to force right now.\n\nThen name one part you cannot control. It might be another person’s decision, the timing, or whether the outcome matches what you hoped for. You do not have to like that uncertainty. Just see it clearly.\n\nTake a slow breath. On the exhale, imagine setting down the demand to solve the entire story at once. Keep the action that belongs to you. Release, just for this moment, the rest.\n\n[7:25–8:40 | Returning to life]\nLetting go is rarely one grand decision. More often, it is a practice of noticing the grip and softening it again and again.\n\nYou may loosen your hold in the morning and tighten it by afternoon. You may accept what you cannot change, then find yourself bargaining with it later. That does not mean you have failed. It means you are human, and the old habit is familiar.\n\nEach time you notice, you have another opportunity to choose where your attention goes. Toward the next useful action. Toward someone you can listen to. Toward a meal, a walk, or a moment of quiet. Toward the life that is happening while you wait for the rest to become clear.\n\nPeace does not require you to stop caring. It may begin when care no longer has to carry the impossible job of guaranteeing an outcome.\n\n[8:40–10:00 | Closing reflection]\nPerhaps there is something you can do today. Do that with care. Perhaps there is something you can only wait for. Let the waiting be part of the day, rather than the whole day.\n\nYou are allowed to hope for a certain outcome. You are allowed to make plans. And you are allowed to admit that some parts of life will remain beyond your reach.\n\nSo, when you notice yourself gripping tightly, pause. Ask what belongs to you. Take that next step with as much steadiness as you can find. Then let the rest unfold without requiring yourself to know its ending in advance.\n\nYou do not have to hold the whole future in your hands to care for what is here. For now, one breath, one choice, one moment is enough.",
  "video_title": "Letting Go of Control: A 10-Minute Reflection on What You Can Release",
  "visual_instructions": [
    {
      "script_segment": "[0:00–0:50 | Opening]",
      "visual_description": "Begin on a close-up of rain tracing a window, then cut to a still tabletop with a closed notebook and a cup of tea. Use a slow push-in and cool morning light. Briefly display the caption “What is yours to carry?” Avoid visible people, silhouettes, and reflections."
    },
    {
      "script_segment": "[0:50–2:05 | The grip]",
      "visual_description": "Show a calendar with several blank spaces, a pen hovering above an unwritten page, and clouds moving quickly across a wide sky. Add a subtle animated loop of a line being drawn and erased. Use short on-screen phrases such as “prepare,” “replay,” and “predict,” then let them fade."
    },
    {
      "script_segment": "[2:05–3:20 | What is yours]",
      "visual_description": "Use a simple two-column animation labeled “My part” and “Beyond my control.” Populate it with placeholder examples: [one action] and [someone else’s response]. Cut to a phone screen showing a draft message without names or identifying details, then to a hand-free shot of a door opening into daylight."
    },
    {
      "script_segment": "[3:20–4:45 | The space between effort and outcome]",
      "visual_description": "Show a seed in dark soil, water soaking into the earth, and time-lapse footage of a small sprout emerging. Use gentle, natural color grading. Overlay the words “[effort]” and “[time]” briefly, then transition to leaves moving in a soft breeze."
    },
    {
      "script_segment": "[4:45–6:05 | Letting uncertainty be present]",
      "visual_description": "Show an empty path disappearing into morning fog, a clock face without an emphasized time, and a quiet shoreline as the tide moves in and out. Keep cuts slow. Display the caption “Wait for what is clear” over negative space; avoid dramatic storm imagery."
```

Full run ended with `[session] idle`, `[saved] out/plans/letting-go-of-control-a-10-minute-reflection-on-what-you-can.json`, exit code 0.
The saved file has the six schema keys: `background_music`, `editing_notes`, `video_script`, `video_title`, `visual_instructions`, `voiceover_style`.

What this run did **not** show:

- No `web_search` item and no function call appeared in this run. Those event paths are unit-tested with mocked events only.
- The function-tool round trip against the live API was not exercised. `--execute-tools` was never run live, by design.
- After this run, the `[session] created` line was changed to print `session.id`. The fix is covered by a mocked test. The live run was not repeated.
