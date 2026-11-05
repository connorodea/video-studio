# Script Structure Reference: Two Faceless Reflection Videos

Purpose: give an LLM director enough structure to write new, original scripts in two formats.

- **short_reflection**: about 10 minutes, based on v1.
- **long_listicle**: about 2 hours, N numbered signs, based on v2.

Sources (all in `/private/tmp/claude-501/ytref/`):
- v1: "The Moment You Know It's Done, Everything Changes" (609 s, 1,404 words after cleaning).
- v2: "Signs Your Psyche Developed Gifts Most People Don't Have - Carl Jung" (8,577 s, 18,699 words after cleaning, 16 chapters).

## 0. Method and limits (read first)

- Captions are YouTube auto-captions. They were de-duplicated (rolling lines removed, `<c>` tags stripped). `[music]` tags were removed from counts.
- Word counts use whitespace tokens on the cleaned text. The raw caption count for v2 was 18,980 because it includes `[music]` tags.
- The sample is two videos. Treat every pattern as a starting pattern, not a law.
- Speech rate: v1 about 138 words per minute; v2 about 131 words per minute.
- Paragraph breaks are not in captions. Rhythm below uses pauses of 0.8 s or more after sentence ends as a proxy.
- Syllable counts and reading grades use a heuristic. Treat them as approximate.
- v2 thumbnail is not in the files. Only v1's thumbnail was provided and it was viewed directly.
- v2 contains named "viewer" anecdotes that read as true stories. They are unverified. The director must not copy that practice (see hard rules, section 6).
- Jung quotes in v2 were not checked against primary editions.

### Key findings (short)

- v1 and v2 are two formats, not two versions of one video.
- v2 promises **15 signs** in the description, hook, and conclusion. It delivers **14 numbered chapters**. Count mismatch. The template fixes this by making N a single parameter.
- v1 has **no spoken call to action**. Its subscribe and like request lives only in the description. v2 has five spoken engagement prompts.
- v1 uses second person heavily (83 per 1,000 words). v2 uses it less (30 per 1,000) and uses third-person examples more.
- v2's illustrative people are presented as real viewers. New scripts must label examples as composites.

---

## 1. Macro structure

### 1A. v1 format: short_reflection (609 s)

Timeline with approximate timestamps and word counts from timed captions:

| Beat | Time | Words (approx) | Function | Signature move |
|---|---|---|---|---|
| Pre-speech | 0:00–0:10 | 0 | Music only | None |
| **Hook** | 0:10–1:43 | 225 | Name the state, expose the waiting trap, pivot | "Not because X, but because Y"; list of waiting patterns; "But what if..." |
| B1 Define the quiet version | 1:43–2:30 | 106 | Redefine the core idea as calm, not effort | "Most people imagine..."; "Think about something you've already accepted" |
| B2 Character sketch | 2:30–3:22 | 126 | Person with the problem, then the shift | "Imagine someone who..."; "Then something shifts." |
| B3 Visualization | 3:22–4:01 | 97 | Sensory, ordinary scene of the desired state | "Imagine an ordinary moment..."; "Let that experience feel natural" |
| B4 Everyday analogy | 4:01–4:48 | 114 | Mid-process mess is not failure | "Imagine [renovation]..."; "If you judge the whole by that moment..." |
| B5 Inner-voice reframe | 4:48–5:34 | 97 | Fear line in quotes, then reframe | "Suppose you're..."; "Your mind might whisper..."; "But what if you didn't accept..." |
| B6 Concept contrast | 5:34–6:16 | 90 | Define the core distinction in two lines | "This is the difference between X and Y." |
| B7 Personal recall | 6:16–6:54 | 90 | Audience recalls own experience | "You've probably experienced..."; "Maybe you were..." |
| B8 Practical step | 6:54–7:37 | 97 | Ordinary action, no drama | "Now imagine approaching..."; "Not every action needs to feel dramatic." |
| B9 Natural metaphor | 7:37–8:17 | 96 | Nature image as the model | "A seed doesn't need to..."; "Your responsibility is to..." |
| B10 Freedom line | 8:17–8:30 | 27 | One-sentence thesis of freedom | "Eventually, you begin to realize..." |
| B11 Reflection questions | 8:30–8:54 | 60 | Three questions, pause for thought | "So, take a moment..."; three "What/How" questions |
| B12 Recap and close | 8:54–9:57 | 150 | Restate the thesis, negate the myth, title echo | "You don't need..."; "Because the moment you know it's done..."; closing tagline |
| Tail | 9:57–end | 10 | Silence or music | None |

