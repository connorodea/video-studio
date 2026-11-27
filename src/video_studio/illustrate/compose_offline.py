"""Deterministic storyboard art for the illustrated explainer."""

import re
from dataclasses import dataclass
from html import escape
from textwrap import wrap

from video_studio.illustrate.character import CharacterSheet
from video_studio.templates import DOODLE_STYLE, IllustrationStyle

_CUE_PROPS = (
    ({"brain", "brains", "think", "thinking"}, "prop-brain"),
    ({"time", "year", "years"}, "prop-clock"),
    ({"mirror", "mirrors"}, "prop-mirror"),
    ({"love", "heart", "hearts"}, "prop-heart"),
    ({"idea", "ideas"}, "prop-bulb"),
)
_QUESTION_WORDS = {"who", "what", "when", "where", "why", "how"}
_YEAR = re.compile(r"(?<![\w.,])\d{4}(?!\w|[.,]\d)")
_NUMBER = re.compile(r"(?<!\w)\d{1,12}(?:[.,]\d{1,6})?(?!\w)")
_INVALID_XML_TEXT = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


@dataclass(frozen=True, slots=True)
class SceneBeat:
    text: str
    index: int  # zero-based position in the episode, including section cards
    chapter_title: str = ""


def section_title(text: str) -> str:
    """Normalize an outline title for both the card and the chapter metadata."""
    title = " ".join(_INVALID_XML_TEXT.sub("", text).split()[:4])
    # Keep these as display text while respecting the sanitizer's URL checks on text nodes.
    title = re.sub(r"(https?|data|javascript)\s*:", r"\1：", title, flags=re.I)
    title = re.sub(r"(url)\s*\(", r"\1（", title, flags=re.I)
    return title if len(title) <= 48 else title[:47].rstrip() + "…"


def _use(component: str, x: int = 0, y: int = 0, **attrs: str) -> str:
    extra = "".join(f' {name.replace("_", "-")}="{value}"' for name, value in attrs.items())
    return f'<use href="#{component}" x="{x}" y="{y}"{extra}/>'


def _label(text: str, x: int, y: int, size: int, style: IllustrationStyle) -> str:
    return (
        f'<text x="{x}" y="{y}" text-anchor="middle" font-size="{size}" '
        f'font-family="{escape(style.font_family)}" fill="{escape(style.ink)}">{escape(text)}</text>'
    )


def background_for(index: int, style: IllustrationStyle) -> str:
    return style.backgrounds[index % len(style.backgrounds)]


def compose_offline(beat: SceneBeat, sheet: CharacterSheet, style: IllustrationStyle = DOODLE_STYLE) -> str:
    """Draw one 1920 × 1080 scene from the kit and the sheet's allowed character parts."""
    background = background_for(beat.index, style)
    base = f'<rect width="1920" height="1080" fill="{escape(background)}"/>'
    if title := section_title(beat.chapter_title):
        lines = wrap(title, width=24)
        size = min(132, 1450 // max(map(len, lines)))
        first_y = 570 - (len(lines) - 1) * size * 3 // 5
        labels = "".join(_label(line, 960, first_y + i * size * 6 // 5, size, style) for i, line in enumerate(lines))
        return f'{base}<g filter="url(#ink)">{labels}</g>'

    words = re.findall(r"\b\w+\b", beat.text.casefold())
    cues = set(words)
    question = "?" in beat.text or bool(words and words[0] in _QUESTION_WORDS)
    head, body = "head-neutral", "body-present"
    props = []
    if question:
        head, body = "head-curious", "body-shrug"
        props.append("prop-question")
    elif cues & {"but", "however"}:
        head, body = "head-thinking", "body-think"
    props.extend(prop for matches, prop in _CUE_PROPS if cues & matches)
    props = [prop for prop in props if sheet.props is None or prop in sheet.props][:2]
    head = head if head in sheet.heads else sheet.heads[0]
    stamp = _YEAR.search(beat.text) or _NUMBER.search(beat.text)
    x = 720 if props or stamp else 960
    weight = min(max(style.line_weight, sheet.stroke_width.min), sheet.stroke_width.max)
    outline = {"stroke": sheet.stroke, "stroke_width": str(weight)}
    if beat.index % 4 == 3 or not sheet.bodies:
        shirt = "#e0857a" if "#e0857a" in sheet.shirt_fills else sheet.shirt_fills[0]
        # Keep the bust's visible line weight within the sheet after the 2.6× scale.
        figure = (
            f'<g transform="translate({x} 382) scale(2.6)">'
            f'<path d="M-125 260 Q-120 75 0 55 Q120 75 125 260 Z" fill="{shirt}" '
            f'stroke="{sheet.stroke}" stroke-width="{weight}" vector-effect="non-scaling-stroke"/>'
            f"{_use(head, **outline)}</g>"
        )
    else:
        body = body if body in sheet.bodies else sheet.bodies[0]
        figure = _use(body, x, 590, **outline) + _use(head, x, 528, **outline)

    icons = "".join(
        f'<g transform="translate({x} 565) scale(1.65)">{_use(prop)}</g>'
        for x, prop in zip((1380,) if len(props) == 1 else (1210, 1550), props, strict=False)
    )
    label = _label(stamp[0], 1370, 325, min(104, 950 // len(stamp[0])), style) if stamp else ""
    floor = "#d9d6cf" if background == "#f4f1ea" else "#8f8f8f"
    return (
        f'{base}<rect y="880" width="1920" height="200" fill="{floor}"/>'
        f'<g filter="url(#ink)"><path d="M0 880 H1920" stroke="{escape(style.ink)}" '
        f'stroke-width="{style.line_weight}"/>{figure}{icons}{label}</g>'
    )
