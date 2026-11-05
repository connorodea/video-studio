# Reference V1 visual format: "The Moment You Know It's Done" (Sehnend, 609 s)

Source: contact sheets v1_sheet_1..5.jpg (one frame per 8 s) and 76 frames in v1/frames/.
Timestamps are accurate to about +/- 8 s because sampling is 8 s. Items marked **unclear** could not be settled from the frames.

Segment map (15 segments; 1 intro card + 14 illustrated images; measured holds 10, 35, 35, 27, 44, 42, 49, 48, 45, 41, 38, 43, 54, 43 s, then a final 55 s hold):

| # | Time | Segment | Hold (s) |
|---|------|---------|----------|
| 0 | 0:00-0:10 | Black intro quote card | 10 |
| 1 | 0:10-0:45 | Night sky, question marks, seated figure | 35 |
| 2 | 0:45-1:20 | Reclined figure, crescent moon | 35 |
| 3 | 1:20-1:44 | Prismatic light burst, woman in profile | 27 |
| 4 | 1:44-2:31 | Luminous figure in a lily pond | 44 |
| 5 | 2:31-3:13 | Woman at a table with red plant | 42 |
| 6 | 3:13-4:02 | Teal silhouette with red flower bouquet | 49 |
| 7 | 4:02-4:50 | Woman in an unfinished sunlit room | 48 |
| 8 | 4:50-5:35 | Dark navy, rim-lit woman profile | 45 |
| 9 | 5:35-6:16 | Blue field, swirling ribbons, open arms | 41 |
| 10 | 6:16-6:54 | Open window, hands reaching to a sun | 38 |
| 11 | 6:54-7:36 | Close-up painted eye | 43 |
| 12 | 7:36-8:31 | Yellow diagonal light band, tiny figure | 54 |
| 13 | 8:31-9:14 | Dusk meadow, tall silhouette | 43 |
| 14 | 9:14-10:09 | Kneeling figure among stars (outro) | 55 |

---

## 1. Intro (first 10 s)

- **0:00-0:10: full-frame black card.** Two-line quotation, centered, white serif italic, semibold. Attribution line below in a smaller grey serif, partly faded. Text occupies about 15-20% of frame height. No image, no motion seen. Duration is 10 s (the first measured hold).
- **0:10:** hard swap to the night-sky image. Image 1 begins with its first caption at about 0:08-0:10.
- Total intro = one 10-s card, no logo, no title text.

## 2. Image style

**Medium.** AI-generated digital painting with painterly texture. Brushstroke grain shows on the sky, lily pond, and meadow. Mixed sub-styles:
- Painted oil or impasto (meadow, lily pond, blue ribbons, yellow beam, eye)
- Glossy digital illustration (reclined figure, starry kneeling figure)
- Soft Impressionist or Monet-like water and reeds (lily pond)
- Minimal graphic (yellow beam, black field)

**Palette:** dominant near-black and deep navy (about 60% of sampled frames). Accent colors vary per image: cobalt blue, violet/magenta, gold, emerald green, warm amber/orange, teal, and cream.

**Lighting:** single strong source per image. Examples: a rim light on a profile, a sunlit window, a glowing figure, a prismatic flare, a yellow diagonal light band.

**Composition:** one human subject per image (no crowds). The subject is shown from behind, in profile, or in silhouette. Subjects are centered or slightly off-center. The middle third of the frame is left dark or low-detail, so captions read clearly.

**Recurring motifs:** question marks, a figure seen from behind, stars and sparkle points, windows and sunlight, water and lily pads, flowers (red leaves or blossoms), hands reaching, a crescent moon, and dark-to-light contrast.

**Literal vs symbolic.** Most images are symbolic: the figure and mood carry the caption. A few are close to literal:
- Literal: the renovation room (image 7) for a caption about judging a renovation; question marks (image 1) for a caption about asking; a window with hands reaching (image 10) for a caption about searching for an answer.
- Mostly symbolic: the lily-pond figure (image 4), the yellow beam with a tiny figure (image 12), the kneeling figure in stars (image 14).
- Mid: the woman at the table (image 5) shows a contemplative pose that fits a caption about fear and self-doubt.