Notes:
- Title phrase echoed in the recap. The closing tagline repeats the title's payoff ("everything changes").
- No named people, no authority citations, no quotes. Examples are generic "someone" or "you."
- Five "Imagine" or "Now imagine" openers drive the beats.
- Spoken call to action: none. Description carries "share, like, comment, subscribe, and hit the notifications bell."

### 1B. v2 format: long_listicle (8,577 s, 2 h 23 min)

Chapter map. Words are cleaned counts. "Concept" is the Jungian or framework term the chapter is built on. "Named example" is the anecdote.

| # | Time (min) | Length (min) | Words | Concept (inferred from text) | Named example | Spoken CTA |
|---|---|---|---|---|---|---|
| Hook | 0:00–2:10 | 2.2 | 257 | Question hook, negation, promise, instruction | none | none |
| 1 | 2:10–11:14 | 9.1 | 1,270 | Persona (role identity) | 1 (David, 52, ex-executive) | none |
| 2 | 11:14–21:21 | 10.1 | 1,317 | Complex (autonomous reaction) | 1 (Achilles, from the Iliad) | "Leave the word [notice] in the comments" at 20:51 |
| 3 | 21:21–31:08 | 9.8 | 1,266 | Shadow (unattractive quality) | 2 (Elena, Maya) | none |
| 4 | 31:08–40:57 | 9.8 | 1,310 | Projection of self-image | 2 (Daniel, Claire) | none |
| 5 | 40:57–51:28 | 10.5 | 1,364 | Projection (inside vs. outside) | 1 (Streisand effect, public) | "Share that experience in the comments" at 51:01 |
| 6 | 51:28–61:21 | 9.9 | 1,272 | Affect (emotion as information) | 2 (Laura, Sophie) | none |
| 7 | 61:21–71:15 | 9.9 | 1,298 | Dreams (compensation) | 1 (Michael) | none |
| 8 | 71:15–80:57 | 9.7 | 1,258 | Feeling function (value) | 1 (Mary, biblical) | none |
| 9 | 80:57–91:29 | 10.5 | 1,306 | Archetypes, collective patterns | 1 (Rebecca) | "Leave a like on the video" at 91:12 |
| 10 | 91:29–101:08 | 9.7 | 1,297 | Active imagination | 1 (Thomas, a story) | none |
| 11 | 101:08–111:03 | 9.9 | 1,271 | Intuition | 2 (Lisa; Jobs/Xerox, public) | none |
| 12 | 111:03–121:18 | 10.3 | 1,361 | Coincidence (synchronicity-style) | 1 (Sarah) | "Share your answer in the comments" at 121:03 |
| 13 | 121:18–131:26 | 10.1 | 1,338 | Transcendent function (third path) | 1 (Hakuin, Zen parable) | none |
| 14 | 131:26–140:59 | 9.5 | 1,268 | Individuation (ego vs. larger self) | 1 (Rachel) | none |
| Conclusion | 140:59–142:57 | 2.0 | 246 | Metaphor (reading a language), recap, CTA | none | "Share the video... subscribe" at 142:23 |

Stats for the 14 numbered sign chapters:
- Words per sign chapter: mean 1,300; median 1,298; range 1,258–1,364.
- Duration per sign chapter: mean 9.9 minutes; range 9.1–10.5.
- Whole video: 18,699 words. Hook 257, signs 18,196, conclusion 246.
- Named people appear in 14 of 14 sign chapters (one or two each). Sign chapters have 1–2 named examples; the count includes public figures and myths.

Placement of spoken CTAs: at 95–98% through chapters 2, 5, 9, and 12. Each sits at the end of the chapter, just before the next "Number N" lead-in. The conclusion carries the final CTA.

#### Internal recipe of a v2 sign chapter (template for each Number block)

Each chapter follows the same beats. Approximate word share in brackets.

