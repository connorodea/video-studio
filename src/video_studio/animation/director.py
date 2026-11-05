"""The AI director: one LLM that runs the whole video.

It writes the script, designs the look, calls the image generator (key art
first, then one image per beat that references the key art), looks at the key
art to check the style, picks a camera move per beat, and submits a storyboard.
Chapter formats add a plan: the director fixes N chapter titles first, then
submits the beats of each chapter (hook, 1..N, conclusion) one call at a time.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import animate, cards, formats, providers
from . import images as flux  # generate_images() has a parameter named images
from .spec import schema as spec_schema
from .spec.models import DirectorBeat, DirectorSubmission

COMMON = """

PRODUCTION
You also direct the whole production with tools. The writing brief above says OUTPUT; deliver it
through the tools below. The script is the narration only: no bracketed section labels in it.

FORMAT SETTINGS
{format_json}

QUOTE CARD
The video opens on a quote card. Give `quote` {{text, author, source}} in submit_storyboard ONLY if
you are certain these are the real words of that real, named person (25 words or fewer, source
if you know it). Never invent, merge or paraphrase a quote, and never use "unknown" or "anonymous".
If you are not certain, leave `quote` out: the card is then skipped.
"""

SINGLE = """
YOUR JOB, IN ORDER
1. Write the full narration script for the topic. Length: about {words} words
   ({minutes} minutes at {wpm} words per minute). Follow the writing brief exactly.
2. Split the script into beats of about {seconds_per_image} seconds each (about {beats} beats, about
   {beat_words} words per beat; a beat over {max_beat_words} words is rejected, so split it).
   Every word of the script belongs to exactly one beat. Never cut a sentence in half.
3. Call generate_images ONCE with a single image named "key_art": the defining image
   of this video in the format's style_bible. You will be shown the result.
4. If the key art misses the style, regenerate it once. Then call generate_images with
   one image per beat, named beat_01, beat_02, ... Each prompt describes ONE clear
   symbolic picture for that beat, restates the style, and lists "key_art" in references.
   You may send several calls of up to 12 images each.
5. Call submit_storyboard. For each beat give its narration, its image name and a
   camera motion from the format's motions list (vary them; use "still" sparingly), and optionally a
   motion "recipe" for the layered secondary motion: breathe (a figure up close), drift (wide sky or
   landscape), still_life (a quiet object), or calm (default).
   Also give a YouTube title (under 70 characters), a description (2 short paragraphs),
   tags ({tag_guidance}), thumbnail_text: {thumb_words} words, the most important word in CAPS,
   and `quote` if you have a real one.

Rules: never put text in image prompts. Do not ask the user questions. Use the tools."""

CHAPTERS = """
YOUR JOB, IN ORDER (chapter format, N = {n})
1. Call generate_images ONCE with a single image named "key_art": the defining image of this
   video in the format's style_bible. You will be shown the result. Regenerate it once if it
   misses the style.
2. Call plan_chapters with exactly {n} chapters: a title (a full sentence, the sign statement,
   no number in it) and the named thinker concept each chapter is built on. Choose {n} different concepts.
3. Work through the script in order: chapter 0 is the hook ({hook_words} words), chapters 1..{n}
   are the numbered chapters (about {chapter_words} words each), chapter {after} is the
   conclusion ({conclusion_words} words). For each chapter in turn: split its narration into beats of
   about {seconds_per_image} seconds (about {beat_words} words, never over {max_beat_words}; every word in exactly one beat, never cut a sentence), call
   generate_images with one image per beat (beat_001, beat_002, ... numbered across the whole video,
   at most 12 per call, each listing "key_art" in references), then call submit_chapter with
   the chapter number and its beats (narration, image, motion, optional recipe: calm, breathe, drift or
   still_life). The first words of chapter i
   are "Number i." Do not read the chapter title aloud as a heading.
4. Finally call submit_storyboard with: a YouTube title (under 70 characters), a description
   ({n} signs, no timestamps: they are added for you), tags ({tag_guidance}),
   thumbnail_text: {thumb_words} words with the most important one in CAPS, and `quote` if you have a real one.