**Distinct images (time range, one line each):**
1. 0:10-0:45 Night sky with glowing blue question marks; seated figure seen from behind on dark ground with an amber horizon glow.
2. 0:45-1:20 Reclined figure on a dark surface, rosy skin and violet light, crescent moon at top right.
3. 1:20-1:44 Woman in profile with a bright prismatic light burst and streaks against a black starfield.
4. 1:44-2:31 Pale luminous standing figure in a dark water garden with reeds and lily pads, Impressionist brushwork.
5. 2:31-3:13 Woman seated at a wooden table, hand on chin, red-leaved plant in a white pot, painted wall.
6. 3:13-4:02 Dark teal field, dark-coated silhouette with a glowing head and a bouquet of red flowers on the chest.
7. 4:02-4:50 Woman sitting on the floor of an unfinished room: ladder, dust sheets, pendant lamps, sunlit window, armchair.
8. 4:50-5:35 Dark navy field, gold rim light on a woman's profile, pale wisps near the face.
9. 5:35-6:16 Saturated blue field with swirling orange and yellow ribbons; woman seen from behind with arms wide.
10. 6:16-6:54 Sheer curtains framing an open window onto blue sky and sun; dark hands reaching out.
11. 6:54-7:36 Close-up painted eye, green iris, warm brown skin, high detail.
12. 7:36-8:31 Diagonal yellow light band across a dark, textured brown-and-navy field; tiny figure at the crossing point.
13. 8:31-9:14 Dusk meadow of red and blue wildflowers under a blue-and-gold sky; tall silhouette in haze.
14. 9:14-10:09 Figure kneeling in a dark field, blue-violet robe, hands near a glowing point, star glints, concentric ripple rings.

## 3. Motion inside held images

Measurement note: the 8-s sampling and approximate hold boundaries make frame-to-frame shift numbers unreliable. An automated phase-correlation pass was tried and rejected because boundary frames mixed two images. The results below come from visual comparison of frames that are both clearly inside one hold.

| Image | Frames compared | Observed motion |
|---|---|---|
| 1 night sky | f_003 (16 s) vs f_006 (40 s) | Slow pull-back or zoom-out. The seated figure shrinks by roughly 30% and sits lower in frame. Question marks drift. Starfield present. |
| 2 reclined | f_007 (48 s) vs f_009 (64 s) | Slow lateral drift. The crescent moon moves about 30 px left in a 480-px frame over 16 s. Figure nearly static. Sparkle specks drift. |
| 3 light burst | samples 1:20 to 1:36 | Bloom or flare appears to build over the hold (brightness rises). **Unclear** whether it is a light animation or a fade. |
| 4 lily pond | 1:52 to 2:24 | Near-static. Slight shimmer on water. **Unclear** whether there is a push-in. |
| 5-7 | multiple samples | No clear camera move at 8-s sampling. **Unclear.** |
| 9 ribbons | 5:36 to 6:08 | Ribbon positions change between samples (they swirl or drift). Figure static. |
| 11 eye | f_054 (7:04) | Static close-up. Specular highlight shifts are **unclear**. |
| 12 yellow beam | 7:36 to 8:24 | Figure stays at the same point and scale. Band static. Texture grain likely moving; **unclear**. |
| 14 starry kneeling | f_071 (9:20) vs f_076 (10:00) | Figure about the same scale and position (slight drift). Stars twinkle. Concentric ripple rings around the hands pulse outward. |

**Particles and light (whole video):**
- Sparse white dust specks, 1 to 5 per frame, mostly near the lower-left corner.
- Four-point sparkle glints on dark images (1, 2, 3, 14).
- Light glows and rim light. No rain, snow, or leaves seen.

**Camera motion types inferred:** slow pull-back (1), slow lateral drift (2), bloom or flare growth (3), ripple pulse (14). Most other images show little or no measurable move at 8 s.

## 4. Transitions between images

- **Hard cuts: 0** (measured).
- **Soft dissolves / crossfades** between images. A fade is implied by the fade-out of the final caption and by soft edges, but the dissolve length is **unclear** because 8-s sampling cannot resolve it.
- A thin dark frame border with rounded corners appears on most illustrated images. Whether it is intentional or a letterbox artifact is **unclear**.
- Captions fade in and out on their own timing, separate from the image dissolve.

## 5. Captions

- **Font:** humanist sans-serif, semibold or bold weight. Resembles Open Sans or Noto Sans SemiBold; exact font **unclear**.
- **Case:** sentence case (first letter capital, rest lowercase). No all-caps.
- **Size:** font size about 5% of frame height. Caption width is about 45-65% of frame width. Longest captions wrap to two lines.
- **Position:** horizontally centered. Vertically about 52-58% from top (middle of the frame, slightly below center).
- **Words per caption:** 3 to 9 words, median about 6-7. Captions are phrases, usually ending on a comma or full stop.
- **Caption timing:** a new caption appears in most 8-s samples. Estimate about 5-7 s per caption (inferred). About 1 in 10 sampled frames has no caption (for example 0:32, 2:00, 2:32, 2:48, 3:36). Caption gaps are short.
- **Color and shadow:** pure white text with a soft dark drop shadow for legibility on bright images.
- **Logo or watermark:** none seen in any sampled frame.