1. **Label** `[1%]`. Spoken "Number N." then a second-person sign statement. The on-screen chapter title is that statement in capitals. Seven of 14 titles begin "YOU RECOGNIZE."
2. **Premise** `[10%]`. "There is a subtle ability that often appears when..." Plain definition with no jargon.
3. **Thinker anchor** `[12%]`. "In Carl Jung's [framework], [concept] helps us understand this." Plain explanation of the concept. Often one attributed quotation.
4. **Everyday scenarios** `[18%]`. Two or three second-person situations: "You are arguing and suddenly..." "You enter a meeting and notice..."
5. **Named example** `[20%]`. One short story, with age, setting, the turn ("Then..."), and the insight.
6. **Reframe** `[15%]`. "What X develops is not [common misreading]. What changed is that [precise capacity]."
7. **Image** `[7%]`. One metaphor reused as a hook for the closer: an access card, a mask, a bud, a language.
8. **Limit statement** `[5%]`. "Nothing in these moments guarantees that you are right." Keeps the claim honest.
9. **Closer** `[7%]`. One of five types (see below).
10. **Comment prompt** `[optional, 2 sentences]`. Only at chapters 2, 5, 9, and 12.

Closer types observed (use a different one each chapter where possible):
- **Reprise** of an image or phrase from the opening.
- **Aphorism** that names the capacity as one of the "most difficult forms" of something.
- **Audience link**: "Your story may help someone else pause..."
- **Evaluation**: "...shows that your relationship with [X] has become deeper."
- **Limit**: restates uncertainty.

### 1C. Hook and conclusion specifics

v2 hook (0:00–2:10, 257 words) runs in this order:
1. Recognition question about noticing what others overlook.
2. Negation frame: not prediction, not mind-reading, not supernatural ability.
3. Deflation: such abilities rarely look like gifts.
4. Authority and concept: one named thinker, one concept.
5. Promise with a count ("15 signs"). Count mismatch with the body.
6. Instruction: give the listener one question to carry through the list.

v2 conclusion (246 words) runs in this order:
1. Extended metaphor (learning to read a language).
2. Restate the question from the title.
3. Answer: the list of signs, not intelligence or special powers.
4. Summary of capacities in one sentence.
5. Share and subscribe.
6. Final restatement: the goal is recognizing capacities, not proving difference.

---

## 2. Rhetorical devices (per 1,000 words)

Counts use cleaned text. v1 = 1,404 words; v2 = 18,699 words.

| Device | v1 count | v1 per 1k | v2 count | v2 per 1k | Notes |
|---|---|---|---|---|---|
| Second person (you, your, yourself, you're, you've) | 117 | **83.3** | 570 | **30.5** | v1 is direct address; v2 mixes "you" with third-person examples |
| "Imagine" / "Now imagine" (visualization) | 6 | 4.3 | 13 | 0.7 | v1 signature beat |
| "What if" (incl. "But what if") | 4 | 2.9 | 0 | 0.0 | v1 pivot device; 2 of 4 are "But what if" |
| "But what happens when" | 0 | 0.0 | 3 | 0.2 | v2's equivalent pivot |
| "Not X, but Y" (within a sentence) | 3 | 2.1 | 35 | 1.9 | Contrast device in both |
| Rhetorical questions (any "?") | 7 | 5.0 | 27 | 1.4 | v1 asks more; v2 answers its own questions |
| Hedges (may, might, could, perhaps, maybe) | 10 | 7.1 | 152 | 8.1 | Both hedge; v2 hedges to protect a claim |
| Inclusive "we / us / our / let's" | 0 | 0.0 | 78 | 4.2 | v2 only |
| First person "I" | 0 | 0.0 | 57 | 3.1 | v2 only (in named anecdotes and Jung quotes) |
| Quoted speech (quotation marks) | 1 | 0.7 | 64 | 3.4 | v2 uses quotes for Jung, anecdotes, dialogue |
| Authority citation (Jung) | 0 | 0.0 | 43 mentions | 2.3 | v2 cites Jung by name in each sign |
| Named people, myths, parables | 0 | 0.0 | about 30 distinct names | — | 14 of 14 sign chapters contain one or two; includes Iliad figures, biblical references, public figures |
| Sentence openers repeated (top 2-word opener) | "You don't" ×5 | — | "This is" ×21 | — | Anaphora in both |

