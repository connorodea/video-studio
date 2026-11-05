"""The AI director: one LLM that runs the whole video.

It writes the script, designs the look, calls the image generator (key art
first, then one image per beat that references the key art), looks at the key
art to check the style, picks a camera move per beat, and submits a storyboard.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import formats, openrouter

PRODUCTION = """

PRODUCTION
You also direct the whole production with tools. The writing brief above says OUTPUT; deliver it
through the tools below. The script is the narration only: no bracketed section labels in it.

FORMAT SETTINGS
{format_json}

YOUR JOB, IN ORDER
1. Write the full narration script for the topic. Length: about {words} words
   ({minutes} minutes at {wpm} words per minute). Follow the writing brief exactly.
2. Split the script into beats of about {seconds_per_image} seconds each (about {beats} beats).
   Every word of the script belongs to exactly one beat. Never cut a sentence in half.
3. Call generate_images ONCE with a single image named "key_art": the defining image
   of this video in the format's style_bible. You will be shown the result.
4. If the key art misses the style, regenerate it once. Then call generate_images with
   one image per beat, named beat_01, beat_02, ... Each prompt describes ONE clear
   symbolic picture for that beat, restates the style, and lists "key_art" in references.
   You may send several calls of up to 12 images each.
5. Call submit_storyboard. For each beat give its narration, its image name and a
   camera motion from the format's motions list (vary them; use "still" sparingly).
   Also give a YouTube title (under 70 characters), a description (2 short paragraphs),
   tags ({tag_guidance}), and thumbnail_text: {thumb_words} words, the most important word in CAPS.

Rules: never put text in image prompts. Do not ask the user questions. Use the tools."""

TOOLS = [
    {"type": "function", "function": {
        "name": "generate_images",
        "description": "Generate images in parallel. Returns the names that succeeded or failed.",
        "parameters": {"type": "object", "properties": {"images": {"type": "array", "items": {
            "type": "object", "properties": {
                "name": {"type": "string"},
                "prompt": {"type": "string"},
                "references": {"type": "array", "items": {"type": "string"}},
            }, "required": ["name", "prompt"]}}}, "required": ["images"]}}},
    {"type": "function", "function": {
        "name": "submit_storyboard",
        "description": "Submit the finished storyboard. Ends production planning.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string"},
            "description": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "thumbnail_text": {"type": "string"},
            "beats": {"type": "array", "items": {"type": "object", "properties": {
                "narration": {"type": "string"},
                "image": {"type": "string"},
                "motion": {"type": "string"},
            }, "required": ["narration", "image", "motion"]}},
        }, "required": ["title", "beats", "thumbnail_text"]}}},
]


class Director:
    def __init__(self, fmt: dict, work: Path, max_images: int, log=print):
        self.fmt, self.work, self.max_images, self.log = fmt, work, max_images, log
        self.images: dict[str, Path] = {}
        self.generated = 0
        (work / "images").mkdir(parents=True, exist_ok=True)

    # --- tools -----------------------------------------------------------
    def generate_images(self, images: list[dict]) -> tuple[dict, list[dict]]:
        room = self.max_images - self.generated
        todo, refused = images[:max(room, 0)], [i["name"] for i in images[max(room, 0):]]

        def one(spec):
            out = self.work / "images" / f"{spec['name']}.png"
            refs = [self.images[r] for r in spec.get("references", []) if r in self.images]
            openrouter.generate_image(spec["prompt"], out, refs)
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
        result = {"generated": ok, "failed": failed, "refused_over_budget": refused,
                  "budget_left": self.max_images - self.generated}
        extra = []
        if "key_art" in ok:  # let the director see the key art and judge the style
            extra = [{"role": "user", "content": [
                {"type": "text", "text": "Here is key_art. Check it against the style_bible, then continue."},
                {"type": "image_url", "image_url": {"url": openrouter.data_url(self.images["key_art"])}}]}]
        return result, extra

    def system_prompt(self) -> str:
        f = self.fmt
        words = f.get("words") or round(f["target_minutes"] * f["words_per_minute"])
        beats = round(f["target_minutes"] * 60 / f["seconds_per_image"])
        settings = {k: v for k, v in f.items() if k not in ("director_prompt", "description")}
        return formats.director_prompt(f) + PRODUCTION.format(
            format_json=json.dumps(settings, indent=1), words=words, minutes=f["target_minutes"],
            wpm=f["words_per_minute"], seconds_per_image=f["seconds_per_image"], beats=beats,
            thumb_words=f["thumbnail"]["words"], tag_guidance=f.get("tag_guidance", "up to 15 tags"))

    # --- loop ------------------------------------------------------------
    def run(self, topic: str, script: str | None = None, max_turns: int = 30) -> dict:
        system = self.system_prompt()
        user = f"Topic: {topic}"
        if script:
            user += "\n\nUse THIS script verbatim as the narration (skip step 1):\n\n" + script
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]

        for turn in range(max_turns):
            msg = openrouter.chat(msgs, TOOLS)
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
                    elif name == "submit_storyboard":
                        problems = self.check(args)
                        if not problems:
                            self.log(f"[director] storyboard submitted: {len(args['beats'])} beats")
                            return self.finish(args)
                        out = {"rejected": problems}
                    else:
                        out = {"error": f"unknown tool {name}"}
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(out)})
            msgs += extras
        raise RuntimeError(f"director did not finish within {max_turns} turns")

    def check(self, sb: dict) -> list[str]:
        p = []
        motions = set(self.fmt["motions"])
        for i, b in enumerate(sb.get("beats", []), 1):
            if b.get("image") not in self.images:
                p.append(f"beat {i}: image '{b.get('image')}' was not generated")
            if b.get("motion") not in motions:
                p.append(f"beat {i}: motion '{b.get('motion')}' not in {sorted(motions)}")
            if not str(b.get("narration", "")).strip():
                p.append(f"beat {i}: empty narration")
        if not sb.get("beats"):
            p.append("no beats")
        return p

    def finish(self, sb: dict) -> dict:
        for b in sb["beats"]:
            b["image"] = str(self.images[b["image"]])
        sb["key_art"] = str(self.images.get("key_art", sb["beats"][0]["image"]))
        return sb