Rules: never put text in image prompts. Do not ask the user questions. Use the tools."""

IMAGES_TOOL = {
    "type": "function",
    "function": {
        "name": "generate_images",
        "description": "Generate images in parallel. Returns the names that succeeded or failed.",
        "parameters": {
            "type": "object",
            "properties": {
                "images": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "prompt": {"type": "string"},
                            "references": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["name", "prompt"],
                    },
                }
            },
            "required": ["images"],
        },
    },
}

BEAT = spec_schema.beat_schema()  # the spec's DirectorBeat: narration, image, motion, recipe, optional seconds
QUOTE = spec_schema.director_schema()["properties"]["quote"]


def _submit_tool(with_beats: bool) -> dict:
    """submit_storyboard takes the spec's DirectorSubmission schema (its JSON Schema, not a hand-kept copy)."""
    params = spec_schema.director_schema()
    req = ["title", "thumbnail_text"]
    if with_beats:
        req.append("beats")
    else:
        params["properties"].pop("beats", None)
    return {
        "type": "function",
        "function": {
            "name": "submit_storyboard",
            "description": "Submit the finished storyboard. Ends production planning.",
            "parameters": {**params, "required": req},
        },
    }


PLAN_TOOL = {
    "type": "function",
    "function": {
        "name": "plan_chapters",
        "description": "Fix the chapter titles and concepts before writing them.",
        "parameters": {
            "type": "object",
            "properties": {
                "chapters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"title": {"type": "string"}, "concept": {"type": "string"}},
                        "required": ["title"],
                    },
                }
            },
            "required": ["chapters"],
        },
    },
}

CHAPTER_TOOL = {
    "type": "function",
    "function": {
        "name": "submit_chapter",
        "description": "Submit the beats of one chapter. 0 = hook, 1..N = numbered chapters, N+1 = conclusion.",
        "parameters": {
            "type": "object",
            "properties": {"chapter": {"type": "integer"}, "beats": {"type": "array", "items": BEAT}},
            "required": ["chapter", "beats"],
        },
    },
}