Device patterns in detail:
- **Second person.** v1 opens with "you" in most beats. Example shapes: "You don't...", "You simply...", "You begin...".
- **"But what if..."** is v1's turning point, used at 1:19 and again later as a pivot inside a scenario. v2 has no "What if" lines. Its pivots are "But what happens when..." (3 uses) and "But what..." openers.
- **Contrast "not X but Y"** appears in both. v1: "Not because your circumstances have improved..., but because something within you has settled." v2 uses it in the hook and in each reframe.
- **Repetition / anaphora.** v1: "waiting for..." list (four items). v2: "You recognize..." used as the title of 7 of 14 chapters.
- **Rhetorical questions.** v1 asks questions in the close (B11) and in the pivot. v2 asks them at chapter openers and in the comment prompts.
- **Named people and myths.** v1 has none. v2 uses at least one named person or myth in every sign chapter. These include Iliad figures, a Zen parable, biblical references, and public-figure examples (the Streisand effect; Jobs and Xerox).
- **Authority citation.** v2 names the thinker early in each chapter. Most chapters include one attributed quotation. These were not verified (see section 0).

---

## 3. Sentence length, rhythm, and vocabulary

| Metric | v1 | v2 |
|---|---|---|
| Sentences | 102 | 1,034 |
| Mean words per sentence | **13.8** | **18.1** |
| Median words per sentence | 12.5 | 17 |
| Standard deviation | 6.4 | 9.9 |
| Share under 10 words | 26.5% | 17.5% |
| Share over 30 words | 1.0% | 10.8% |
| Speech rate (words per minute) | 138 | 131 |
| Flesch reading ease (heuristic) | 48 | 53 |
| Flesch-Kincaid grade (heuristic) | 9.9 | 10.4 |
| Average word length (characters) | 5.32 | 4.78 |
| Share of words with 3+ syllables | 19.2% | 15.8% |
| Lexical variety (moving TTR, window 500) | 0.555 | 0.499 |
| Breath-pauses (0.8 s+, after sentence end) per minute | 7 to 8 | about 6 |
| Music tag count (captions) | 2 | 260 (about 14 per 1,000 words) |

Rhythm:
- Captions carry no paragraph marks. Pause-based breaks come every 8–10 seconds. Median between breaks: 17–18 words.
- v1 beats run 40–50 seconds each. v2 chapters run 9–10 minutes each.
- v2 has a continuous music bed. The script itself has no music cues.

Vocabulary:
- Plain words, about grade 10. Technical terms appear only as named concepts (persona, complex, shadow, projection, archetype, individuation). Each is defined in one or two sentences on first use.
- Top content words, v1: something, moment, life, become, begin, longer, feel, desire, familiar, problem.
- Top content words, v2: life, still, become, person, something, psyche, recognize, simply, ability, image, feeling, story.
- Intensifiers are heavy in v2 ("very" 84 times, "simply" 53). Keep them under control.
- Recurrent abstract nouns: "awareness", "capacity", "ability", "inner world". Keep them concrete in each sentence.

Short-sentence rule for v1 style: about one sentence in four is under 10 words. Use short sentences for turns and emphasis, long sentences for explanation.

---

## 4. Title, description, tags, and thumbnail formulas

### 4A. Title

- **v1 formula**: `The Moment You [realize/know] [state], [payoff clause]`
  - Example shape: "The Moment You [X], Everything Changes."
  - Eight words. No number. Title case. Payoff claim is short and broad.
- **v2 formula**: `Signs Your [subject] [verb phrase] [promise phrase] - [named authority]`
  - Example shape: "Signs Your [Noun] Developed [Gifts] Most People Don't Have - [Name]."
  - Eleven words. Curiosity gap ("most people don't have") plus named authority after the hyphen.
  - Caveat: the body says these are not supernatural. Keep the title to "capacities" or "signs" unless the body delivers the claim.
- **Director rule**: put the number of signs in the title only if it matches the body.

### 4B. Thumbnail text (v1 verified; v2 not provided)

- **v1 thumbnail**: white background. Left 55%: three stacked lines of black condensed serif capitals. Middle line in **red**: "IT'S / **ALREADY** / DONE." Right side: a line-art head in profile with a black interior, a black four-point star at the eye, and a white four-point star inside the head, joined by a beam.
- **Text formula**: 2–3 words in capitals, one emphasis word in red, stacked. Emphasis word is the claim's key word.
- **Image formula**: line art, not photos, no face close-up. One symbol of inner state (star, light, beam).
- v2 thumbnail is not in the provided files. Do not assume its style.