## 6. Outro (last 30 s)

- **Image:** segment 14, the kneeling starry figure, held for the final 55 s (9:14-10:09).
- **Captions in the last 30 s:** a closing sequence of short affirmations in the same white sentence-case style. The final caption ("Everything changes.") appears around 10:00 and fades out.
- **End card:** none seen by 10:00. The last 9 s (10:00-10:09) were not sampled. **Unclear** whether an end card, logo, or subscribe card exists there.
- No music or audio was analyzed (visual task only).

---

## 7. Style bible and example prompts

**Style bible (for image generation):**

Painterly digital illustration with soft oil-like brushwork and glossy digital rendering. Dark, low-key scenes dominated by black and deep navy, with one saturated accent per image in cobalt, violet, gold, emerald, or warm amber. Single strong light source, rim lighting, soft glows, and occasional sparkle particles. One solitary human figure seen from behind, in profile, or in silhouette, centered or slightly off-center, with generous dark negative space in the middle third for overlaid text. Cinematic 16:9 composition, soft vignette, calm reflective fine-art mood, never cartoonish. No text, no logos, no watermarks.

*(About 95 words.)*

**Example prompts for a new topic (a potter learning patience, one theme across five images):**

1. Painterly digital illustration, a potter in a dim studio at dawn, seen in profile at a spinning wheel, one warm amber window light, deep navy shadows, clay-orange accent, dust sparkles, figure centered, large dark space in the middle third, 16:9, no text, no logo, no watermark.
2. Painterly digital illustration, a beekeeper standing in a wildflower meadow at dusk, seen from behind, honey-gold haze, cobalt sky, one glowing lantern, soft sparkle particles, dark negative space in the center, cinematic 16:9, no text, no watermark.
3. Painterly digital illustration, a hiker silhouetted on a ridge above fog at blue hour, violet and gold sky, single rim light on the figure, deep navy lower half, calm reflective mood, centered figure, 16:9, no text, no logo, no watermark.
4. Painterly digital illustration, a glassblower's silhouette beside a glowing furnace in a black room, orange-gold light, eyes closed, emerald glints on the glass, one figure, large dark space at center, 16:9, no text, no logo, no watermark.
5. Painterly digital illustration, an elderly woman kneeling by a window box planting a seedling at night, starlit sky through the window, cool blue and warm amber light, soft sparkle particles, figure seen from behind, centered with dark negative space, 16:9, no text, no logo, no watermark.

---

## 8. Generator parameters

Values marked `measured` come from the reference frames. Values marked `inferred` are estimates.

```json
{
  "source": "Sehnend - The Moment You Know It's Done (v1, 609 s)",
  "video_seconds": 609,
  "seconds_per_image": 42.5,
  "seconds_per_image_note": "measured median; holds range 10-55 s; use 35-50 s for typical images",
  "image_count": 14,
  "intro_card": {
    "enabled": true,
    "duration_seconds": 10,
    "background": "#000000",
    "quote_style": "serif italic, white, centered, two lines",
    "attribution": true,
    "attribution_style": "small grey serif, below quote"
  },
  "caption_words_per_line": 7,
  "caption_words_range": [3, 9],
  "caption_case": "sentence",
  "caption_position": "center_horizontal, 55_percent_from_top",
  "caption_font_size_percent_of_height": 5,
  "caption_font": "humanist sans, semibold",
  "caption_color": "#FFFFFF",
  "caption_shadow": "soft dark drop shadow",
  "caption_seconds_each": 6,
  "caption_seconds_note": "inferred 5-7 s; about 1 in 10 frames has no caption",
  "caption_gap_fraction": 0.1,
  "logo_or_watermark": null,
  "transition_type": "crossfade",
  "transition_seconds": 1.5,
  "transition_seconds_note": "inferred; reference dissolve length unclear at 8 s sampling",
  "hard_cuts": 0,
  "particle_overlay": "sparse_dust_and_sparkle_glints",
  "camera_motion": ["slow_pull_back", "slow_lateral_drift", "light_bloom_build", "ripple_pulse", "twinkle"],
  "camera_motion_note": "one motion type per image; most images near-static",
  "frame_border": "thin_dark_rounded_inset (unclear if intentional)",
  "outro": {
    "last_seconds": 30,
    "final_image_hold_seconds": 55,
    "final_caption_fade": true,
    "end_card": "unclear"
  }
}
```

---

## Verification limits

- 8-s sampling cannot resolve transition length, exact caption timing, or subtle motion.
- Image boundaries are accurate to about +/- 8 s.
- Audio, music, and narration pacing were not analyzed.
- Final 9 s (10:00-10:09) were not sampled beyond 10:00.