class Director:
    def __init__(self, fmt: dict, work: Path, max_images: int, log=print, plan_edit: bool = False):
        self.fmt, self.work, self.max_images, self.log = fmt, work, max_images, log
        self.edit_tool = plan_edit  # offer plan_edit (the Resolve edit, by library tag)
        self.edit: dict | None = None
        self.images: dict[str, Path] = {}
        self.generated = 0
        self.plan: list[dict] = []
        self.chapter_beats: dict[int, list[dict]] = {}
        (work / "images").mkdir(parents=True, exist_ok=True)

    @property
    def n(self) -> int:
        ch = self.fmt.get("chapters")
        return ch["count"] if ch else 0

    def beat_words(self) -> float:
        """Words one beat should hold: the format's seconds per image at its speaking rate."""
        return self.fmt["seconds_per_image"] * self.fmt["words_per_minute"] / 60

    def max_beat_words(self) -> int:
        return int(2 * self.beat_words())

    def tools(self) -> list[dict]:
        if self.n:
            tools = [IMAGES_TOOL, PLAN_TOOL, CHAPTER_TOOL, _submit_tool(False)]
        else:
            tools = [IMAGES_TOOL, _submit_tool(True)]
        if self.edit_tool:
            from .resolve import planedit

            tools.insert(-1, planedit.tool())
        return tools

    def plan_edit(self, args: dict) -> dict:
        from .resolve import planedit

        problems = planedit.check(args)
        if problems:
            return {"rejected": problems}
        self.edit = args
        return {"accepted": True}

    # --- tools -----------------------------------------------------------
    def generate_images(self, images: list[dict]) -> tuple[dict, list[dict]]:
        room = self.max_images - self.generated
        todo, refused = images[: max(room, 0)], [i["name"] for i in images[max(room, 0) :]]

        def one(spec):
            out = self.work / "images" / f"{spec['name']}.png"
            refs = [self.images[r] for r in spec.get("references", []) if r in self.images]
            prompt = spec["prompt"]
            if flux.selected() != "openai" and flux.reference_mode() == "none":
                refs = []  # FLUX gets no reference: the style bible carries the look
            if not refs and self.fmt.get("style_bible"):
                prompt += f"\nStyle: {self.fmt['style_bible']}"
            providers.generate_image(prompt, out, refs)
            return spec["name"], out

        ok, failed = [], {}
        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = {pool.submit(one, s): s for s in todo}
            for f, s in futs.items():
                try:
                    name, out = f.result()
                    self.images[name] = out
                    ok.append(name)
                except Exception as e:  # report back so the director can retry
                    failed[s["name"]] = str(e)[:200]
        self.generated += len(todo)
        self.log(f"   images: +{len(ok)} ({self.generated}/{self.max_images} budget)")
        result = {
            "generated": ok,
            "failed": failed,
            "refused_over_budget": refused,
            "budget_left": self.max_images - self.generated,
        }
        extra = []
        if "key_art" in ok:  # let the director see the key art and judge the style
            extra = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Here is key_art. Check it against the style_bible, then continue."},
                        {"type": "image_url", "image_url": {"url": providers.data_url(self.images["key_art"])}},
                    ],
                }
            ]
        return result, extra

    def plan_chapters(self, chapters: list[dict]) -> dict:
        if len(chapters) != self.n:
            return {"rejected": [f"need exactly {self.n} chapters, got {len(chapters)}"]}
        if any(not str(c.get("title", "")).strip() for c in chapters):
            return {"rejected": ["every chapter needs a title"]}
        self.plan = [{"title": str(c["title"]).strip(), "concept": c.get("concept", "")} for c in chapters]
        return {"planned": [c["title"] for c in self.plan]}

    def submit_chapter(self, chapter: int, beats: list[dict]) -> dict:
        if not self.plan:
            return {"rejected": ["call plan_chapters first"]}
        if not 0 <= chapter <= self.n + 1:
            return {"rejected": [f"chapter must be 0..{self.n + 1} (0 = hook, {self.n + 1} = conclusion)"]}
        problems = self.check({"beats": beats})
        if problems:
            return {"rejected": problems}
        self.chapter_beats[chapter] = [dict(b, chapter=chapter) for b in beats]
        missing = [i for i in range(self.n + 2) if i not in self.chapter_beats]
        return {"accepted": chapter, "beats": len(beats), "chapters_missing": missing}

    # --- loop ------------------------------------------------------------
    def system_prompt(self) -> str:
        f = self.fmt
        words = f.get("words") or round(f["target_minutes"] * f["words_per_minute"])
        beats = round(f["target_minutes"] * 60 / f["seconds_per_image"])
        settings = {k: v for k, v in f.items() if k not in ("director_prompt", "description")}
        ch = f.get("chapters") or {}
        job = (CHAPTERS if self.n else SINGLE).format(
            words=words,
            minutes=f["target_minutes"],
            wpm=f["words_per_minute"],
            beats=beats,
            seconds_per_image=f["seconds_per_image"],
            beat_words=round(self.beat_words()),
            max_beat_words=self.max_beat_words(),
            thumb_words=f["thumbnail"]["words"],
            tag_guidance=f.get("tag_guidance", "up to 15 tags"),
            n=self.n,
            after=self.n + 1,
            hook_words=ch.get("hook_words"),
            chapter_words=ch.get("chapter_words"),
            conclusion_words=ch.get("conclusion_words"),
        )
        edit = ""
        if self.edit_tool:
            from .resolve import planedit

            edit = planedit.EDIT_STEP
        return formats.director_prompt(f) + COMMON.format(format_json=json.dumps(settings, indent=1)) + job + edit

    def run(self, topic: str, script: str | None = None, max_turns: int | None = None) -> dict:
        system = self.system_prompt()
        max_turns = max_turns or (30 if not self.n else 40 + 12 * self.n)
        user = f"Topic: {topic}"
        if script:
            user += "\n\nUse THIS script verbatim as the narration (skip step 1):\n\n" + script
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        tools = self.tools()

        for turn in range(max_turns):
            msg = providers.chat(msgs, tools)
            msgs.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
            calls = msg.get("tool_calls") or []
            if not calls:
                msgs.append({"role": "user", "content": "Continue. Use the tools; finish with submit_storyboard."})
                continue
            extras = []
            for c in calls:
                name = c["function"]["name"]
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except json.JSONDecodeError as e:
                    out = {"error": f"bad JSON arguments: {e}"}
                else:
                    if name == "generate_images":
                        self.log(f"[director] generate_images × {len(args.get('images', []))}")
                        out, extra = self.generate_images(args.get("images", []))
                        extras += extra
                    elif name == "plan_chapters" and self.n:
                        out = self.plan_chapters(args.get("chapters", []))
                    elif name == "submit_chapter" and self.n:
                        out = self.submit_chapter(int(args.get("chapter", -1)), args.get("beats", []))
                        self.log(f"[director] chapter {args.get('chapter')}: {out}")
                    elif name == "plan_edit" and self.edit_tool:
                        out = self.plan_edit(args)
                        self.log(f"[director] plan_edit: {out}")
                    elif name == "submit_storyboard":
                        problems = self.assemble(args)
                        if not problems:
                            self.log(f"[director] storyboard submitted: {len(args['beats'])} beats")
                            return self.finish(args)
                        out = {"rejected": problems}
                    else:
                        out = {"error": f"unknown tool {name}"}
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(out)})
            msgs += extras
        raise RuntimeError(f"director did not finish within {max_turns} turns")

    def assemble(self, sb: dict) -> list[str]:
        """For chapter formats, build sb['beats'] from the submitted chapters, then validate."""
        if self.n:
            missing = [i for i in range(self.n + 2) if i not in self.chapter_beats]
            if not self.plan:
                return ["call plan_chapters first"]
            if missing:
                return [f"chapters not submitted yet: {missing} (0 = hook, {self.n + 1} = conclusion)"]
            sb["beats"] = [b for i in range(self.n + 2) for b in self.chapter_beats[i]]
            sb["chapters"] = [c["title"] for c in self.plan]
        return self.check(sb) or self.validate_submission(sb)

    @staticmethod
    def validate_submission(sb: dict) -> list[str]:
        """The structured-output check: the submission must satisfy the spec's DirectorSubmission model."""
        try:
            body = {k: v for k, v in sb.items() if k != "chapters"}
            if body.get("beats"):  # assembled chapter beats also carry `chapter`; the submission itself does not
                body["beats"] = [{k: v for k, v in b.items() if k in DirectorBeat.model_fields} for b in body["beats"]]
            DirectorSubmission.model_validate(body)
        except Exception as e:  # pydantic.ValidationError; reported to the director as plain lines
            errs = e.errors() if hasattr(e, "errors") else [{"loc": (), "msg": str(e)}]
            return [f"{'.'.join(str(x) for x in er['loc']) or 'submission'}: {er['msg']}" for er in errs]
        return []

    def check(self, sb: dict) -> list[str]:
        p = []
        motions = set(self.fmt["motions"])
        for i, b in enumerate(sb.get("beats", []), 1):
            if b.get("image") not in self.images:
                p.append(f"beat {i}: image '{b.get('image')}' was not generated")
            if b.get("motion") not in motions:
                p.append(f"beat {i}: motion '{b.get('motion')}' not in {sorted(motions)}")
            if b.get("recipe") not in (None, *animate.RECIPES):
                p.append(f"beat {i}: recipe '{b.get('recipe')}' not in {sorted(animate.RECIPES)}")
            if not str(b.get("narration", "")).strip():
                p.append(f"beat {i}: empty narration")
            elif (w := len(str(b["narration"]).split())) > self.max_beat_words():
                p.append(
                    f"beat {i}: {w} words is too long for one image; keep beats to about "
                    f"{round(self.beat_words())} words ({self.fmt['seconds_per_image']} s), never over "
                    f"{self.max_beat_words()}. Split it into more beats, each with its own image."
                )
        if not sb.get("beats"):
            p.append("no beats")
        return p

    def finish(self, sb: dict) -> dict:
        for b in sb["beats"]:
            b["image"] = str(self.images[b["image"]])
            if "seconds" in b:  # the spec's per-beat hold time; the pipeline calls it `hold`
                b["hold"] = b.pop("seconds")
        sb["image_generation"] = flux.usage()  # images per "provider/reference" ("none" = no reference)
        sb["key_art"] = str(self.images.get("key_art", sb["beats"][0]["image"]))
        if "quote" in sb and not cards.valid_quote(sb["quote"]):
            self.log("[director] quote dropped: needs real words and a named author; the card is skipped")
            sb.pop("quote")
        if self.edit:
            sb["edit"] = self.edit
        return sb