### 4C. Description

- **v1 description (217 words)**:
  1. Paragraph 1 (3–4 sentences): promise, then keyword phrases, then a closing question.
  2. Paragraph 2: thank-you boilerplate.
  3. Paragraph 3: share, like, comment, subscribe, notifications bell.
  4. Contact line.
  5. Three hashtags.
  6. Support links (membership, coffee, podcast).
  7. Music credit block.
- **v2 description (304 words)**:
  1. Paragraph (5 sentences): "In this video, we explore [authority]'s insights into N subtle [things]." Then verbs of benefit: learn, notice, question, understand, distinguish, listen, discover.
  2. "KEY MOMENTS" timestamp list with uppercase chapter titles, one per line, including the conclusion.
  3. Four hashtags.
- **Director rule**: description carries the list of N timestamps for long_listicle. Keep N identical in title, hook, description, and conclusion.

### 4D. Tags

- **v1 (42 tags)**: broad mix of head terms (manifestation terms), long-tail phrases ("power vs force", "bridge events", "wish fulfilled"), emotional states (peace, freedom, abundance), and one tag ("subliminal") that may mislead. Avoid misleading tags.
- **v2 (5 tags)**: name variants of the authority ("jung", "carl jung", "carl gustav jung") plus two broad topics ("philosophy", "psychology"). Short and precise.
- **Recommended**: long_listicle uses authority name variants plus two broad topic tags. short_reflection uses 15 to 25 phrases: the core concept, the emotional state, and two or three long-tail phrases.

---

## 5. Reusable script templates

Placeholders: `{curly}` = fill with content. `[SECTION]` = section label (do not speak it). Word budgets are targets.

### 5A. Format: short_reflection (about 1,400 words, about 10 minutes)

```
TITLE: The Moment You {notice a state}, {payoff clause}
DESCRIPTION: {see 4C, v1 pattern}
TAGS: {15-25 phrases}

[HOOK] ~220 words, 0:10 to 1:45
  H1  State the recognizable moment in one sentence.
  H2  Negation contrast: not {external cause}, but {internal shift}.
  H3  Name a list of 3-4 things the viewer waits for (parallel structure).
  H4  Expose the cost: they have placed {X} on the far side of {condition}.
  H5  Add the trap: every step closer brings a new condition.
  H6  Pivot question: "But what if {reframe}?"
  H7  Second question that states the thesis.
  H8  Thesis line + "That's where the real change begins."

[B1] Define the quiet version ~110 words
  - "Most people imagine {common misconception}."
  - "But {accurate version} is often quieter."
  - Anchor: "Think about something you already accept about yourself."
  - Contrast: "You don't {effort}. You simply {state}."

[B2] Character sketch ~130 words
  - "Imagine someone who {years of pattern}."
  - Three short lines of pressure ("Every X feels Y.")
  - "Then something shifts." Then three "They can..." lines.
  - "Nothing outside has necessarily changed, but {response} is different."

[B3] Visualization ~100 words
  - "Imagine an ordinary moment in that life."
  - One concrete everyday scene, three sensory details.
  - "Let that feel natural rather than distant."

[B4] Everyday analogy ~115 words
  - "Imagine {process with a messy midpoint}."
  - "If you judge the whole by that moment, you might think {false conclusion}."
  - "Some parts of {process} do not resemble the finished result."

[B5] Inner-voice reframe ~100 words
  - "Suppose {ordinary setback}. Your mind might whisper, '{short fear line}'."
  - "But what if you did not accept that interpretation?"
  - "You don't have to pretend {problem is not real}. You only need not give it {authority}."

[B6] Concept contrast ~90 words
  - "This is the difference between {A} and {B}."
  - "{A} tries to {control}. {B} lets you {stay steady}."

[B7] Personal recall ~90 words
  - "You've probably experienced {moment of letting go, answer appeared}."
  - "Maybe you were {struggling}. Then you {stepped away}. Suddenly {simple idea}."

[B8] Practical step ~100 words
  - "Now imagine approaching {goal} from that same state."
  - "Instead of {busy trap}, you begin asking {what matters}."
  - "Not every action needs to feel dramatic." + 2 ordinary actions.

[B9] Natural metaphor ~100 words
  - One image from nature (seed, garden, tree).
  - "Your responsibility is to {tend}, {notice}, and {choose}."

[B10] Freedom line ~40 words
  - "Eventually, you realize that {freedom}." One sentence.

[B11] Reflection ~70 words
  - "So, take a moment and think about {target}."
  - Three questions: "How would you {A}? What would you {B}? What {action} would you take?"
  - "Let those questions reveal where {freedom} might already be."

[B12] Recap and close ~150 words
  - "You don't need {remove doubt first}. You don't need {world to look perfect}."
  - "Because {title's payoff, restated}."
  - A "most powerful realization" line that names the single insight of the piece.
  - "You can begin now."
  - Closing tagline: "And when {understanding settles}, {title payoff}."

[SPOKEN CTA] optional, none in v1. If used: one line at the end, before the tagline.
```

Structure check for short_reflection: 11 to 12 beats; 3+ "imagine" beats; 1 pivot "But what if"; 3 questions; title echo in the close.

### 5B. Format: long_listicle (about 2 hours, N signs)

Length formula: total words about 260 + (N × 1,300) + 250.
- N = 12 gives about 16,100 words (about 2 h 03 min at 131 words per minute).
- N = 14 gives about 18,700 words (about 2 h 23 min). This is the v2 length.
- Use N = 12 when the target is "about 2 hours." Keep N consistent everywhere.

```
TITLE: Signs Your {subject} {verb phrase} {capacity phrase} - {Named authority}
DESCRIPTION: 6-sentence summary ("In this video, we explore {authority}'s insights into N ...") +
             KEY MOMENTS list (00:00 DON'T SKIP, then one line per chapter, uppercase, 00:00 format) +
             4 hashtags
TAGS: authority name variants (3) + 2 broad topic tags

[HOOK] DON'T SKIP. ~260 words, 0:00 to 2:10
  H1  Recognition question: "Have you ever realized that {people overlook X}?"
  H2  Negation frame: not {supernatural / mind-reading / prophecy}, but {ordinary capacity}.
  H3  Deflation: these capacities rarely look like gifts.
  H4  Authority: "{Thinker} describes the {concept} ..." in one sentence.
  H5  Promise: "In today's video, we will explore N signs that {X}."
  H6  Instruction: give the listener one question to carry through all N signs: {question}.

[CHAPTER i] for i = 1 to N. ~1,300 words, about 9–10 minutes each.
  Label:       "Number {i}. You {sign statement}." (lead-in, spoken)
  Premise:     "There is a subtle ability that often appears when {condition}." Plain definition.
  Anchor:      "In {Thinker}'s {framework}, {concept} helps explain this." Explain plainly.
               Optional: one attributed quotation of 25 words or fewer, verified; otherwise paraphrase.
  Scenarios:   Two or three second-person situations.
               "You are {situation}, and suddenly {reaction}."
               "You take part in {shared task}, but {hidden reaction}."
  Example:     One composite example. State once: "This is a composite example." (Required.)
               Give age or role, setting, the turn ("Then {event}."), and the insight.
  Reframe:     "What {capacity} develops is not {common misreading}. What changes is {precise capacity}."
               "That is one of the subtle gifts..." (avoid: use "capacities" unless the body backs "gifts")
  Image:       One metaphor, reused in the closer.
  Limit:       "Nothing in these moments guarantees that you are right."
  Closer:      Choose one: reprise / aphorism / audience link / evaluation / limit.
  Comment:     Chapters 2, 5, 9, 12 only. End of chapter, 2 sentences:
               "{Reflective question}. Share your answer in the comments."

[CONCLUSION] ~250 words, about 2 minutes
  C1  Image: learning to read a language.
  C2  Restate the title question.
  C3  Answer: the N signs, not special powers.
  C4  One-sentence summary of all N capacities.
  C5  "If this video has helped you recognize {capacities}, share it with someone who needs it, and subscribe."
  C6  Final line: "This is not about proving {difference}, but about {capacity}."
```

Structure check for long_listicle:
- N chapters, each numbered, each has the same 10 beats.
- Comment prompts at chapters 2, 5, 9, 12 (about every 3 chapters), and in the conclusion.
- Each chapter uses one named thinker concept. Choose N different concepts.
- One composite example per chapter, labelled.

---

## 6. Director system prompt (310 words)

Paste this block as the system prompt. Fill FORMAT, TOPIC, and N in the user message.

```
You are the scriptwriter for a faceless YouTube channel about inner life, psychology and self-reflection. Write one new, original script per request. Each request gives a FORMAT, a TOPIC, and for long_listicle an integer N.

FORMAT short_reflection (about 1,400 words, 10 minutes):
- Hook of about 220 words: a recognizable state, a "Not because X, but because Y" line, a list of waiting patterns, then one "But what if..." pivot.
- Nine to eleven beats of 90 to 130 words. Use "Imagine..." in at least three beats and one everyday analogy.
- Close with three reflection questions and a recap ending on the title's payoff line.

FORMAT long_listicle (about 260-word hook, N chapters of about 1,300 words, about 250-word conclusion):
- Hook opens with the tag DON'T SKIP and states "In today's video, we will explore N signs..."
- Exactly N chapters, each opening "Number {i}." Each has one named thinker concept, a plain definition, two or three second-person scenarios, one illustrative example, a reframe, one image, one limit statement, and one closer.
- Comment prompts appear at chapters 2, 5, 9 and 12 only.

STYLE: plain words, about grade 10. Average sentence 14 words (short) or 18 words (long). Use "you" constantly.

HARD RULES:
1. Never promise health, healing, a cure, money, income, or guaranteed results. Never say a practice will manifest outcomes.
2. Describe capacities, never supernatural powers, prophecy or mind-reading.
3. Quote only real, verified words from a named source, 25 words or fewer. Otherwise paraphrase with "described", without quotation marks, or omit.
4. Named people in examples are fictional composites. Say "composite example" once. Never present them as real viewers or testimonials.
5. The sign count N must match in the title, hook, description and conclusion.
6. Never copy sentences from any source.

OUTPUT: title; two-sentence description; five tags; then the script with bracketed section labels.
```

---

## 7. Ten novel topic ideas per format

Constraints for every topic: no health, money, or guaranteed-result claims. Thinker anchors are suggestions. Verify every quotation against a primary edition before use.

### 7A. short_reflection (10 ideas)

1. The Moment You Stop Rehearsing Conversations That Never Happened
2. The Moment You Realize Calm Is Not Yet Peace
3. The Moment You Stop Waiting to Feel Ready to Rest
4. The Moment You Notice Your Pride Is Guarding an Old Wound
5. The Moment You Stop Measuring Your Days Against Someone Else's Highlights
6. The Moment You Stop Apologizing for Needing Space
7. The Moment an Old Story About Failure Loses Its Authority
8. The Moment You Choose Curiosity Over Being Right
9. The Moment You Stop Tying Your Worth to Your Output
10. The Moment You Let a Question Stay Open Without Forcing an Answer

### 7B. long_listicle (10 ideas, N = 12 recommended)

1. Signs You Have Outgrown Needing Everyone's Approval (suggested anchor: Epictetus, Stoic practice of judgment)
2. Signs Your Inner Critic Speaks in Someone Else's Voice (suggested anchor: Alfred Adler, striving and inferiority)
3. Signs You Are Living Inside a Family Script (suggested anchor: Karen Horney, the "shoulds" and the idealized self)
4. Signs Your Attention Has Been Captured by Other People's Agendas (suggested anchor: William James on attention)
5. Signs You Confuse Busyness With Meaning (suggested anchor: Seneca, On the Shortness of Life)
6. Signs Your Solitude Has Become a Hiding Place (suggested anchor: Thoreau, Walden)
7. Signs Your Habits Have Started Thinking for You (suggested anchor: Aristotle on habituation)
8. Signs You Have Mistaken Fear for Discernment (suggested anchor: Kierkegaard, anxiety as the dizziness of freedom)
9. Signs You Are Ready to Stop Needing a Villain (suggested anchor: Carl Rogers, congruence)
10. Signs You Have Stopped Performing Your Virtue (suggested anchor: Montaigne on self-presentation)

---

## Appendix: caveats for the director

- v2's named "viewer" stories are presented as true. They are not verified. Do not reproduce that framing.
- v2's Jung quotations were not checked here. Verify before reuse.
- v2 title promises "gifts most people don't have." The body says these are ordinary capacities. Keep titles honest.
- Keep counts in sync: the number of signs (N) must match in the title, hook, description, and conclusion.
- The two-video sample is small. Re-run this analysis after 5–10 more scripts before treating any figure as a standard.
